"""Cross-check a split against explicit local records from other projects.

This is an additional check for a working session. It never imports a label,
permission or permanent lock. Only a normal freeze can record new exposure.
"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path

from . import footprint, study_log
from .audit import identifier, require
from .dataset import Plan, SPLIT_NAMES, _historical_groups, latest_release
from .labels import identity
from .media import check_files, file_hash, file_identity, quiet
from .split import SPLITS, cited_groups, connected_components, group_id

Anchor = tuple[str, str]


@dataclass(frozen=True)
class ReferenceTable:
    path: Path
    files: dict[Path, tuple]
    sha256: str
    labels: int
    associations: tuple[tuple[str, tuple[Anchor, ...]], ...]
    records: tuple[dict, ...] = ()
    release: str | None = None
    snapshot_sha256: str | None = None


def _record(item):
    event = item["data"]["event"]
    require(isinstance(event, str) and event.isprintable() and 0 < len(event.strip()) <= 300,
            "대조할 사건 ID를 확인하세요.")
    anchors = [("묶음", item["group"]), ("사건", identity(event)), ("영상", item["asset"]), ("주석", item["id"])]
    if item.get("parent"):
        anchors.append(("주석", item["parent"]))
    for sha in (item["sha256"], item["reference_sha256"]):
        if sha:
            anchors.extend((("파일", sha), ("묶음", group_id([sha]))))
    anchors.extend(("묶음", key) for key in item.get("source_groups", ()))
    return item["split"], tuple(anchors)


def _footprint(path, files, keep_records, progress):
    body, sha = footprint.read(path)
    associations, records = [], []
    groups = body["groups"]
    for i, (key, group) in enumerate(groups.items()):
        progress("기존 분할 읽기", i, len(groups))
        split, aliases = group["split"], group["source_groups"]
        for index, (asset, row) in enumerate(group["assets"].items()):
            anchors = [("묶음", key), ("영상", asset), ("파일", row["sha256"])]
            anchors.extend(("사건 지문", token) for token in row["event_sha256"])
            anchors.extend(("촬영 묶음 지문", token) for token in row["recording_sha256"])
            # The aliases apply to the entire group. Expand them only once.
            if index == 0:
                anchors.extend(("묶음", alias) for alias in aliases)
            associations.append((split, tuple(anchors)))
            if keep_records:
                records.append(dict(row, asset=asset, group=key, source_groups=aliases, split=split,
                                    release=body["release"]))
    progress("기존 분할 읽기", len(groups), len(groups))
    check_files(files)
    return ReferenceTable(path, files, sha, 0, tuple(associations), tuple(records),
                          body["release"], body["snapshot_sha256"])


def read_reference(path: Path, progress=quiet, *, keep_records=False) -> ReferenceTable:
    """Read only event/split metadata. No frame, video or model access."""
    from .exchange import FORMAT, read_events
    from .releases import parse_json

    path = Path(path).expanduser().absolute()
    files = {}

    def remember(file):
        require(file.is_file() and not file.is_symlink(), f"일반 파일을 선택하세요. {file.name}")
        files[file] = file_identity(file)

    remember(path)
    if path.suffix.lower() == ".vrref":
        return _footprint(path, files, keep_records, progress)
    descriptor = None
    table = path
    if path.name == "dataset.json":
        require(path.stat().st_size <= 16 * 2**20, "대조할 dataset.json이 16 MiB를 넘었습니다.")
        descriptor = parse_json(path.read_text(encoding="utf-8"))
        require(type(descriptor) is dict and descriptor.get("format") in {FORMAT, "visualreflex.research/1"}
                and type(descriptor.get("files")) is dict and type(descriptor.get("labels")) is int,
                "Studio 연구용 dataset.json을 선택하세요.")
        identifier(descriptor.get("version"))
        table = path.parent / "events.jsonl"
        remember(table)
    rows = read_events(table)
    sha = file_hash(table, progress)
    if descriptor is not None:
        require(descriptor["files"].get("events.jsonl") == sha and len(rows) == descriptor["labels"]
                and all(row["release"] == descriptor["version"] for row in rows),
                "사건표 지문·개수·판본이 dataset.json과 다릅니다.")
    associations, records = [], []
    for i, item in enumerate(rows):
        if i % 256 == 0:
            progress("기존 분할 읽기", i, len(rows))
        associations.append(_record(item))
        if keep_records:
            record = {k: item[k] for k in ("group", "split", "asset", "sha256", "stream", "kind", "id", "rev", "release")}
            start, stop = item["data"]["start"], item["data"]["stop"]
            # The split graph can use an identity even if the stated interval is unusable.
            valid = type(start) is int and type(stop) is int and 0 <= start < stop <= item["frames"]
            record.update(event=item["data"]["event"], start=start if valid else None, stop=stop if valid else None)
            records.append(record)
    check_files(files)
    progress("기존 분할 읽기", len(rows), len(rows))
    return ReferenceTable(path, files, sha, len(rows), tuple(associations), tuple(records))


@dataclass(frozen=True)
class Connection:
    """All local groups and reference splits in the same connected component."""
    local: tuple[dict, ...]
    splits: tuple[str, ...]
    reason: str


@dataclass(frozen=True)
class Comparison:
    details: tuple[str, ...]
    conflicts: tuple[str, ...]
    changes: dict[str, str]  # local group -> previous split
    matched: int
    inactive_changes: int = 0
    stale: str = ""
    links: dict[str, Connection] = field(default_factory=dict)
    # Only local group IDs and table digests, without external names or paths.
    connected: tuple[tuple[str, ...], ...] = ()

    def evidence(self, tables):
        return dict(sha256=sorted({table.sha256 for table in tables}),
                    connected=[list(keys) for keys in self.connected])

    @property
    def blocked(self):
        return bool(self.stale or self.conflicts or len(self.changes) > self.inactive_changes)

    @property
    def summary(self):
        if self.stale:
            return self.stale
        inactive = f" (미사용 {self.inactive_changes}개)" if self.inactive_changes else ""
        return (f"기존 분할 대조  ·  연결 {self.matched:,}묶음  ·  배정 차이 {len(self.changes):,}묶음{inactive}"
                f"  ·  기존 기록 충돌 {len(self.conflicts):,}건")

    def align(self, preview: Plan):
        require(not self.stale, self.stale)
        require(not self.conflicts, "이미 사용한 분할이 충돌합니다. 원래 기록을 확인하세요.")
        updated = {a: self.changes.get(preview.graph.groups[a], s) for a, s in preview.assignment.items()}
        require(not preview.graph.audit(updated, locked=preview.locked), "기존 배정을 바꿀 수 없습니다.")
        return updated


def _local_keys(db, preview, wanted, history, *, hashed):
    for asset, group in preview.graph.groups.items():
        sha = preview.assets[asset]["sha256"]
        yield asset, ("영상", asset)
        yield asset, ("파일", sha)
        yield asset, ("묶음", group_id([sha]))
        yield asset, ("묶음", group)
    for asset, key in db.execute("SELECT asset,group_sha256 FROM import_groups"):
        yield asset, ("묶음", key)
    for asset, key in _historical_groups(history, wanted):
        yield asset, ("묶음", key)
    for asset, key, event in db.execute("""SELECT a.asset,a.id,json_extract(r.data,'$.event')
            FROM revisions r JOIN annotations a ON a.id=r.annotation"""):
        yield asset, ("주석", key)
        yield asset, ("사건", identity(event))
        if hashed:
            yield asset, ("사건 지문", footprint.name_hash(event))
    if hashed:
        for asset, token in footprint.recordings(study_log.load(db)):
            yield asset, ("촬영 묶음 지문", token)


def _linked_claims(db, preview, tables, history):
    """Keep identities from each row together, without joining by split name."""
    edges = defaultdict(set)
    claims = defaultdict(set)

    def join(a, b):
        edges[a].add(b)
        edges[b].add(a)

    citations = []
    hashed = any(table.release for table in tables)
    for table in tables:
        by_group = defaultdict(set)
        aliases = defaultdict(set)
        for split, row in table.associations:
            claims[row[0]].add(split)
            for key in row[1:]:
                join(row[0], key)
                if hashed and key[0] == "사건":
                    # A legacy event row can bridge to a footprint without any local label.
                    join(row[0], ("사건 지문", footprint.name_hash(key[1])))
            files = {v for kind, v in row if kind == "파일"}
            keys = {v for kind, v in row if kind == "묶음"}
            if table.release:
                # A footprint cites a whole group, whereas each legacy event
                # row independently cites the origins of a partial selection.
                for sha in files:
                    join(row[0], ("묶음", group_id([sha])))
            else:
                citations.append((files, keys))
            by_group[row[0]].update(files)
            aliases[row[0]].update(keys)
        citations.extend((files, aliases[key]) for key, files in by_group.items() if table.release or len(files) > 1)
    wanted = {key for kind, key in edges if kind == "묶음"}
    local_files = defaultdict(set)
    local_aliases = defaultdict(set)
    for a, key in _local_keys(db, preview, wanted, history, hashed=hashed):
        require(a in preview.assets, "자료가 변경됐습니다. 분할을 다시 계산하세요.")
        group = preview.graph.groups[a]
        if key[0] == "파일":
            local_files[group].add(key[1])
        elif key[0] == "묶음":
            local_aliases[a].add(key[1])
        if key in edges or key[0] == "묶음":
            join(("현재", group), key)

    # A previously imported row can be the only witness to a partial
    # group. Include its citations, never its old split as a new claim.
    citations.extend(({preview.assets[a]["sha256"]}, keys) for a, keys in local_aliases.items())

    # Match row- and table-level identities before a branch through another
    # table can obscure a cited group. Evidence is local to this comparison.
    components = list(local_files.values())
    components.extend({v} for kind, v in edges if kind == "파일")
    components.extend({sha} for files in local_files.values() for sha in files)
    for key, files in cited_groups(components, citations):
        for sha in files:
            join(("묶음", key), ("묶음", group_id([sha])))

    # An external row linking A to B can expose a fingerprint {A,B}
    # referenced by another partial table. Resolve every such connection
    # in this temporary graph, including rows with no local annotations.
    while True:
        parts = list(connected_components(edges, edges))
        changed = False
        for part in parts:
            local = {sha for kind, g in part if kind == "현재" for sha in local_files[g]}
            other = {v for kind, v in part if kind == "파일"}
            for files in (local, other, local | other):
                if files:
                    anchor = ("묶음", group_id(files))
                    if anchor in edges and anchor not in part:
                        join(min(part), anchor)
                        changed = True
        if not changed:
            break
    for part in parts:
        splits = {s for key in part for s in claims.get(key, ())}
        if splits:
            yield part, splits, edges


def compare(db, preview: Plan, tables, history) -> Comparison:
    """Match normalized events, evidence, immutable file identities and group history."""

    def names(splits):
        return " / ".join(SPLIT_NAMES[s] for s in SPLITS if s in splits)

    def describe(key):
        kind, value = key
        return f"{kind} {value if kind == '사건' else value[:16]}"

    inputs = preview.inputs
    members, locked = defaultdict(list), defaultdict(set)
    for a, key in preview.graph.groups.items():
        members[key].append(a)
        if a in preview.locked:
            locked[key].add(preview.locked[a])
    used = {preview.graph.groups[a] for a in inputs} | locked.keys()
    assignments = {g: preview.assignment[ids[0]] for g, ids in members.items()}

    def connection(part, splits):
        groups = sorted(key for kind, key in part if kind == "현재")
        changed = {g for g in groups if assignments[g] not in splits}
        reason = "match"
        if len(splits) > 1:
            reason = "reference_conflict"
        elif any(g in locked and locked[g] - splits for g in groups):
            reason = "locked_conflict"
        elif changed:
            reason = "assignment_diff" if changed & used else "inactive_diff"
        rows = []
        for g in groups:
            past = [s for s in SPLITS if s in locked.get(g, ())]
            rows.append(dict(id=g, split=assignments[g], locked=past[0] if len(past) == 1 else None,
                             locked_splits=past, inputs=sum(a in inputs for a in members[g])))
        return Connection(tuple(rows), tuple(s for s in SPLITS if s in splits), reason)

    conflicts, matches, evidence, links, connected = [], {}, {}, {}, []
    tracked = {r["group"] for table in tables for r in table.records}
    for part, splits, edges in _linked_claims(db, preview, tables, history):
        local = tuple(sorted(key for kind, key in part if kind == "현재"))
        if len(local) > 1:
            connected.append(local)
        if tracked:
            link = connection(part, splits)
            for kind, key in part:
                if kind == "묶음" and key in tracked:
                    links[key] = link
        if len(splits) > 1:
            events = sorted(v for kind, v in part if kind == "사건")
            proof = events or sorted(describe(k) for k in part if k[0] in ("묶음", "사건 지문", "촬영 묶음 지문"))
            conflicts.append(f"연결된 묶음의 대조 자료 간 충돌  ·  {names(splits)}  ·  " + ", ".join(proof[:4]))
        for key in part:
            if key[0] == "현재":
                group = key[1]
                matches[group] = splits
                evidence[group] = {k for k in edges[key] if len(edges[k]) > 1} or {("묶음", group)}

    changes, details = {}, []
    for group, splits in sorted(matches.items()):
        a = min(members[group], key=lambda key: (("파일", preview.assets[key]["sha256"]) not in evidence[group],
                                                 key not in inputs, preview.assets[key]["kind"] != "original",
                                                 key))
        label = f"{group[:10]}  ·  {preview.assets[a]['name']}"
        if len(members[group]) > 1:
            label += f" 등 {len(members[group])}편"
        if group not in used:
            label += "  ·  미사용"
        current = assignments[group]
        if group in locked and locked[group] - splits:
            conflicts.append(f"{label}  ·  누적 배정과 대조 자료 충돌  ·  {names(splits | locked[group])}")
        elif len(splits) == 1 and current not in splits:
            changes[group] = next(iter(splits))
        sources = sorted(evidence[group])
        proof = ", ".join(map(describe, sources[:4]))
        if len(sources) > 4:
            proof += f" 외 {len(sources)-4}건"
        if any(kind in ("사건 지문", "촬영 묶음 지문") for kind, _ in sources):
            proof += "  ·  두 프로젝트의 사건·촬영 ID가 같은 대상을 뜻하는지 확인하세요."
        details.append(f"{label}  ·  현재 {SPLIT_NAMES[current]} / 기존 {names(splits)}\n{proof}")
    return Comparison(tuple(details), tuple(conflicts), changes, len(matches), len(changes.keys() - used),
                      links=links, connected=tuple(sorted(connected)))


def inspect_references(project, preview, tables):
    for t in tables:
        try:
            check_files(t.files)
        except (ValueError, OSError):
            return Comparison((), (), {}, 0, stale=f"대조 파일이 변경되거나 사라졌습니다. 다시 추가하세요.  {t.path}")
    with project.db() as db:
        return compare(db, preview, tables, latest_release(db)[1])
