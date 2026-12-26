"""Cross-check media, the content of the frame ledger, and review provenance."""
from __future__ import annotations

from collections import defaultdict
from contextlib import ExitStack
from datetime import datetime
import json
import re
from zlib import crc32

import cv2
import numpy as np

from .capture import validate_capture
from .dataset import Policy, _plan, prior_groups, read_snapshot, stream_inputs
from .edit import PreparedRenderer, Recipe
from .effects import Filter
from .labels import STATES, _Context, _REV, _current, _linked, _revision, _text, identity, validate_label
from .media import EDIT_TAG, Reader, check_files, quiet, scan
from .project import Project, check_origin, dumps, title
from .split import SPLITS, _check_recipe
from .timing import Sync


def require(condition, message):
    if not condition:
        raise ValueError(message)


def identifier(text):
    require(isinstance(text, str) and re.fullmatch("[0-9a-f]{32}", text), "잘못된 고유 식별자입니다.")
    return text


def timestamp(value):
    require(isinstance(value, str) and datetime.fromisoformat(value).tzinfo, "기록 시각에 시간대가 없습니다.")


def same(a, b):
    """JSON booleans, numbers and strings must not impersonate one another."""
    return dumps(a) == dumps(b)


def _check_anchors(pairs, left_count, right_count):
    require(isinstance(pairs, list) and all(isinstance(p, list) and len(p) == 2
            and type(p[0]) is int and type(p[1]) is int and 0 <= p[0] < left_count
            and 0 <= p[1] < right_count for p in pairs), "동기화 기준점이 원본을 벗어났습니다.")
    ordered = sorted(pairs)
    require(all(a < c and b < d for (a, b), (c, d) in zip(ordered, ordered[1:])),
            "동기화 기준점의 순서가 잘못되었습니다.")


