"""Explicitly separated PNG inputs and research labels for a frozen dataset."""
from __future__ import annotations

from collections import defaultdict
import csv
from dataclasses import fields, replace
from graphlib import CycleError, TopologicalSorter
import hashlib
from itertools import pairwise
import json
from pathlib import Path
import re
from tempfile import TemporaryDirectory
from zlib import crc32

import cv2
import numpy as np

from .audit import identifier, require, same
from .dataset import digest, frame_ranges
from .labels import Label, _DraftBatch
from .media import Index, Reader, file_hash, file_identity, quiet
from .project import Project, dumps, new_folder, new_output
from .releases import LEGACY_FORMAT, parse_json, review_export, snapshot
from .split import SPLITS

FORMAT = "visualreflex.research/2"
_V1 = ("id", "asset", "rev", "split", "sha256", "stream", "width", "height", "kind", "origin",
         "physical_truth", "future_dependency",
         "frames", "timeline_sha256", "evidence_sha256", "group", "release",
         "reference_sha256", "reference_stream")
_BASE = _V1 + ("parent", "parent_rev", "source_groups", "lineage_sha256")
_LABEL = tuple(f.name for f in fields(Label))
_NUMBERS = {"rev", "parent_rev", "stream", "width", "height", "frames", "reference_stream",
            "first_seen", "start", "stop"}


def _ledger_hash(samples, meta, *, legacy=False):
    """Bind playback to the effective clock when PTS alone cannot determine it."""
    ledger = [meta["base"], samples]
    # Keep existing fingerprints when a positive PTS step fixes the median
    # interval, or the only frame has an explicit duration.
    single = len(samples) == 1 and (samples[0][1] or 0) > 0
    if not legacy and not single and not any(
        a[0] is not None and b[0] is not None and a[0] < b[0] for a, b in pairwise(samples)
    ):
        clock = Index.restore(meta, samples).timeline
        ledger.append([str(clock.origin), str(clock.step), str(clock.end)])
    return digest(ledger)


def _proofs(assets, edges, mapping, recipe, clocks, alignments, *, legacy=False, edits_only=False):
    """Portable evidence identity independent of a project's UUIDs and session names."""
    parents = defaultdict(list)
    source, cache = {}, {}
    for edge in edges:
        parents[edge["child"]].append(edge)
        if edge["role"] == "source":
            source[edge["child"]] = edge["parent"]

    def signature(a):
        if a in cache:
            return cache[a]
        item = assets[a]
        meta = item["meta"]
        if isinstance(meta, str):
            meta = json.loads(meta)
        chain = []
        for edge in sorted(parents[a], key=lambda e: e["role"]):
            parent = edge["parent"]
            chain.append((edge["role"], edge["start"], edge["stop"], signature(parent)))
        edit = None
        if chain:
            edit = recipe(a)["edit"]
            motion = edit.get("motion")
            if motion and motion.get("plate"):
                # The plate's content and frame are covered by the parent edge.
                edit = {**edit, "motion": {**motion, "plate": ["plate", motion["plate"][1]]}}
        evidence = () if edits_only else (item["origin"], item["role"], clocks.get(a))
        cache[a] = digest([item["sha256"], meta["stream"], item["kind"], *evidence,
                           chain, edit, mapping(a) if chain else None])
        return cache[a]

    def proof(a, ref):
        video = signature(a)
        if not ref:
            return video
        anchors = [sorted(alignments.get((a, ref), []))]
        while a in source:
            a = source[a]
            anchors.append(sorted(alignments.get((a, ref), [])))
        # Keep the original and single-edit ledger representation stable.
        if len(anchors) == 1 or legacy:
            anchors = [anchors[0], anchors[-1]]
        return digest([video, signature(ref), *anchors])

    return proof


def _live_proofs(ctx, *, edits_only=False):
    db = ctx.db
    return _proofs(ctx.assets, db.execute("SELECT * FROM parents"), ctx.mapping,
                   lambda a: json.loads(db.execute("SELECT recipe FROM assets WHERE id=?", (a,)).fetchone()[0]),
                   ctx.clocks, ctx.alignments, edits_only=edits_only)


