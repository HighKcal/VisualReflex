"""Immutable catalog snapshots and offline portable project bundles.

The bundle contains every source, including references and unworked material.
It is a private working copy, separate from the filtered research inputs.
"""
from __future__ import annotations

from dataclasses import replace
import hashlib
import json
from pathlib import Path
import re
import sqlite3

from .audit import identifier, require, same, timestamp, verify_cross_check, verify_project
from .dataset import Plan, Policy, _plan, digest, latest_release, prior_groups, read_snapshot
from .media import Reader, check_files, file_hash, jpeg, quiet
from .project import Project, _copy, dumps, new_folder, now, pack, title, uid, unpack
from . import study_log

LEGACY_FORMAT = "visualreflex.local/1"
FORMAT = "visualreflex.local/2"
EXTENDED_FORMAT = "visualreflex.local/3"
MAX_MANIFEST = 512 * 2**20
# Closed, typed row shapes. Import never executes SQL or accepts paths from the manifest.
_TABLES = {
    "assets": ("id name kind sha256 size suffix created frames meta recipe origin role session tags notes rights archived", "id"),
    "frame_index": ("asset samples mapping", "asset"),
    "parents": ("child parent role start stop", "child,role"),
    "marks": ("id asset name start stop note created", "id"),
    "alignments": ("left_asset right_asset pairs", "left_asset,right_asset"),
    "duplicate_links": ("a b decision note updated", "a,b"),
    "annotations": ("id asset parent", "id"),
    "revisions": ("annotation rev state actor reason created data parent_rev warnings evidence_context", "annotation,rev"),
    "import_groups": ("asset group_sha256", "asset,group_sha256"),
}
_JSON = {"meta", "recipe", "pairs", "data", "warnings", "evidence_context"}
_PACKED = {"samples", "mapping"}
_KEYS = {"format", "id", "name", "created", "previous", "project", "tables", "capture", "policy",
         "assignment", "locked", "exposure", "groups", "included", "excluded", "counts", "warnings"}


def _unique(pairs):
    obj = {}
    for k, v in pairs:
        if k in obj:
            raise ValueError(f"중복된 JSON 필드입니다. {k}")
        obj[k] = v
    return obj


def _nonfinite(value):
    raise ValueError(f"지원하지 않는 수치입니다. {value}")


def parse_json(text):
    return json.loads(text, object_pairs_hook=_unique, parse_constant=_nonfinite)


def _tables(db):
    for table, (fields, order) in _TABLES.items():
        rows = []
        for row in db.execute(f"SELECT {','.join(fields.split())} FROM {table} ORDER BY {order}"):
            item = dict(row)
            for key, value in item.items():
                if value is not None:
                    if key in _JSON:
                        item[key] = parse_json(value)
                    elif key in _PACKED:
                        item[key] = unpack(value)
            rows.append(item)
        yield table, rows


def _inputs(db):
    settings = dict(db.execute("SELECT * FROM settings"))
    study = study_log.load(db).rows
    clocks = {a: parse_json(s) for a, s in db.execute(
        "SELECT asset,value FROM work WHERE key='capture' AND value!='null' ORDER BY asset")}
    return {"project": {k: settings[k] for k in ("id", "name", "created")},
            "tables": dict(_tables(db)), "capture": clocks, **({"study": study} if study else {})}


def _selection(plan: Plan):
    return {"policy": plan.policy.to_dict(), "assignment": plan.assignment, "locked": plan.locked,
            **({"stream_inputs": sorted(plan.inputs)} if plan.policy.task == "stream" else {}),
            "exposure": plan.exposure, "groups": plan.graph.groups, "included": sorted(plan.included),
            "excluded": plan.excluded, "counts": plan.counts(), "warnings": plan.warnings}