def validate_history(db):
    ctx = _Context(db)
    latest = _current(db, ctx)
    seen, chains = {}, defaultdict(list)
    for r in db.execute(_REV + " ORDER BY a.id,r.rev"):
        revision = _revision(r)
        identifier(revision.id)
        chain = chains[revision.id]
        require(revision.rev == len(chain) + 1 and type(revision.rev) is int, "수정 이력에 빈 판본이 있습니다.")
        require(revision.state in STATES, "유효하지 않은 검수 상태입니다.")
        _text(revision.actor, "작업자", True, 128)
        _text(revision.reason, "변경 사유")
        timestamp(revision.created)
        require(all(type(w) is str for w in revision.warnings)
                and same(list(revision.warnings), json.loads(r["warnings"])), "제안 주의 사항이 잘못되었습니다.")
        require(same(revision.label.to_dict(), json.loads(r["data"])), "라벨 필드가 생략되거나 변경되었습니다.")
        value = revision.label
        root, edited = ctx.root(revision.asset)
        proof = json.loads(r["evidence_context"])
        keys = {"root", "composite", "reference"}
        evidence = [(proof["root"], root), (proof["reference"], ctx.assets.get(value.reference))]
        if "backgrounds" in proof:
            keys.add("backgrounds")
            cameras = ctx.background_roots(revision.asset)
            require(cameras and isinstance(proof["backgrounds"], list)
                    and len(cameras) == len(proof["backgrounds"]), "검수 당시의 빈 배경 계보가 다릅니다.")
            evidence.extend((fields, ctx.assets[a]) for fields, a in zip(proof["backgrounds"], cameras))
        if value.reference:
            keys.add("alignment")
            # Earlier multi-generation reviews bound only the endpoints. They
            # remain in history but _current flags the incomplete proof stale.
            require(set(proof["alignment"]) in (set(ctx.lineage(revision.asset)), {root["id"], revision.asset}),
                    "근거 시계의 연결 정보가 없습니다.")
            for a, pairs in proof["alignment"].items():
                if pairs is not None:
                    _check_anchors(pairs, ctx.assets[a]["frames"], ctx.assets[value.reference]["frames"])
        require(set(proof) == keys and proof["composite"] is edited,
                "라벨 계보와 편집 근거가 일치하지 않습니다.")
        for fields, item in evidence:
            if item is None:
                require(fields is None and value.reference is None, "참조 영상이 없습니다.")
                continue
            require(isinstance(fields, list) and len(fields) == 5 and fields[:2] == [item["id"], item["sha256"]]
                    and fields[2] in ("unspecified", "recording", "simulation")
                    and fields[3] in ("input", "reference")
                    and (fields[4] is None or re.fullmatch("[0-9a-f]{64}", fields[4])),
                    "검수 시점의 원본 식별자·지문·출처가 잘못되었습니다.")
        strict = revision.state in {"approved", "submitted"}
        validate_label(value, ctx.assets[revision.asset], strict=strict, composite=edited)
        if strict and (value.outcome != "unknown" or value.risk != "unknown"):
            require(proof["root"][2] != "unspecified" and
                    ((proof["root"][2] == "simulation") == (value.evidence == "simulation")),
                    "실사·모의 판정 근거가 맞지 않습니다.")
        if strict and value.reference:
            require(proof["reference"][3] == "reference" and proof["reference"][2] == proof["root"][2],
                    "별도 영상의 검수 시점 역할·출처가 다릅니다.")
        if revision.parent:
            require(type(revision.parent_rev) is int and revision.parent_rev > 0,
                    "상위 라벨의 판본이 없습니다.")
        else:
            require(revision.parent_rev is None, "연결되지 않은 상위 판본입니다.")
        old = chain[-1] if chain else None
        require(not old or old.state != "withdrawn", "철회된 이력이 변경되었습니다.")
        if revision.state == "proposed":
            require(revision.parent, "상위 관측 없는 파생 제안입니다.")
        elif revision.state == "draft":
            require(not old or revision.reason.strip(), "수정 사유가 없습니다.")
        else:
            require(old and (revision.state == "withdrawn"
                    or (revision.state == "submitted" and old.state in {"draft", "proposed"})
                    or (revision.state in {"returned", "approved"} and old.state == "submitted")),
                    "검수 순서가 바르지 않습니다.")
            require(same(old.label.to_dict(), value.to_dict()) and old.parent_rev == revision.parent_rev
                    and seen[(old.id, old.rev)][1] == r["evidence_context"], "검수 중 근거가 바뀌었습니다.")
            if revision.state in {"withdrawn", "returned"}:
                require(revision.reason.strip(), "검수·철회 사유가 없습니다.")
            if revision.state == "approved":
                last_author = next(v for v in reversed(chain) if v.state in {"draft", "proposed"})
                if identity(revision.actor) in (identity(old.actor), identity(last_author.actor)):
                    require(revision.reason.strip(), "자체 검수 사유가 누락되었습니다.")
        seen[revision.id, revision.rev] = (revision, r["evidence_context"])
        chain.append(revision)
    for revision, _ in seen.values():
        if revision.parent:
            pair = seen.get((revision.parent, revision.parent_rev))
            pending = (revision.state == "draft" and revision.rev == 1
                       or revision.state == "withdrawn" and revision.rev == 2)
            require(pair and (pending or pair[0].state == "approved") and pair[0].asset == ctx.source.get(revision.asset)
                    and identity(pair[0].label.event) == identity(revision.label.event),
                    "파생 주석과 상위 검수 근거가 맞지 않습니다.")
            _linked(revision.label, pair[0], revision.asset, ctx, pending_import=pending)
    require(len(latest) == db.execute("SELECT count(*) FROM annotations").fetchone()[0],
            "판본이 없는 주석이 있습니다.")
    for r in latest.values():
        if not r.stale:
            ctx.validate(r.asset, r.label, strict=r.state in {"submitted", "approved"})
    return len(seen)