def _binding(proof, row):
    if "parent" not in row:
        return proof
    return digest([proof, row["parent"], row["parent_rev"], row["group"], row["source_groups"]])


def _restriction(recipe):
    if recipe is None:
        return {"physical_truth": "original", "future_dependency": False}
    return {key: recipe[key] for key in ("physical_truth", "future_dependency")}


def event_rows(value):
    """One row per approved observation. Work notes are never painted on the images."""
    t = value["tables"]
    legacy = value["format"] == LEGACY_FORMAT
    sources = defaultdict(set)
    for key, previous in value.get("prior_groups", {}).items():
        sources[key].update(previous)
    for item in t.get("import_groups", []):
        sources[value["groups"][item["asset"]]].add(item["group_sha256"])
    assets = {a["id"]: a for a in t["assets"]}
    indices = {i["asset"]: i for i in t["frame_index"]}
    latest = {r["annotation"]: r for r in t["revisions"]}
    owners = {a["id"]: a["asset"] for a in t["annotations"]}
    parents = {a["id"]: a["parent"] for a in t["annotations"]}
    by_source = {edge["child"]: edge["parent"] for edge in t["parents"] if edge["role"] == "source"}
    proof = _proofs(assets, t["parents"], lambda a: indices[a]["mapping"], lambda a: assets[a]["recipe"],
                    {k: v["sha256"] for k, v in value["capture"].items()},
                    {(x["left_asset"], x["right_asset"]): x["pairs"] for x in t["alignments"]}, legacy=legacy)
    rows, ledgers = [], {}
    for key in value["included"]:
        r = latest[key]
        a = owners[key]
        source, meta = assets[a], assets[a]["meta"]
        root = a
        while root in by_source:
            root = by_source[root]
        if a not in ledgers:
            ledgers[a] = _ledger_hash(indices[a]["samples"], meta, legacy=legacy)
        ref = assets.get(r["data"]["reference"])
        row = {
            "id": key, "asset": a, "rev": r["rev"], "split": value["assignment"][a],
            "sha256": source["sha256"], "stream": meta["stream"], "width": meta["width"],
            "height": meta["height"], "kind": source["kind"], "origin": assets[root]["origin"],
            **_restriction(source["recipe"]),
            "frames": source["frames"], "timeline_sha256": ledgers[a], "group": value["groups"][a],
            "release": value["id"], "reference_sha256": ref["sha256"] if ref else None,
            "reference_stream": ref["meta"]["stream"] if ref else None, "data": r["data"]}
        if not legacy:
            row.update(parent=parents[key], parent_rev=r["parent_rev"],
                       source_groups=sorted(sources[row["group"]]), lineage_sha256=proof(a, None))
        row["evidence_sha256"] = _binding(proof(a, r["data"]["reference"]), row)
        rows.append(row)
    return rows


def _cell(value):
    if value is None:
        return ""
    if isinstance(value, (list, dict)):
        return dumps(value)
    if isinstance(value, str):
        # Reversible spreadsheet text escaping. File content is not interpreted as formulas.
        if value.startswith(("'", "\t", "\r", "\n")) or value.lstrip().startswith(("=", "+", "-", "@")):
            return "'" + value
    return value


def write_events(path: Path, rows):
    if path.suffix.lower() == ".csv":
        with new_output(path, encoding="utf-8-sig") as out:
            writer = csv.writer(out)
            base = _V1 if rows and "parent" not in rows[0] else _BASE
            writer.writerow(base + _LABEL)
            for row in rows:
                writer.writerow([_cell(row[k]) for k in base] + [_cell(row["data"][k]) for k in _LABEL])
    elif path.suffix.lower() == ".jsonl":
        with new_output(path) as out:
            for row in rows:
                out.write(dumps(row) + "\n")
    else:
        raise ValueError("JSONL 또는 CSV 경로가 필요합니다.")


