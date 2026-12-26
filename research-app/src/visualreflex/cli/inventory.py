"""Portable fingerprints of persistent project records."""
from collections import defaultdict
from hashlib import sha256
import os
from pathlib import Path
import re
from stat import S_ISREG
from tempfile import TemporaryDirectory

from ..audit import require
from ..dataset import digest
from ..media import check_files, stat_identity
from ..project import dumps, new_output
from ..releases import MAX_MANIFEST, _tables, parse_json
from ..study_log import load as load_study

FORMAT = "visualreflex.inventory/1"
ID = r"[0-9a-f]{32}"
PAIR = rf"{ID}:{ID}"
SHA256 = r"[0-9a-f]{64}"
KINDS = dict(project=ID, assets=ID, labels=ID, releases=ID, marks=ID, alignments=PAIR, duplicate_links=PAIR)
ADDITIONS = {"assets", "labels", "releases"}
EXAMPLES = 5

# A child depends on its parents. Registering it does not modify the parents.
OWNERS = {
    "assets": ("assets", ("id",)),
    "frame_index": ("assets", ("asset",)),
    "parents": ("assets", ("child",)),
    "import_groups": ("assets", ("asset",)),
    "annotations": ("labels", ("id",)),
    "revisions": ("labels", ("annotation",)),
    "marks": ("marks", ("id",)),
    "alignments": ("alignments", ("left_asset", "right_asset")),
    "duplicate_links": ("duplicate_links", ("a", "b")),
}


def collect(project):
    parts = {kind: defaultdict(list) for kind in KINDS}
    with project.db() as db:
        for table, rows in _tables(db):
            kind, key_fields = OWNERS[table]
            for row in rows:
                key = ":".join(sorted(row[field] for field in key_fields))
                parts[kind][key].append((table, digest(row)))
        for asset, value in db.execute(
            "SELECT asset,value FROM work WHERE key='capture' AND value!='null' ORDER BY asset"
        ):
            parts["assets"][asset].append(("capture", digest(parse_json(value))))
        # Full verification checks the body against each release's recorded hash.
        for row in load_study(db).rows:
            parts["assets"][row["asset"]].append(("study", row["sha256"]))
        for row in db.execute("SELECT id,name,created,sha256 FROM releases"):
            parts["releases"][row["id"]].append(("release", digest(dict(row))))
        # Chain pointers advance as releases are added and are verified separately.
        settings = dict(db.execute("SELECT key,value FROM settings WHERE key NOT IN ('release_start','release_head')"))
        parts["project"][settings["id"]].append(("settings", digest(settings)))
    return {kind: {key: digest(values) for key, values in rows.items()} for kind, rows in parts.items()}


def _validate(project, items):
    require(isinstance(project, str) and re.fullmatch(ID, project), "기준표의 프로젝트 ID가 잘못되었습니다.")
    require(isinstance(items, dict) and items.keys() == KINDS.keys(), "기준표의 자료 유형이 다릅니다.")
    for kind, pattern in KINDS.items():
        rows = items[kind]
        require(isinstance(rows, dict) and all(re.fullmatch(pattern, key) and isinstance(value, str)
                and re.fullmatch(SHA256, value) for key, value in rows.items()),
                f"기준표의 ID 또는 지문 형식이 잘못되었습니다. {kind}")
    require(items["project"].keys() == {project}, "기준표의 프로젝트 지문이 잘못되었습니다.")
    for kind in ("alignments", "duplicate_links"):
        for key in items[kind]:
            left, right = key.split(":")
            require(left < right and left in items["assets"] and right in items["assets"],
                    f"기준표의 영상 연결 ID가 잘못되었습니다. {kind}")


def load(path, project, expected):
    info = path.lstat()
    require(S_ISREG(info.st_mode) and 0 < info.st_size <= MAX_MANIFEST, "기준표 일반 파일과 크기를 확인하세요.")
    source = {path: stat_identity(info)}
    with path.open("rb") as file:
        content = file.read(info.st_size + 1)
    check_files(source)
    stamp = sha256(content).hexdigest()
    require(expected is None or expected == stamp, "보관한 기준표 파일 지문과 다릅니다.")
    try:
        document = parse_json(content.decode("utf-8"))
    except (ValueError, RecursionError) as exc:
        raise ValueError("기준표의 UTF-8 JSON 형식이 잘못되었습니다.") from exc
    require(isinstance(document, dict) and document.keys() == {"format", "project", "items", "sha256"}
            and document["format"] == FORMAT, "지원하지 않는 기준표 형식입니다.")
    require(document["project"] == project, "다른 프로젝트의 기준표입니다.")
    _validate(project, document["items"])
    body = {k: v for k, v in document.items() if k != "sha256"}
    require(document["sha256"] == digest(body) and content == (dumps(document) + "\n").encode("utf-8"),
            "기준표의 내용 지문이나 파일 표기가 다릅니다.")
    return document["items"], stamp, source


def save(path, project, items, checkpoint):
    _validate(project, items)
    body = dict(format=FORMAT, project=project, items=items)
    content = (dumps(dict(body, sha256=digest(body))) + "\n").encode("utf-8")
    require(len(content) <= MAX_MANIFEST, "기준표가 지원하는 파일 크기를 초과했습니다.")
    with TemporaryDirectory(prefix=".inventory-", dir=path.parent) as stage:
        ready = Path(stage) / "manifest"
        with new_output(ready, encoding=None) as file:
            file.write(content)
        checkpoint()
        os.link(ready, path)
    return sha256(content).hexdigest()


def compare(before, after, allow_additions):
    changes = {}
    valid = True
    for kind in KINDS:
        previous, current = before[kind], after[kind]
        ids = dict(changed={key for key in previous.keys() & current.keys() if previous[key] != current[key]},
                   missing=previous.keys() - current.keys(), added=current.keys() - previous.keys())
        changes[kind] = {k: len(v) for k, v in ids.items()}
        changes[kind]["examples"] = {k: sorted(v)[:EXAMPLES] for k, v in ids.items()}
        if ids["changed"] or ids["missing"] or (ids["added"] and not (allow_additions and kind in ADDITIONS)):
            valid = False
    return valid, changes