def _derivative(project, info, index, edges, mapping, indices, progress, pixels):
    """Do not trust a stored recipe, time axis or source map on its own."""
    recipe_data = json.loads(info["recipe"])
    source, lo, hi = edges["source"]
    bounds = (lo, hi)
    src = indices[source]
    recipe = Recipe.from_dict(recipe_data["edit"])
    # Earlier recipes treated a spelling such as '1.0' as a speed change.
    legacy_speed = recipe.kind == "view" and recipe.speed != "1" and info["kind"] == "retimed"
    require((recipe.start, recipe.stop) == bounds and (recipe.kind == info["kind"] or legacy_speed),
            "편집 구간이나 종류가 맞지 않습니다.")
    if recipe.motion and recipe.motion.plate:
        plate, n = recipe.motion.plate
        require(edges.get("plate") == (plate, n, n + 1), "배경 출처가 없습니다.")
    else:
        require("plate" not in edges, "사용하지 않은 배경이 연결되어 있습니다.")
    look = Filter(recipe.look, src.meta["width"], src.meta["height"])
    require((look.geometry.width, look.geometry.height, src.meta["sar"]) ==
            (index.meta["width"], index.meta["height"], index.meta["sar"]), "출력 영상 크기·좌표가 다릅니다.")
    require(index.meta["codec"] == "png" and recipe_data["format"] == "mov/png/rgb24"
            and not index.meta["audio_streams"] and recipe_data["audio"] is False, "잘못된 파생 파일 형식입니다.")
    schedule, positions = recipe.prepare(src.timeline)
    t = index.timeline
    require(len(schedule) == len(t) == len(mapping) and str(t.end) == recipe_data["duration"]
            and not t.issues and t.origin == 0, "파생 장수·시간축·대응표 길이가 다릅니다.")
    with ExitStack() as stack:
        if positions and pixels:
            reader = stack.enter_context(PreparedRenderer(project, source, src, positions))
        elif pixels:
            reader = stack.enter_context(Reader(project.path(source), src))
        for i, s in enumerate(schedule):
            progress("편집 대조 · " + info["name"], i + 1, len(t))
            fg = positions.indices(s.source)[0] if positions else None
            require(same(mapping[i], [s.source, fg]) and t.times[i] == s.time and
                    t.boundary(i + 1) - t.times[i] == s.duration, f"파생 {i+1}번째 장의 출처·표시 시각이 다릅니다.")
            if pixels:
                require(crc32(look(reader.frame(s.source), i)) == index.signatures[i],
                        f"파생 {i+1}번째 장을 같은 화소로 재현하지 못했습니다. 편집 환경과 기록을 확인하세요.")


def _verify_maps(project, assets, edges, indices, progress, pixels, mappings=None):
    estimated, future = {}, {}

    visiting = set()

    def dependencies(a):
        require(a not in visiting, "영상의 상위 연결이 순환합니다.")
        if a not in future:
            visiting.add(a)
            info = assets[a]
            future[a], estimated[a] = indices[a].meta.get("studio_tag") == EDIT_TAG, False
            if info["kind"] != "original":
                recipe = json.loads(info["recipe"])
                needs_future = info["kind"] == "composite"
                uses_estimated = False
                for parent, _, stop in edges[a].values():
                    dependencies(parent)
                    pt = indices[parent].timeline
                    needs_future |= future[parent]
                    uses_estimated |= (estimated[parent] or bool(pt.issues) or
                                       (pt.estimated_tail and stop == len(pt)))
                require(recipe["future_dependency"] is needs_future and
                        (not uses_estimated or recipe["estimated_time"] is True) and
                        recipe["physical_truth"] == ("invalid" if needs_future else "source_evidence_only"),
                        "편집본에서 상위 시각·물리 정답 제약이 손실되었습니다.")
                future[a], estimated[a] = needs_future, recipe["estimated_time"]
            visiting.remove(a)

    for a, info in assets.items():
        dependencies(a)
        mapping = mappings[a] if mappings is not None else project.mapping(a)
        if info["kind"] == "original":
            require(mapping is None, "원본에 파생 대응표가 있습니다.")
        else:
            require(isinstance(mapping, list), "파생 영상에 원본 대응표가 없습니다.")
            _derivative(project, info, indices[a], edges[a], mapping, indices, progress, pixels)