def _read_csv(path):
    with path.open(encoding="utf-8-sig", newline="") as src:
        reader = csv.reader(src, strict=True)
        columns = next(reader, [])
        base = _BASE if "parent" in columns else _V1
        require(len(columns) == len(set(columns)) and set(columns) == set(base + _LABEL),
                "CSV 열 이름이 다르거나 중복됩니다. Studio의 사건표 열을 유지하세요.")
        for values in reader:
            require(len(values) == len(columns), f"{reader.line_num}행의 열 수가 다릅니다.")
            out = {}
            for k, val in zip(columns, values, strict=True):
                if val == "" and k in {"first_seen", "contact", "reference", "reference_sha256", "reference_stream",
                                        "parent", "parent_rev"}:
                    out[k] = None
                elif k in _NUMBERS:
                    require(re.fullmatch("[0-9]+", val), f"{k}에 0 이상 정수가 필요합니다.")
                    out[k] = int(val)
                elif k == "future_dependency":
                    require(val in ("False", "True"), "미래 프레임 의존 여부를 확인하세요.")
                    out[k] = val == "True"
                elif k in {"track", "contact", "source_groups"}:
                    out[k] = parse_json(val)
                else:
                    out[k] = val.removeprefix("'")
            yield {k: out[k] for k in base} | {"data": {k: out[k] for k in _LABEL}}


def read_events(path: Path) -> list[dict]:
    require(path.is_file() and not path.is_symlink() and 0 < path.stat().st_size <= 256 * 2**20,
            "크기가 256 MiB 이하인 사건표 파일을 선택하세요.")
    suffix = path.suffix.lower()
    if suffix == ".csv":
        limit = csv.field_size_limit()
        try:
            csv.field_size_limit(64 * 2**20)
            rows = list(_read_csv(path))
        except csv.Error as exc:
            raise ValueError(f"사건표의 CSV 구문을 확인하세요. {exc}") from exc
        finally:
            csv.field_size_limit(limit)
    elif suffix == ".jsonl":
        with path.open(encoding="utf-8-sig") as src:
            rows = [parse_json(line) for line in src if line.strip()]
    else:
        raise ValueError("사건표는 CSV 또는 JSONL 형식으로 읽을 수 있습니다.")
    require(rows and type(rows[0]) is dict, "사건표에 주석이 없습니다.")
    base = _BASE if "parent" in rows[0] else _V1
    seen = set()
    for i, row in enumerate(rows, 1):
        require(type(row) is dict and set(row) == {*base, "data"} and type(row["data"]) is dict
                and set(row["data"]) == set(_LABEL), f"사건표 {i}행의 필드가 다릅니다.")
        for key in ("id", "asset", "release"):
            identifier(row[key])
        for key in ("sha256", "timeline_sha256", "evidence_sha256", "group"):
            require(type(row[key]) is str and re.fullmatch("[0-9a-f]{64}", row[key]), f"{i}행의 {key} 오류")
        if "parent" in row:
            if row["parent"] is not None:
                identifier(row["parent"])
                require(row["kind"] != "original" and type(row["parent_rev"]) is int and row["parent_rev"] > 0,
                        "상위 판본을 확인하세요.")
            else:
                require(row["parent_rev"] is None, "연결되지 않은 상위 판본입니다.")
            groups = row["source_groups"]
            require(type(groups) is list and all(type(g) is str and re.fullmatch("[0-9a-f]{64}", g)
                    for g in [row["lineage_sha256"], *groups]) and groups == sorted(set(groups)),
                    "이전 출처 묶음이나 계보 지문을 확인하세요.")
        require(row["id"] not in seen, "같은 라벨 ID가 두 번 들어 있습니다.")
        require(row["split"] in SPLITS and row["kind"] in {"original", "view", "retimed", "composite"}
                and row["origin"] in {"recording", "simulation"}, "영상 역할 또는 분할을 확인하세요.")
        require(row["physical_truth"] in ("original", "invalid", "source_evidence_only")
                and row["future_dependency"] is (row["physical_truth"] == "invalid")
                and (row["kind"] == "original") == (row["physical_truth"] == "original"),
                f"{i}행의 물리 판정 또는 미래 의존 정보가 잘못되었습니다.")
        for k in ("rev", "stream", "width", "height", "frames"):
            require(type(row[k]) is int and row[k] >= (0 if k == "stream" else 1), f"{i}행의 {k} 오류")
        if row["data"]["reference"] is None:
            require(row["reference_sha256"] is None and row["reference_stream"] is None,
                    "근거 영상 연결을 확인하세요.")
        else:
            identifier(row["data"]["reference"])
            require(type(row["reference_stream"]) is int and type(row["reference_sha256"]) is str
                    and re.fullmatch("[0-9a-f]{64}", row["reference_sha256"]), "근거 영상 지문을 확인하세요.")
        seen.add(row["id"])
    require(rows, "사건표가 비어 있습니다.")
    return rows