def _write(db, data):
    verify_cross_check(data)
    fingerprint = digest(data)
    try:
        db.execute("INSERT INTO releases VALUES(?,?,?,?,?)",
                   (data["id"], data["name"], data["created"], fingerprint, pack(data)))
    except sqlite3.IntegrityError as exc:
        raise ValueError("판본 이름이 이미 있습니다. 새 이름을 지정하세요.") from exc
    db.execute("INSERT OR IGNORE INTO settings VALUES('release_start',?)", (data["id"],))
    db.execute("INSERT OR REPLACE INTO settings VALUES('release_head',?)", (fingerprint,))
    return fingerprint


def freeze(project: Project, name: str, preview: Plan, progress=quiet, *, references=()) -> str:
    """Recheck the user's preview, then commit only a verified, current snapshot."""
    name = title(name)
    if preview.issues:
        raise ValueError("\n".join(preview.issues))
    if project.rows("SELECT 1 FROM releases WHERE name=?", (name,)):
        raise ValueError("기존 판본과 다른 이름을 지정하세요.")
    with project.db(True) as db:
        previous, old = latest_release(db)
        locked = old["exposure"] if old else {}
        fresh = _plan(db, preview.policy, assignment=preview.assignment, previous=previous, locked=locked, history=old)
        require(not fresh.issues, "\n".join(fresh.issues))
        require(fresh.stamp == preview.stamp and same(_selection(fresh), _selection(preview)),
                "자료나 분할이 변경되었습니다. 최신 미리보기를 다시 확인하세요.")
        files = {}
        if references:
            from .exposure import compare, read_reference
            checked = []
            for ref in references:
                item = read_reference(ref.path, progress)
                require(item.sha256 == ref.sha256, "기존 분할 사건표가 달라졌습니다. 다시 대조하세요.")
                files.update(item.files)
                checked.append(item)
            report = compare(db, fresh, checked, old)
            require(not report.blocked, report.summary)
        verify_project(project, progress, file_stamps=files)
        progress("판본 고정", 0, 1)
        # Persist only matched aliases, in this transaction. The standalone
        # archive has no earlier release bodies from which to recover them.
        db.executemany("INSERT OR IGNORE INTO import_groups VALUES(?,?)", sorted(fresh.graph.resolved))
        inputs = _inputs(db)
        if references:
            inputs["cross_check"] = report.evidence(checked)
        fmt = EXTENDED_FORMAT if fresh.policy.task == "stream" or "study" in inputs or references else FORMAT
        value = {"format": fmt, "id": uid(), "name": name, "created": now(),
                 "previous": previous, **inputs, **_selection(fresh)}
        if previous:
            history = prior_groups(value["groups"], old["groups"], old["exposure"], old.get("prior_groups", {}))
            if history:
                value["prior_groups"] = history
            del old
        _write(db, value)
        progress("판본 고정", 1, 1)
        check_files(files)
        return value["id"]


def versions(project: Project):
    return project.rows("SELECT id,name,created,sha256 FROM releases ORDER BY rowid DESC")


def snapshot(project: Project, release: str):
    rows = project.rows("SELECT * FROM releases WHERE id=?", (identifier(release),))
    require(rows, "해당 데이터셋 판본이 없습니다.")
    return read_snapshot(rows[0])


def _version_plan(db, old):
    """Use exposures up to the latest release, even for an older set of inputs."""
    previous, history = latest_release(db)
    locked = history["exposure"] if history else {}
    require(all(locked.get(k) == v for k, v in old["exposure"].items()),
            "누적 분할 이력에 이전 판본의 고정 배정이 누락되거나 변경됐습니다.")
    policy = Policy.from_dict(old["policy"])
    if history and history["policy"]["group_sessions"]:
        policy = replace(policy, group_sessions=True)
    return _plan(db, policy, locked=locked, previous=previous, history=history, new_release=False)


def audit_version(project: Project, release: str):
    """Report an old split invalidated by a new source or event relationship."""
    old = snapshot(project, release)
    with project.db() as db:
        fresh = _version_plan(db, old)
    return fresh.graph.audit(fresh.assignment, locked=fresh.locked)