def verify_lineage(project, asset, progress=quiet, *, index=None):
    """Validate one selection's ancestry against the saved edits, without decoding other media."""
    assets, indices, edges, mappings = {}, {}, {}, {}
    pending = [asset]
    while pending:
        key = pending.pop()
        if key in assets:
            continue
        info = assets[key] = project.asset(key)
        current = indices[key] = index if key == asset and index is not None else project.index(key)
        require(len(current.timeline) == info["frames"], "저장한 영상과 색인의 장수가 다릅니다.")
        mappings[key] = project.mapping(key)
        rows = {row["role"]: row for row in project.parents(key)}
        if info["kind"] == "original":
            require(not rows and info["recipe"] is None, "원본에 파생 영상 기록이 있습니다.")
            continue
        require("source" in rows and not rows.keys() - {"source", "plate"}, "잘못된 부모 역할입니다.")
        edges[key] = {role: (r["parent"], r["start"], r["stop"]) for role, r in rows.items()}
        pending.extend(r["parent"] for r in rows.values())
    digests = {key: row["sha256"] for key, row in assets.items()}
    for key, parents in edges.items():
        rows = {}
        for role, (parent, start, stop) in parents.items():
            indices[parent].timeline.check(start, stop)
            rows[role] = dict(parent=parent, start=start, stop=stop)
        _check_recipe(key, assets[key]["recipe"], rows, digests)
    _verify_maps(project, assets, edges, indices, progress, False, mappings)
    return mappings[asset]


def _alignments(project, indices):
    matches = {(r["left_asset"], r["right_asset"]): json.loads(r["pairs"])
               for r in project.rows("SELECT * FROM alignments")}
    for (a, b), pairs in matches.items():
        t, u = indices[a].timeline, indices[b].timeline
        _check_anchors(pairs, len(t), len(u))
        require(matches.get((b, a)) == [[j, i] for i, j in pairs], "양방향 동기화 기록이 다릅니다.")
        Sync.fit((t.times[i], u.times[j]) for i, j in pairs)


def verify_cross_check(value):
    if "cross_check" not in value:
        return
    check = value["cross_check"]
    require(type(check) is dict and set(check) == {"sha256", "connected"}
            and type(check["sha256"]) is list and check["sha256"]
            and all(isinstance(v, str) and re.fullmatch("[0-9a-f]{64}", v) for v in check["sha256"])
            and check["sha256"] == sorted(set(check["sha256"])) and type(check["connected"]) is list,
            "외부 대조표의 기록 형식 또는 내용 지문이 잘못됐습니다.")
    groups = set(value["groups"].values())
    fixed = {value["groups"][a]: s for a, s in value["exposure"].items()}
    for row in check["connected"]:
        require(type(row) is list and len(row) >= 2 and all(isinstance(k, str) and k in groups for k in row)
                and row == sorted(set(row)) and len({fixed[k] for k in row if k in fixed}) <= 1,
                "대조표로 연결한 묶음이 누락·중복되거나 고정 분할이 다릅니다.")
        groups.difference_update(row)
    require(check["connected"] == sorted(check["connected"]), "대조표 연결 순서가 다릅니다.")