def import_events(project: Project, path: Path, actor: str, progress=quiet):
    """Copy into drafts only. Never import approval or overwrites from a flat table."""
    rows = read_events(path)
    by_key = {row["id"]: row for row in rows}
    graph = TopologicalSorter()
    for r in rows:
        parent = by_key.get(r.get("parent"))
        if parent:
            require(parent["rev"] == r["parent_rev"], "같은 표의 상위 판본이 다릅니다.")
            graph.add(r["id"], parent["id"])
        else:
            graph.add(r["id"])
    try:
        rows = [by_key[k] for k in graph.static_order()]
    except CycleError as exc:
        raise ValueError("사건표의 상위 주석 연결이 순환합니다.") from exc
    with project.db(True) as db:
        batch = _DraftBatch(db, actor)
        ctx = batch.ctx
        proof = _live_proofs(ctx)
        by_content = defaultdict(list)
        for a, item in ctx.assets.items():
            by_content[(item["sha256"], json.loads(item["meta"])["stream"])].append(a)
        checked = {}

        def match(key, sha, stream):
            choices = by_content[sha, stream]
            if key in ctx.assets:
                require(key in choices, "같은 식별자의 영상 내용 지문이 다릅니다.")
                a = key
            else:
                require(len(choices) == 1, "일치하는 영상이 없거나 여러 개입니다. 원본과 스트림을 확인하세요.")
                a = choices[0]
            if a not in checked:
                project.verify_file(a, progress)
                index = project.index(a)
                raw = project.asset(a)["recipe"]
                checked[a] = (index.meta, _ledger_hash(index.records(), index.meta),
                              _restriction(json.loads(raw) if raw else None))
            return a

        drafts, unchanged = 0, 0
        for i, row in enumerate(rows, 1):
            progress("사건표 대조", i, len(rows))
            a = match(row["asset"], row["sha256"], row["stream"])
            meta, ledger, restriction = checked[a]
            require(all(row[k] == v for k, v in restriction.items()), "물리 판정과 미래 의존 정보가 다릅니다.")
            require((meta["width"], meta["height"], ctx.assets[a]["frames"], ledger) ==
                    (row["width"], row["height"], row["frames"], row["timeline_sha256"]),
                    f"{i}행의 시간축·크기·프레임 지문이 맞지 않습니다.")
            root, _ = ctx.root(a)
            require(root["origin"] == row["origin"] and ctx.assets[a]["kind"] == row["kind"],
                    "실사·모의 출처 또는 파생 유형이 다릅니다. 영상 정보와 원본 계보를 확인하세요.")
            try:
                label = Label.from_dict(row["data"])
            except (ValueError, KeyError, TypeError, AttributeError) as exc:
                raise ValueError(f"{i}행의 라벨·관측 자료를 확인하세요.") from exc
            require(same(label.to_dict(), row["data"]), f"{i}행의 관측 필드가 누락되거나 변경되었습니다.")
            if label.reference:
                label = replace(label, reference=match(label.reference, row["reference_sha256"], row["reference_stream"]))
            require(row["evidence_sha256"] == _binding(proof(a, label.reference), row)
                    and ("parent" not in row or row["lineage_sha256"] == proof(a, None)),
                    f"{i}행의 원본 계보·편집·역할·촬영 시계 또는 참조 동기화가 다릅니다.")
            ctx.validate(a, label)
            old = batch.current.get(row["id"])
            if not old and row["kind"] != "original" and "parent" not in row:
                raise ValueError("구형 사건표에서 파생 근거를 확인할 수 없습니다. 보관본에서 복원하세요.")
            batch.bind_groups(a, [row["group"], *row.get("source_groups", [])])
            if old:
                require(old.asset == a and old.label == label and old.state != "withdrawn"
                        and row.get("parent", old.parent) == old.parent,
                        "기존 ID에 다른 내용 또는 철회 기록이 있습니다. 기존 라벨을 직접 검토하세요.")
                unchanged += 1
                continue
            # An identical previous import is idempotent even if its local ID differs.
            match_label = batch.matching(a, label)
            if match_label and match_label.label == label and match_label.parent == row.get("parent"):
                unchanged += 1
                continue
            reason = f"판본 {row['release']} / {row['id']} r{row['rev']}에서 가져옴"
            batch.add(a, label, reason, ("외부 사건표의 검수·분할은 승계하지 않습니다.",),
                      key=row["id"], parent_id=row.get("parent"))
            drafts += 1
        return {"drafts": drafts, "unchanged": unchanged}


