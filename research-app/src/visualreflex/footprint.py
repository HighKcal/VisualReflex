"""Private, release-scoped split evidence, including sources without labels."""
from collections import defaultdict
from hashlib import sha256
import os
import re

from .audit import identifier, require, verify_versions
from .dataset import digest, read_snapshot
from .labels import identity
from .media import quiet
from .project import dumps, new_output
from .releases import parse_json
from .split import SPLITS, group_id
from .study_log import Ledger

FORMAT = "visualreflex.footprint/1"
MAX_SIZE = 64 * 2**20


def name_hash(value):
    return sha256(identity(value).encode("utf-8")).hexdigest()


def recordings(ledger):
    # Match Ledger.links(), including corrected recording IDs, never session or background.
    for row in ledger.rows:
        if row["kind"] == "source":
            yield row["asset"], name_hash(row["data"]["source"]["recording"])


def _groups(value):
    tables, membership = value["tables"], value["groups"]
    files = {a["id"]: a["sha256"] for a in tables["assets"]}
    owners = {r["id"]: r["asset"] for r in tables["annotations"]}
    events, takes, aliases = defaultdict(set), defaultdict(set), defaultdict(set)
    for r in tables["revisions"]:
        events[owners[r["annotation"]]].add(name_hash(r["data"]["event"]))
    for asset, token in recordings(Ledger(value.get("study", []))):
        takes[asset].add(token)
    for r in tables.get("import_groups", []):
        aliases[membership[r["asset"]]].add(r["group_sha256"])
    for group, earlier in value.get("prior_groups", {}).items():
        aliases[group].update(earlier)

    # An assignment alone is only a preview. Do not publish unrelated unused groups.
    groups = {}
    anchored = {membership[a]: split for a, split in value["exposure"].items()}
    # Members introduced after the last use of a group inherit its exposure,
    # even when that group has no active input in the selected release.
    for asset, key in membership.items():
        if key not in anchored:
            continue
        split = anchored[key]
        require(value["assignment"][asset] == split, "고정된 묶음과 연결된 영상의 분할이 다릅니다.")
        if key not in groups:
            groups[key] = dict(split=split, source_groups=sorted(aliases[key] - {key}), assets={})
        groups[key]["assets"][asset] = dict(sha256=files[asset], event_sha256=sorted(events[asset]),
                                             recording_sha256=sorted(takes[asset]))
    return groups


def _validate(body):
    def fingerprint(value):
        return isinstance(value, str) and re.fullmatch("[0-9a-f]{64}", value)

    def fingerprints(values):
        return type(values) is list and all(map(fingerprint, values)) and values == sorted(set(values))

    require(body.keys() == {"format", "release", "snapshot_sha256", "groups"} and body["format"] == FORMAT
            and fingerprint(body["snapshot_sha256"]) and type(body["groups"]) is dict and body["groups"],
            "지원하지 않는 분할 대조표 형식이거나 판본 지문이 없습니다.")
    identifier(body["release"])
    seen, files = set(), {}
    for key, group in body["groups"].items():
        require(fingerprint(key) and type(group) is dict and group.keys() == {"split", "source_groups", "assets"}
                and group["split"] in SPLITS and fingerprints(group["source_groups"]) and key not in group["source_groups"]
                and type(group["assets"]) is dict and group["assets"], "대조표의 출처 묶음이나 분할이 잘못됐습니다.")
        for asset, row in group["assets"].items():
            identifier(asset)
            require(asset not in seen and type(row) is dict
                    and row.keys() == {"sha256", "event_sha256", "recording_sha256"}
                    and fingerprint(row["sha256"]) and files.setdefault(row["sha256"], key) == key
                    and fingerprints(row["event_sha256"]) and fingerprints(row["recording_sha256"]),
                    "대조표의 영상 식별자·지문 또는 중복 연결을 확인하세요.")
            seen.add(asset)
    for key, group in body["groups"].items():
        require(group_id(row["sha256"] for row in group["assets"].values()) == key,
                "출처 묶음에 빠진 영상이 있거나 지문이 다릅니다. 원래 판본에서 대조표를 다시 만드세요.")


def _encode(body):
    return (dumps(dict(body, sha256=digest(body))) + "\n").encode("utf-8")


def save(project, release, path, progress=quiet):
    with project.db() as db:
        verify_versions(db, progress)
        row = db.execute("SELECT * FROM releases WHERE id=?", (identifier(release),)).fetchone()
        require(row, "해당 데이터셋 판본이 없습니다.")
        value = read_snapshot(row)
    groups = _groups(value)
    body = dict(format=FORMAT, release=release, snapshot_sha256=row["sha256"], groups=groups)
    _validate(body)
    content = _encode(body)
    require(len(content) <= MAX_SIZE, "분할 대조표가 64 MiB를 초과했습니다.")
    with new_output(path, encoding=None) as output:
        os.fchmod(output.fileno(), 0o600)
        output.write(content)
        progress("분할 대조표 저장", 1, 1)
    return dict(id=release, out=path, snapshot_sha256=row["sha256"], sha256=sha256(content).hexdigest(),
                exposed_assets=sum(len(g["assets"]) for g in groups.values()), groups=len(groups), private=True)


def read(path):
    size = path.stat().st_size
    require(0 < size <= MAX_SIZE, "크기가 64 MiB 이하인 분할 대조표를 선택하세요.")
    with path.open("rb") as file:
        content = file.read(size + 1)
    try:
        body = parse_json(content.decode("utf-8"))
    except (ValueError, RecursionError) as exc:
        raise ValueError("분할 대조표의 UTF-8 JSON 형식이 잘못됐습니다.") from exc
    require(type(body) is dict and "sha256" in body, "분할 대조표에 내용 지문이 없습니다.")
    del body["sha256"]
    _validate(body)
    require(content == _encode(body), "분할 대조표의 내용 지문 또는 파일 표기가 다릅니다.")
    return body, sha256(content).hexdigest()