def verify_versions(db, progress=quiet):
    """Check immutable snapshots without treating current working labels as the old review."""
    from .study_log import load
    investigation = load(db)
    count = 0
    settings = dict(db.execute("SELECT key,value FROM settings"))
    total = db.execute("SELECT count(*) FROM releases").fetchone()[0]
    first = previous = None
    locked = {}
    old_groups, history = {}, {}
    for i, row in enumerate(db.execute("SELECT * FROM releases ORDER BY rowid"), 1):
        progress("고정 판본 연결 확인", i, total)
        v = read_snapshot(row)
        identifier(v["id"])
        title(v["name"])
        timestamp(v["created"])
        require(v["project"]["id"] == settings["id"], "다른 프로젝트의 판본이 연결됐습니다.")
        history_rows = v.get("study", [])
        require(type(history_rows) is list and count <= len(history_rows)
                and same(history_rows, investigation.rows[:len(history_rows)]),
                "판본의 조사 원장과 현재 이력 연결이 다릅니다.")
        count = len(history_rows)
        if i == 1:
            # A restored archive can start part-way through the original history.
            first = v["id"]
            if v["previous"] is not None:
                require(re.fullmatch("[0-9a-f]{64}", v["previous"]), "이전 판본 지문이 잘못되었습니다.")
                locked = v["locked"]
        else:
            require(v["previous"] == previous, "고정 판본 사이의 이전 지문 연결이 끊어졌습니다.")
        require(same(v["locked"], locked), "이전 판본의 누적 배정이 변경되었습니다.")
        if i > 1 and "import_groups" in v["tables"]:
            require(same(v.get("prior_groups", {}), prior_groups(v["groups"], old_groups, locked, history)),
                    "이전 판본의 출처 묶음 연결이 누락되었습니다.")
        old_groups, history = v["groups"], v.get("prior_groups", {})
        owners = {r["id"]: r["asset"] for r in v["tables"]["annotations"]}
        assets = {r["id"] for r in v["tables"]["assets"]}
        groups, splits = v["groups"], v["assignment"]
        for item in history_rows:
            require(item["asset"] in assets, "판본에 없는 영상의 조사 기록입니다.")
            if item["kind"] == "use":
                require(set(item["data"]["inputs"]) <= assets, "사용한 영상의 판본 정보가 없습니다.")
        require(set(groups) == set(splits) == assets and set(locked) <= assets and set(v["included"]) <= owners.keys(),
                "판본의 출처 묶음 또는 라벨이 누락되었습니다.")
        used = {groups[owners[k]] for k in v["included"]}
        if v["policy"]["task"] == "stream":
            inputs = stream_inputs({a["id"]: a for a in v["tables"]["assets"]}, Policy.from_dict(v["policy"]))
            require(inputs and v.get("stream_inputs") == sorted(inputs) and
                    all(owners[k] in inputs for k in v["included"]), "연속 판본의 입력 목록이 다릅니다.")
            used.update(groups[a] for a in inputs)
        else:
            require("stream_inputs" not in v, "사건 판본에 연속 입력이 포함됐습니다.")
        exposure = locked.copy()
        chosen = {}
        for a, s in splits.items():
            require(s in SPLITS and s == chosen.setdefault(groups[a], s) and s == locked.get(a, s),
                    "고정 판본의 분할이 이전 사용 이력 또는 출처 묶음과 충돌합니다.")
            if groups[a] in used:
                exposure[a] = s
        require(same(v["exposure"], exposure), "판본의 누적 배정이 입력 이력과 다릅니다.")
        verify_cross_check(v)
        locked, previous = exposure, row["sha256"]
        del v
    require(settings.get("release_start") == first and settings.get("release_head") == previous,
            "보관된 첫 판본 또는 최신 판본의 지문이 다릅니다.")
    return total