def _frame_ranges(rows):
    """Ordered, disjoint intervals shared by comparison and PNG export."""
    return frame_ranges((r["asset"], r["data"]["start"], r["data"]["stop"]) for r in rows)


def _frame_keys(rows):
    for a, start, stop in _frame_ranges(rows):
        yield from ((a, n) for n in range(start, stop))


def compare_releases(project: Project, before: str, after: str, progress=quiet):
    """Compare the projected research selections, independent of live eligibility.

    Match by annotation ID, count by asset and ordinal. Drop each snapshot's
    frame index and history before reading the next one.
    """
    require(before != after, "서로 다른 두 판본을 선택하세요.")

    def read(key):
        value = snapshot(project, key)
        require(value["project"]["id"] == project.id, "다른 프로젝트의 판본입니다.")
        names = {item["id"]: item["name"] for item in value["tables"]["assets"]}
        rows = {r["id"]: dict(r, name=names[r["asset"]]) for r in event_rows(value)}
        spans = defaultdict(list)
        if "stream_inputs" in value:
            sizes = {item["id"]: item["frames"] for item in value["tables"]["assets"]}
            for a in value["stream_inputs"]:
                spans[value["assignment"][a]].append((a, 0, sizes[a]))
        else:
            for row in rows.values():
                spans[row["split"]].append((row["asset"], row["data"]["start"], row["data"]["stop"]))
        return rows, value["excluded"], value["policy"], spans

    progress("기준 판본 읽기", 0, 2)
    old, previous_exclusions, first, old_spans = read(before)
    progress("대상 판본 읽기", 1, 2)
    new, exclusions, second, new_spans = read(after)
    counts = {}

    def count(spans):
        return sum(stop - start for _, start, stop in frame_ranges(spans))

    for split in SPLITS:
        a, b = old_spans[split], new_spans[split]
        left, right, union = count(a), count(b), count(a + b)
        counts[split] = dict(before=left, after=right, added=union-left, removed=union-right)

    changes = []
    keys = sorted(old.keys() | new.keys())
    for i, key in enumerate(keys):
        if i % 256 == 0:
            progress("판본별 사건 대조", i, len(keys))
        a, b = old.get(key), new.get(key)
        different = []
        points = 0
        if not a:
            kind, reason = "added", previous_exclusions.get(key, "기준 판본에 없는 주석")
        elif not b:
            kind, reason = "removed", exclusions.get(key, "대상 판본에 없는 주석")
        else:
            kind, reason = "changed", ""
            different = sorted(k for k in a.keys() | b.keys() if k not in {"release", "data"}
                               and a.get(k) != b.get(k))
            different.extend(k for k in _LABEL if a["data"][k] != b["data"][k])
            if not different:
                continue
            if "track" in different:
                x, y = a["data"]["track"], b["data"]["track"]
                points = sum(x.get(n) != y.get(n) for n in x.keys() | y.keys())
        changes.append(dict(id=key, kind=kind, before=a, after=b, reason=reason,
                            fields=different, observations=points))
    progress("판본별 사건 대조", len(keys), len(keys))
    return dict(before=before, after=after, policy=(first, second), frames=counts,
                labels=(len(old), len(new)), changes=changes)


def _descriptor(value, rows, count):
    output_format = "visualreflex.research/1" if value["format"] == LEGACY_FORMAT else FORMAT
    return {"format": output_format, "version": value["id"], "snapshot_sha256": digest(value),
            "policy": value["policy"], "counts": value["counts"], "labels": len(rows), "frames": count,
            "interval": "[start, stop)", "ordinal_base": 0, "coordinates": "display RGB, pixel centres, xywh edges",
            "pixel_aspect": "frames.sar is display pixel width / height, after orientation",
            "input_only": "images/", "unknown_is_negative": False, "warnings": value["warnings"]}