def review_export(project: Project, value: dict) -> tuple[Plan, list[str]]:
    """Report current eligibility independently from the frozen files' integrity."""
    with project.db() as db:
        current = _version_plan(db, value)
    included = set(value["included"])
    latest = {r["annotation"]: r for r in value["tables"]["revisions"] if r["annotation"] in included}
    conflicts = current.graph.audit(current.assignment, locked=current.locked)
    reasons = []
    if conflicts:
        reasons.append("현재 연결과 과거 분할 충돌  ·  " + conflicts[0])
    if value["policy"]["task"] == "stream":
        with project.db() as db:
            clocks = {a: parse_json(v) for a, v in db.execute(
                "SELECT asset,value FROM work WHERE key='capture' AND value!='null'")}
        original = {r["id"]: r for r in value["tables"]["assets"]}
        changed_sources = [a for a in value["stream_inputs"] if a not in current.inputs or
                           any(original[a][k] != current.assets[a][k]
                               for k in ("sha256", "origin", "frames", "session")) or
                           not same(value["capture"].get(a), clocks.get(a))]
        if changed_sources:
            reasons.append(f"연속 원본의 사용권·출처·구성·촬영 시계 변경 {len(changed_sources)}편")
        selected = set(value["stream_inputs"])
        added = {k for k in current.included - included if current.revisions[k].asset in selected}
        if added:
            reasons.append(f"기존 영상에 새 승인 주석 {len(added)}건 · 연속 판본을 다시 고정하세요.")
        from .study import View
        frozen = View(snapshot=value)
        with project.db() as db:
            live = View(db, stream_inputs=selected)
        changed_evidence = 0
        for asset in sorted(selected):
            a, b = frozen.truth(asset, included), live.truth(asset, included)
            if not same(a, b):
                changed_evidence += 1
            for case in frozen.requests(asset):
                ref = case["data"]["evidence"]["reference"]
                if ref and current.assets[ref]["rights"] not in (("allowed", "local") if current.policy.local else ("allowed",)):
                    reasons.append(f"조사 기록의 참조 영상 사용권을 확인하세요. {ref[:8]}")
        if changed_evidence:
            reasons.append(f"연속 판본의 판독·의뢰·촬영 정보 변경 {changed_evidence}편 · 다시 고정하세요.")
    changed = []
    for key in sorted(included):
        r = current.revisions.get(key)
        if (key not in current.included or not r or key not in latest or r.rev != latest[key]["rev"]
                or not same(r.label.to_dict(), latest[key]["data"])):
            why = current.excluded.get(key, "라벨 판본 변경")
            changed.append(f"{r.label.event if r else key[:8]} · {why}")
    if changed:
        reasons.append(f"고정 이후 사용권·승인·근거 변경 {len(changed)}건  ·  " + " / ".join(changed[:3]))
    reasons.extend(x for x in current.issues if x not in conflicts and not (changed and not current.included))
    return current, reasons


def export_bundle(project: Project, release: str, target: Path, progress=quiet) -> Path:
    """Create a local-only archive with evidence and the complete catalog at release time."""
    data = snapshot(project, release)
    body = dumps(data).encode("utf-8")
    require(len(body) <= MAX_MANIFEST, "보관본 목차의 복원 한도인 512 MiB를 초과했습니다.")
    with new_folder(target) as folder:
        media = folder / "media"
        media.mkdir()
        for info in data["tables"]["assets"]:
            source = project.location(info["id"], info["suffix"])
            require(source.is_file(), f"보관본이 없습니다. {info['name']}")
            out = media / source.name
            _copy(source, out, progress)
            require(file_hash(out, progress) == info["sha256"], f"판본과 영상 지문이 다릅니다. {info['name']}")
        (folder / "manifest.json").write_bytes(body)
        (folder / "manifest.sha256").write_text(hashlib.sha256(body).hexdigest() + "\n", encoding="ascii")
        progress("로컬 보관본 확인", 1, 1)
    return Path(target)