def verify_project(project: Project, progress=quiet, *, pixels=True, on_verified_video=None, file_stamps=None) -> dict:
    """Re-decode managed bytes, audit metadata, and optionally replay each edit."""
    with project.db() as db:
        require(identifier(db.execute("SELECT value FROM settings WHERE key='id'").fetchone()[0]) == project.id,
                "프로젝트 식별자가 변경되었습니다.")
        require(db.execute("PRAGMA quick_check").fetchone()[0] == "ok"
                and not db.execute("PRAGMA foreign_key_check").fetchall(), "카탈로그의 무결성 검사에 실패했습니다.")
        base = _plan(db, Policy(), locked={})
        history = validate_history(db)
        versions = verify_versions(db, progress)
        edges = defaultdict(dict)
        for r in db.execute("SELECT * FROM parents"):
            edges[r["child"]][r["role"]] = (r["parent"], r["start"], r["stop"])
        for r in db.execute("SELECT * FROM duplicate_links"):
            require(r["a"] < r["b"] and r["decision"] in {"together", "separate"}, "중복 판정이 잘못되었습니다.")
            if r["decision"] == "separate":
                require(base.assets[r["a"]]["sha256"] != base.assets[r["b"]]["sha256"],
                        "같은 영상 파일을 분리할 수 없습니다.")
            _text(r["note"], "중복 메모", length=16384)
            timestamp(r["updated"])
        require(len(base.assets) == db.execute("SELECT count(*) FROM frame_index").fetchone()[0],
                "누락된 색인이 있습니다.")
    indices = {}
    stamps = {} if file_stamps is None else file_stamps
    for n, (a, info) in enumerate(base.assets.items(), 1):
        progress("보관본 확인", n, len(base.assets))
        identifier(a)
        timestamp(info["created"])
        title(info["name"])
        require(info["rights"] in {"pending", "local", "allowed"} and info["role"] in {"input", "reference"}
                and info["origin"] in {"unspecified", "recording", "simulation"}
                and (info["kind"] == "original" or info["origin"] == "unspecified")
                and info["archived"] in (0, 1), "원본 출처·역할·사용 범위를 확인하세요.")
        for k in ("session", "tags", "notes"):
            _text(info[k], k, length=65536)
        path = project.location(a, info["suffix"])
        project.verify_file(a, progress, file_stamps=stamps)
        stored = project.index(a)
        decoded = scan(path, progress, stored.meta["stream"])
        require(decoded.meta.get("studio_tag") == stored.meta.get("studio_tag"),
                f"{info['name']} · 영상 생성 표식이 다릅니다.")
        check_origin(decoded.meta, info["origin"])
        require(same(decoded.records(), stored.records()) and len(decoded.timeline) == info["frames"],
                f"{info['name']} · 실제 영상과 저장한 시각·프레임 지문이 다릅니다.")
        for key in ("stream", "video_streams", "codec", "audio_streams", "width", "height", "sar", "base", "nominal",
                    "turns", "mirror", "pixel_format", "coded_width", "coded_height", "source_sar",
                    "color_range", "transfer", "color_primaries", "colorspace", "empty_packets"):
            require(same(decoded.meta[key], stored.meta[key]), f"{info['name']} · 영상 정보가 다릅니다. {key}")
        capture = project.work(a, "capture")
        validate_capture(info, stored, capture)
        if on_verified_video is not None:
            on_verified_video(project, a, decoded)
        require(all(type(i) is int and 0 <= i < info["frames"] and isinstance(jpg, bytes)
                    and jpg.startswith(b"\xff\xd8") and jpg.endswith(b"\xff\xd9")
                    and cv2.imdecode(np.frombuffer(jpg, np.uint8), cv2.IMREAD_REDUCED_GRAYSCALE_8) is not None
                    for i, jpg in stored.thumbnails.items()), f"{info['name']} · 미리보기 자료가 손상되었습니다.")
        stored.thumbnails.clear()
        indices[a] = stored
    _verify_maps(project, base.assets, edges, indices, progress, pixels)
    for a in base.assets:
        for r in project.marks(a):
            identifier(r["id"])
            title(r["name"])
            timestamp(r["created"])
            indices[a].timeline.check(r["start"], r["stop"])
    _alignments(project, indices)
    expected = {a + info["suffix"] for a, info in base.assets.items()}
    unused = sorted(p.name for p in (project.root / "media").iterdir() if p.name not in expected)
    check_files(stamps)
    return {"assets": len(indices), "frames": sum(len(i.timeline) for i in indices.values()),
            "unregistered_media": unused,
            "annotations": len(base.revisions), "revisions": history, "versions": versions,
            "stale": sum(r.stale for r in base.revisions.values()), "replayed": pixels}