def _frame_descriptor(value, indices, metadata, links, a, n, timeline, recipe):
    split = value["assignment"][a]
    meta = metadata[a]
    source, j = a, n
    while source in links:
        j = indices[source]["mapping"][j][0]
        source = links[source]
    clock = value["capture"].get(source)
    capture = None
    if clock:
        _, _, status, lower, upper, _ = clock["rows"][j]
        capture = {"clock_id": clock["clock_id"], "reference": clock["reference"],
                   "status": status, "lower_ns": lower, "upper_ns": upper}
    sample = indices[a]["samples"][n]
    return {"asset": a, "ordinal": n, "split": split, "file_name": f"images/{split}/{a}-{n:09}.png",
            "width": meta["width"], "height": meta["height"], "sar": meta["sar"], "time_base": meta["base"],
            "pts": sample[0], "duration_ticks": sample[1], "sample_rgb_crc32": sample[3],
            "display_time_s": str(timeline.times[n]),
            "display_duration_s": str(timeline.boundary(n+1) - timeline.times[n]),
            "estimated_time": bool((recipe and recipe["estimated_time"]) or timeline.estimated(n)),
            "source_root": source, "source_ordinal": j, "source_capture": capture,
            "capture_scope": "source_frame_only", **_restriction(recipe)}


def _frames(value, rows):
    tables = value["tables"]
    indices = {r["asset"]: r for r in tables["frame_index"]}
    meta = {r["id"]: r["meta"] for r in tables["assets"]}
    links = {r["child"]: r["parent"] for r in tables["parents"] if r["role"] == "source"}
    recipes = {r["id"]: r["recipe"] for r in tables["assets"]}
    current = None
    for a, n in _frame_keys(rows):
        if a != current:
            current = a
            timeline = Index.restore(meta[a], indices[a]["samples"]).timeline
        yield _frame_descriptor(value, indices, meta, links, a, n, timeline, recipes[a])


def _file(root, name):
    path = root
    for part in Path(name).parts:
        require(part not in ("..", ".", "/"), "잘못된 상대경로입니다.")
        path = path / part
        require(not path.is_symlink(), "데이터셋 경로에 링크를 사용할 수 없습니다.")
    require(path.is_file(), f"필요한 파일이 없습니다. {name}")
    return path


def _guard_export(project, value):
    """A later rights or evidence change must not silently permit new exports."""
    _, problems = review_export(project, value)
    require(not problems, "\n".join(problems))


def _check_sources(project, value, rows, progress):
    """Include evidence and plate assets in the read set, never in the output."""
    records = {v["id"]: v for v in value["tables"]["assets"]}
    parents = defaultdict(list)
    for edge in value["tables"]["parents"]:
        parents[edge["child"]].append(edge["parent"])
    pending = [a for row in rows for a in (row["asset"], row["data"]["reference"]) if a]
    files = {}
    while pending:
        a = pending.pop()
        if a in files:
            continue
        v = records[a]
        path = project.location(a, v["suffix"])
        stamp = file_identity(path)
        require(file_hash(path, progress) == v["sha256"] and stamp == file_identity(path),
                f"판본과 실제 영상·근거의 지문이 다릅니다. {v['name']}")
        files[a] = path, stamp
        pending.extend(parents[a])
    return files


def _box_samples(rows):
    return {(r["asset"], int(i)) for r in rows for i, obs in r["data"]["track"].items() if obs["box"]}