def _load_manifest(folder):
    require(folder.is_dir() and not folder.is_symlink(), "보관본 폴더를 선택하세요.")
    require({p.name for p in folder.iterdir()} == {"manifest.json", "manifest.sha256", "media"},
            "보관본의 구성 파일이 빠졌거나 알 수 없는 파일이 있습니다.")
    media = folder / "media"
    require(media.is_dir() and not media.is_symlink(), "영상 폴더가 없거나 링크입니다.")
    manifest, sums = folder / "manifest.json", folder / "manifest.sha256"
    for f, limit in [(manifest, MAX_MANIFEST), (sums, 128)]:
        require(not f.is_symlink() and f.is_file() and 0 < f.stat().st_size <= limit,
                f"지원하지 않는 파일 또는 크기입니다. {f.name}")
    checksum = sums.read_text("ascii").strip()
    body = manifest.read_bytes()
    require(hashlib.sha256(body).hexdigest() == checksum, "보관본 목차의 내용 지문이 다릅니다.")
    data = parse_json(body.decode("utf-8"))
    require(type(data) is dict and _KEYS <= set(data)
            and set(data) <= _KEYS | {"prior_groups", "stream_inputs", "study", "cross_check"}
            and data["format"] in (FORMAT, LEGACY_FORMAT, EXTENDED_FORMAT),
            "알 수 없는 보관본 형식 또는 판본입니다.")
    require(("stream_inputs" in data) == (data["policy"]["task"] == "stream")
            and (data["format"] == EXTENDED_FORMAT) == bool({"stream_inputs", "study", "cross_check"} & data.keys()),
            "연속 입력·조사 기록과 보관 판본이 다릅니다.")
    require(digest(data) == checksum, "기준 보관본의 JSON 표기가 일치하지 않습니다.")
    identifier(data["id"])
    title(data["name"])
    timestamp(data["created"])
    require(data["previous"] is None or re.fullmatch("[0-9a-f]{64}", data["previous"]),
            "이전 판본 지문이 잘못되었습니다.")
    if "prior_groups" in data:
        groups = set(data["groups"].values())
        require(data["format"] != LEGACY_FORMAT and data["previous"] and type(data["prior_groups"]) is dict
                and all(key in groups and type(items) is list and items and key not in items
                        and all(re.fullmatch("[0-9a-f]{64}", g) for g in items)
                        and sorted(set(items)) == items for key, items in data["prior_groups"].items()),
                "이전 판본의 출처 묶음 식별자를 확인하세요.")
    settings = data["project"]
    require(set(settings) == {"name", "id", "created"}, "프로젝트 정보가 잘못되었습니다.")
    identifier(settings["id"])
    title(settings["name"])
    timestamp(settings["created"])
    tables = data["tables"]
    expected = set(_TABLES)
    if data["format"] == LEGACY_FORMAT:
        expected.remove("import_groups")
    require(isinstance(tables, dict) and set(tables) == expected, "보관본의 자료 구성표가 다릅니다.")
    names = set()
    for table, (fields, _) in _TABLES.items():
        keys = set(fields.split())
        require(type(tables.get(table, [])) is list, f"{table} 목록이 필요합니다.")
        for row in tables.get(table, []):
            require(type(row) is dict and set(row) == keys, f"{table}의 필드가 맞지 않습니다.")
            if table == "assets":
                identifier(row["id"])
                require(re.fullmatch(r"\.[a-z0-9]{1,12}", row["suffix"]) and
                        re.fullmatch("[0-9a-f]{64}", row["sha256"]), "영상 확장자 또는 지문이 잘못되었습니다.")
                names.add(row["id"] + row["suffix"])
    require({f.name for f in media.iterdir()} == names, "목차와 실제 영상 목록이 다릅니다.")
    require(all(f.is_file() and not f.is_symlink() for f in media.iterdir()),
            "영상 폴더에 링크 또는 일반 파일이 아닌 항목이 있습니다.")
    return data