def export_research(project, release, target, progress=quiet):
    """Create artwork-free input PNGs, aligned frame records, JSONL, CSV and COCO."""
    from .coco import export_coco
    value = snapshot(project, release)
    require(value["policy"]["task"] != "stream", "연속 판본은 stream export로 내보내세요.")
    rows = event_rows(value)
    _guard_export(project, value)
    count = sum(1 for _ in _frame_keys(rows))
    with new_folder(target) as folder:
        verified = _check_sources(project, value, rows, progress)
        box_samples = _box_samples(rows)
        for split in SPLITS:
            (folder / "images" / split).mkdir(parents=True)
        write_events(folder / "events.jsonl", rows)
        write_events(folder / "events.csv", rows)
        frames = []
        reader = None
        current = None
        try:
            with (folder / "frames.jsonl").open("x", encoding="utf-8") as fh:
                for i, frame in enumerate(_frames(value, rows), 1):
                    a = frame["asset"]
                    if current != a:
                        if reader:
                            reader.close()
                        reader = Reader(verified[a][0], project.index(a))
                        current = a
                    progress("학습용 입력 PNG", i, count)
                    rgb = reader.frame(frame["ordinal"])
                    require(crc32(rgb) == frame["sample_rgb_crc32"], "판본 생성 시의 프레임과 다릅니다.")
                    ok, png = cv2.imencode(".png", cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR))
                    require(ok, "PNG 이미지 기록 실패")
                    (folder / frame["file_name"]).write_bytes(png.tobytes())
                    frame["sha256"] = hashlib.sha256(png).hexdigest()
                    fh.write(dumps(frame) + "\n")
                    if (a, frame["ordinal"]) in box_samples:
                        frames.append(frame)
        finally:
            if reader:
                reader.close()
        coco = export_coco(folder, rows, frames, progress)
        del frames, box_samples
        descriptor = _descriptor(value, rows, count)
        descriptor["files"] = {k: file_hash(folder / k) for k in ["events.csv", "events.jsonl", "frames.jsonl", *coco]}
        (folder / "dataset.json").write_text(dumps(descriptor) + "\n", encoding="utf-8")
        result = _verify(folder, value, progress, expected=rows)
        _guard_export(project, value)
        require(all(file_identity(path) == stamp for path, stamp in verified.values()),
                "출력 도중 입력 또는 근거 파일이 변경됐습니다.")
        return result


class _FrameAudit:
    """Keep one location per distinct key per split, never full rows or images."""

    def __init__(self):
        self.by_split = {s: dict(frames=0, unique_source_frames=0, unique_png_sha256=0) for s in SPLITS}
        self.total = dict(frames=0, unique_source_frames=0, unique_png_sha256=0)
        self.first = {k: {s: {} for s in SPLITS} for k in ("source_frames", "png_sha256")}
        self.shared = {k: 0 for k in self.first}
        self.examples = {k: [] for k in self.first}

    def add(self, frame):
        split = frame["split"]
        self.by_split[split]["frames"] += 1
        self.total["frames"] += 1
        location = frame["asset"], frame["ordinal"]
        source = frame["source_root"], frame["source_ordinal"]
        for kind, key in (("source_frames", source), ("png_sha256", bytes.fromhex(frame["sha256"]))):
            index = self.first[kind]
            if key in index[split]:
                continue
            index[split][key] = location
            self.by_split[split]["unique_" + kind] += 1
            splits = sum(key in entries for entries in index.values())
            if splits == 1:
                self.total["unique_" + kind] += 1
            elif splits == 2:  # A third split extends the evidence, not the number of shared keys.
                self.shared[kind] += 1
                if len(self.examples[kind]) < 5:
                    self.examples[kind].append(key)

    def report(self):
        cross = {}
        for kind, index in self.first.items():
            examples = []
            for key in self.examples[kind]:
                identity = (dict(source_root=key[0], source_ordinal=key[1]) if kind == "source_frames"
                            else dict(sha256=key.hex()))
                locations = [dict(split=s, asset=rows[key][0], ordinal=rows[key][1])
                             for s, rows in index.items() if key in rows]
                examples.append(dict(**identity, frames=locations))
            cross[kind] = dict(count=self.shared[kind], examples=examples)
        warnings = []
        if self.shared["source_frames"]:
            warnings.append("여러 분할에 같은 원본 장이 있습니다. 원본 계보와 배정을 검토하세요.")
        if self.shared["png_sha256"]:
            warnings.append("여러 분할에 같은 PNG 지문이 있습니다. 별개 사건의 검은 화면도 같을 수 있습니다.")
        return dict(total=self.total, by_split=self.by_split, cross_split=cross, warnings=warnings,
                    scope="이 판본의 원본 장과 PNG 파일 지문만 대조합니다. source_root는 합성 물체와 빈 배경의 "
                          "모든 출처를 나타내지 않습니다. 중복 수만으로 동일 사건이나 누수 여부를 확정하지 않습니다.")


def _verify(folder, value, progress, *, expected=None, audit_frames=False):
    from .coco import export_coco
    if expected is None:
        expected = event_rows(value)
    data = parse_json(_file(folder, "dataset.json").read_text(encoding="utf-8"))
    require(type(data) is dict and type(data.get("files")) is dict and type(data.get("frames")) is int,
            "dataset.json에 파일 목록과 프레임 수가 필요합니다.")
    hashes = data.pop("files")
    require(same(data, _descriptor(value, expected, data["frames"])), "데이터셋의 판본·분할·통계가 다릅니다.")
    for path in ("events.jsonl", "events.csv"):
        require(same(read_events(_file(folder, path)), expected), f"{path}의 판정·표본·분할이 다릅니다.")
    frames, box_samples, count = [], _box_samples(expected), 0
    audit = _FrameAudit() if audit_frames else None
    with _file(folder, "frames.jsonl").open(encoding="utf-8") as fh:
        for i, check in enumerate(_frames(value, expected), 1):
            progress("연구용 파일 대조", i, data["frames"])
            row = parse_json(fh.readline())
            path = _file(folder, check["file_name"])
            count += 1
            raw = path.read_bytes()
            require(raw.startswith(b"\x89PNG\r\n\x1a\n"), f"{i}번째 입력은 PNG 형식이 아닙니다.")
            check["sha256"] = hashlib.sha256(raw).hexdigest()
            require(same(row, check), f"{i}번째 입력의 내용 지문·시간·경로가 일치하지 않습니다.")
            img = cv2.imdecode(np.frombuffer(raw, np.uint8), cv2.IMREAD_UNCHANGED)
            require(img is not None and img.dtype == np.uint8 and img.shape == (row["height"], row["width"], 3)
                    and crc32(cv2.cvtColor(img, cv2.COLOR_BGR2RGB)) == row["sample_rgb_crc32"],
                    f"{i}번째 PNG의 화소가 다릅니다.")
            if audit:
                audit.add(check)
            if (row["asset"], row["ordinal"]) in box_samples:
                frames.append(row)
        require(not fh.read(), "설명되지 않은 추가 프레임이 있습니다.")
    require(count == data["frames"], "데이터셋의 프레임 수가 다릅니다.")
    # Reconstruct the standard projection so modified COCO fields cannot pass by rehashing.
    with TemporaryDirectory() as tmp:
        coco = export_coco(Path(tmp), expected, frames, progress)
        for path in coco:
            require(file_hash(_file(folder, path)) == file_hash(Path(tmp) / path),
                    f"COCO 표기와 사건표가 다릅니다. {path}")
    keys = {"events.jsonl", "events.csv", "frames.jsonl", *coco}
    require(set(hashes) == keys and all(file_hash(_file(folder, k)) == hashes[k] for k in keys),
            "출력 목록의 내용 지문이 맞지 않습니다.")
    # All expected paths were opened above. Count the rest without retaining
    # every image name, even for long recordings with very sparse annotations.
    actual = 0
    for path in folder.rglob("*"):
        require(not path.is_symlink(), "출력 폴더에 링크가 있습니다.")
        if not path.is_dir():
            actual += 1
    require(actual == count + len(keys) + 1, "추가 또는 누락된 파일이 있습니다.")
    result = {"frames": count, "labels": len(expected), "boxes": sum(coco.values())}
    if audit:
        progress("분할별 원본 장과 PNG 지문 대조", count, count)
        result["frame_audit"] = audit.report()
    return result


def verify_research(project: Project, release: str, folder: Path, progress=quiet, *, audit_frames=False):
    require(not folder.is_symlink(), "데이터셋 폴더에 링크를 사용할 수 없습니다.")
    value = snapshot(project, release)
    require(value["policy"]["task"] != "stream", "연속 판본은 stream verify로 검증하세요.")
    return _verify(folder, value, progress, audit_frames=audit_frames)