def _insert_rows(db, data):
    db.execute("PRAGMA defer_foreign_keys=ON")
    for k, v in data["project"].items():
        db.execute("UPDATE settings SET value=? WHERE key=?", (v, k))
    for table, (fields, _) in _TABLES.items():
        keys = fields.split()
        sql = f"INSERT INTO {table}({','.join(keys)}) VALUES({','.join('?' * len(keys))})"
        for row in data["tables"].get(table, []):
            values = []
            for key in keys:
                value = row[key]
                if value is not None:
                    if key in _JSON:
                        value = dumps(value)
                    elif key in _PACKED:
                        value = pack(value)
                values.append(value)
            db.execute(sql, values)
    for asset, capture in data["capture"].items():
        db.execute("INSERT INTO work VALUES(?, 'capture', ?)", (asset, dumps(capture)))
    if "study" in data:
        require(type(data["study"]) is list and data["study"], "조사 기록 목록이 비어 있습니다.")
        log = study_log.Ledger(data["study"])
        db.executemany("INSERT INTO work VALUES(?,?,?)", (
            (r["asset"], study_log.KEY + r["id"], dumps(r)) for r in log.rows))
        db.execute("INSERT INTO settings VALUES(?,?)", (study_log.HEAD, log.head))
    require(not db.execute("PRAGMA foreign_key_check").fetchall(), "연결되지 않은 영상·주석이 있습니다.")
    actual = _inputs(db)
    if data["format"] == LEGACY_FORMAT:
        del actual["tables"]["import_groups"]
    require(same(actual, {k: data[k] for k in actual}),
            "읽어 온 기록의 순서·자료형 또는 값이 다릅니다.")


def _rebuild_previews(project, a, index):
    path = project.path(a)
    with Reader(path, index) as reader:
        for m in project.marks(a):
            if m["start"] not in index.thumbnails:
                index.thumbnails[m["start"]] = jpeg(reader.frame(m["start"]))
    with project.db(True) as db:
        db.executemany("INSERT INTO previews VALUES(?,?,?)",
                       [(a, i, jpg) for i, jpg in index.thumbnails.items()])


def restore_bundle(folder: Path, target: Path, progress=quiet) -> Project:
    """Load into a fresh project only. All media and rows must pass before publication."""
    folder = Path(folder).expanduser().absolute()
    require(not Path(target).expanduser().resolve().is_relative_to(folder.resolve()),
            "원본 보관본 바깥에 새 프로젝트를 만드세요.")
    try:
        value = _load_manifest(folder)
        with new_folder(target) as root:
            p = Project.create(root, value["project"]["name"])
            with p.db(True) as db:
                _insert_rows(db, value)
            p = Project(root)
            for info in value["tables"]["assets"]:
                destination = p.location(info["id"], info["suffix"])
                _copy(folder / "media" / destination.name, destination, progress)
            files = {}
            verify_project(p, progress, on_verified_video=_rebuild_previews, file_stamps=files)
            with p.db(True) as db:
                policy = Policy.from_dict(value["policy"])
                params = {k: value[k] for k in ("locked", "assignment", "previous")}
                params["new_release"] = False
                check = _plan(db, policy, **params)
                expected = {k: value[k] for k in _selection(check)}
                # Reconstruct historical decisions only for this comparison.
                # A live plan and every re-export always use current checks.
                if (not same(check.graph.groups, value["groups"]) and value["tables"].get("import_groups")):
                    params["legacy_imports"] = True
                    check = _plan(db, policy, **params)
                if (not same(_selection(check), expected)
                        and any(e["role"] == "plate" for e in value["tables"]["parents"])
                        and not any("backgrounds" in r["evidence_context"] for r in value["tables"]["revisions"])):
                    check = _plan(db, policy, **params, legacy_backgrounds=True)
                require(not check.issues, "\n".join(check.issues))
                require(same(_selection(check), expected),
                        "분할·라벨 선택·보류 목록이 다시 계산한 값과 다릅니다.")
                _write(db, value)
            progress("전체 왕복 확인", 1, 1)
            check_files(files)
        return Project(target)
    except (KeyError, TypeError, IndexError, OverflowError, AttributeError, sqlite3.Error) as exc:
        raise ValueError(f"보관본 자료를 확인하세요. {exc}") from exc
