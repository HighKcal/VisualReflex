"""A deterministic, box-only COCO view. Reimport creates local drafts only."""
from __future__ import annotations

from collections import defaultdict
from math import isfinite
from pathlib import Path
import re

from .audit import identifier, require
from .dataset import digest
from .exchange import _live_proofs
from .labels import Label, _DraftBatch, METHODS, Observation, Revision, identity, validate_label
from .frames import filename, verify_extraction
from .media import check_files, file_identity, quiet
from .project import Project, dumps
from .releases import parse_json
from .split import SPLITS

LEGACY_FORMAT = "visualreflex.coco-boxes/1"
FORMAT = "visualreflex.coco-boxes/2"
_CATEGORY = {"id": 1, "name": "object"}
_EXTRACTED = re.compile(r"frame-([0-9]{8})\.png")


def _integer(value, name, minimum=0):
    require(type(value) is int and value >= minimum, f"{name} 값은 {minimum} 이상의 정수여야 합니다.")
    return value


def _name(value, field):
    require(type(value) is str and 0 < len(value) <= 300 and value == value.strip()
            and value.isprintable(), f"{field}에 공백·제어 문자·길이 오류가 있습니다.")
    return value


def _sha(value):
    require(type(value) is str and re.fullmatch("[a-f0-9]{64}", value), "SHA-256 지문을 확인하세요.")
    return value


def _path(value):
    # Only validate the identifier. Imported image paths are never dereferenced.
    require(type(value) is str and value.isprintable() and ":" not in value and "\\" not in value
            and all(p not in {"", ".", ".."} for p in value.split("/")), "잘못된 이미지 상대 경로입니다.")
    return value


def _size(item):
    return _integer(item.get("width"), "이미지 너비", 1), _integer(item.get("height"), "이미지 높이", 1)


def _xywh(item):
    # Subpixel boxes can have all four values below 1. Never infer units from magnitudes.
    require(item.get("normalized", False) is False and item.get("bbox_mode", "xywh") == "xywh",
            "COCO 이미지 픽셀 단위 xywh 박스만 지원합니다.")


def _box(values, size):
    require(type(values) in (tuple, list) and len(values) == 4 and
            all(type(v) in (int, float) and 0 <= v <= max(size) and isfinite(v) for v in values),
            "bbox에는 왼쪽 위 x·y와 너비·높이를 픽셀로 입력하세요.")
    x, y, w, h = values
    require(x < x + w <= size[0] + 1e-8 and y < y + h <= size[1] + 1e-8,
            "박스 크기가 0이거나 화면을 벗어났습니다.")
    return tuple(values)


def _mapping(split, images, annotations):
    # Detect changes in source links independently of editable box coordinates.
    # This is a consistency check, not an authenticated record.
    return digest([split, sorted(images, key=lambda x: x["id"]),
                   sorted([a["id"], a["image_id"], a.get("vr_asset"), a.get("vr_ordinal"),
                           a.get("vr_tracks")] for a in annotations)])


def _image(frame, row):
    require(_size(row) == _size(frame) and row["split"] == frame["split"],
            "사건과 이미지의 크기 또는 분할이 맞지 않습니다.")
    signature = _integer(frame.get("sample_rgb_crc32"), "RGB 검사값")
    require(signature < 2**32, "RGB 검사값이 범위를 벗어났습니다.")
    return dict(file_name=_path(frame["file_name"]), width=frame["width"], height=frame["height"],
                vr_asset=frame["asset"], vr_ordinal=frame["ordinal"], vr_rgb_crc32=signature,
                vr_frame_sha256=_sha(frame.get("sha256")), vr_video_sha256=_sha(row.get("sha256")),
                vr_stream=_integer(row.get("stream"), "스트림"))


def _projection(rows, frames, progress):
    legacy = not rows or "lineage_sha256" not in rows[0]
    available, paths, track_ids = {}, set(), set()
    for i, frame in enumerate(frames, 1):
        progress("COCO 이미지 대응", i, len(frames))
        key = identifier(frame["asset"]), _integer(frame["ordinal"], "프레임 순번")
        path = _path(frame["file_name"])
        require(key not in available and path not in paths, "중복된 COCO 이미지입니다.")
        require(frame["split"] in SPLITS, "잘못된 이미지 분할입니다.")
        available[key] = frame
        paths.add(path)
    sources, output = {}, {s: ({}, {}) for s in SPLITS}
    for i, row in enumerate(sorted(rows, key=lambda r: r["id"]), 1):
        progress("COCO 박스 대조", i, len(rows))
        key, asset = identifier(row["id"]), identifier(row["asset"])
        require(key not in track_ids, "중복된 라벨 ID입니다.")
        track_ids.add(key)
        split = row["split"]
        require(split in SPLITS, "잘못된 사건 분할입니다.")
        require(row.get("state", "approved") == "approved" and row.get("stale", False) is False,
                "검수된 라벨만 COCO로 내보낼 수 있습니다.")
        source = (split, _sha(row["sha256"]), _integer(row["stream"], "스트림"), _size(row))
        require(sources.setdefault(asset, source) == source, "같은 영상의 분할·스트림·지문이 다릅니다.")
        label = Label.from_dict(row["data"])
        validate_label(label, dict(id=asset, frames=row.get("frames", label.stop),
                                   kind=row.get("kind", "original"), meta=row))
        images, objects = output[split]
        for ordinal, obs in sorted(label.track.items()):
            image_key = asset, ordinal
            if obs.box is None or image_key not in available:
                continue
            if image_key not in images:
                images[image_key] = _image(available[image_key], row)
                if not legacy:
                    images[image_key].update(vr_groups=sorted({row["group"], *row["source_groups"]}),
                                             vr_lineage_sha256=row["lineage_sha256"])
            bbox = _box(obs.box, source[-1])
            # A single visual object may have several protected-target records.
            obj = (image_key, identity(label.event), identity(label.subject))
            stored, tracks = objects.setdefault(obj, (bbox, []))
            require(stored == bbox, f"{ordinal+1}번째 장의 같은 물체에 다른 박스가 있습니다.")
            tracks.append(dict(id=key, rev=_integer(row["rev"], "라벨 판본", 1),
                               event=label.event, subject=label.subject, target=label.target,
                               start=label.start, stop=label.stop, visibility=obs.visibility,
                               method=obs.method))
            if not legacy:
                tracks[-1].update(parent=row["parent"], parent_rev=row["parent_rev"])

    for split, (images, objects) in output.items():
        for i, key in enumerate(sorted(images), 1):
            images[key]["id"] = i
        annotations = []
        for i, (obj, (bbox, tracks)) in enumerate(sorted(objects.items()), 1):
            image = images[obj[0]]
            annotations.append(dict(id=i, image_id=image["id"], category_id=1, bbox=bbox,
                                    area=bbox[2] * bbox[3], iscrowd=0, vr_asset=image["vr_asset"],
                                    vr_ordinal=image["vr_ordinal"], vr_tracks=tracks))
        items = [images[k] for k in sorted(images)]
        info = dict(vr_format=LEGACY_FORMAT if legacy else FORMAT,
                    vr_split=split, vr_mapping_sha256=_mapping(split, items, annotations))
        yield split, dict(info=info, images=items, categories=[_CATEGORY], annotations=annotations)


def export_coco(directory: Path, rows: list[dict], frames: list[dict], progress=quiet) -> dict:
    """Write one file per split. Frames without observed boxes are not negatives."""
    folder = Path(directory) / "annotations"
    require(folder.parent.is_dir() and not folder.is_symlink(), "주석 폴더를 확인하세요.")
    made = not folder.exists()
    folder.mkdir(exist_ok=True)
    created, counts = [], {}
    try:
        for split, data in _projection(rows, frames, progress):
            path = folder / f"instances_{split}.json"
            with path.open("x", encoding="utf-8") as out:
                created.append(path)
                out.write(dumps(data) + "\n")
            counts["annotations/" + path.name] = len(data["annotations"])
            progress("COCO 주석 기록", len(created), len(SPLITS))
    except BaseException:
        for path in created:
            path.unlink(missing_ok=True)
        if made and not any(folder.iterdir()):
            folder.rmdir()
        raise
    return counts


def _indexed(doc, field):
    rows = doc.get(field)
    require(type(rows) is list, f"COCO {field} 목록을 확인하세요.")
    result = {}
    for row in rows:
        require(type(row) is dict, f"{field} 항목이 잘못되었습니다.")
        key = _integer(row.get("id"), f"{field} ID")
        require(key not in result, f"{field}에 중복 ID가 있습니다.")
        result[key] = row
    return result


def _native_images(project, asset, info, index, images):
    sources, seen = {}, set()
    for image in images.values():
        a = identifier(image.get("vr_asset"))
        n = _integer(image.get("vr_ordinal"), "표시 순번")
        require((a, n) not in seen, "같은 영상·순번에 중복 이미지가 있습니다.")
        seen.add((a, n))
        binding = (_sha(image.get("vr_video_sha256")), _integer(image.get("vr_stream"), "스트림"))
        require(sources.setdefault(a, binding) == binding, "같은 영상의 지문·스트림이 다릅니다.")
        _sha(image.get("vr_frame_sha256"))
        _path(image.get("file_name"))
        _size(image)
        _integer(image.get("vr_rgb_crc32"), "RGB 검사값")

    expected = info["sha256"], index.meta["stream"]
    if asset in sources:
        require(sources[asset] == expected, "선택한 영상의 파일 지문 또는 스트림이 다릅니다.")
        source = asset
    else:
        matches = [a for a, binding in sources.items() if binding == expected]
        require(len(matches) == 1, "COCO에서 영상 지문·스트림이 일치하는 원본 하나를 찾을 수 없습니다.")
        source = matches[0]
        local = project.rows("SELECT id FROM assets WHERE sha256=? AND json_extract(meta,'$.stream')=?",
                             expected)
        require(len(local) == 1 and local[0]["id"] == asset and
                not project.rows("SELECT 1 FROM assets WHERE id=?", (source,)),
                "같은 파일의 등록이 모호합니다. 기존 ID가 일치하는 영상을 지정하세요.")

    selected = {}
    for key, image in images.items():
        if image["vr_asset"] != source:
            continue
        n = image["vr_ordinal"]
        require(n < len(index.timeline) and index.signatures[n] == image["vr_rgb_crc32"],
                "표시 순번 또는 RGB 프레임 검사값이 다릅니다.")
        selected[key] = n
    return selected


def _external_images(doc, images):
    videos = doc.get("videos", [])
    require(type(videos) is list and len(videos) <= 1, "여러 영상이 섞인 COCO는 나눠서 가져오세요.")
    video = None
    if videos:
        require(type(videos[0]) is dict, "영상 정보가 잘못되었습니다.")
        video = _integer(videos[0].get("id"), "영상 ID")
    require(len({"video_id" in row for row in images.values()}) <= 1, "영상 ID가 일부에만 있습니다.")
    result, names, ordinals = {}, set(), set()
    for key, image in images.items():
        require(not any(k.startswith("vr_") and k != "vr_ordinal" for k in image),
                "Studio 영상 대응 정보가 불완전합니다.")
        if "video_id" in image:
            other = _integer(image["video_id"], "영상 ID")
            require(video in (None, other), "여러 영상의 이미지가 섞여 있습니다.")
            video = other
        name = _path(image["file_name"]) if "file_name" in image else ""
        match = _EXTRACTED.fullmatch(name.rpartition("/")[2])
        if "vr_ordinal" in image:
            n = _integer(image["vr_ordinal"], "vr_ordinal")
            require(not match or n == int(match[1]) - 1, "파일명과 vr_ordinal이 다릅니다.")
        else:
            require(match and "/" not in name and int(match[1]) > 0,
                    "frame-00000001.png 형식 또는 0 시작 vr_ordinal이 필요합니다.")
            n = int(match[1]) - 1
        require(n not in ordinals and name not in names, "중복된 이미지 파일명 또는 표시 순번입니다.")
        if name:
            names.add(name)
        ordinals.add(n)
        result[key] = n
    return result


def _track(record, n, size):
    require(type(record) is dict, "추적 정보 형식을 확인하세요.")
    key = identifier(record.get("id"))
    rev = _integer(record.get("rev"), "추적 판본", 1)
    event = _name(record.get("event"), "원래 사건")
    subject = _name(record.get("subject"), "물체")
    target = _name(record.get("target"), "원래 보호 대상")
    start = _integer(record.get("start"), "구간 시작")
    stop = _integer(record.get("stop"), "구간 끝")
    require(start <= n < stop <= size, "물체 관측이 사건 구간 또는 영상 밖입니다.")
    require(record.get("visibility") in ("visible", "partial") and
            type(record.get("method")) is str and record["method"] in METHODS,
            "박스 가시성 또는 관측 방법이 잘못되었습니다.")
    return key, (rev, event, subject, target, start, stop)


def _labels(doc, project, asset, event, target, progress, verified=None):
    require(type(doc) is dict and type(doc.get("info", {})) is dict, "COCO 문서 형식을 확인하세요.")
    header = doc.get("info", {})
    _xywh(doc)
    _xywh(header)
    native = "vr_format" in header
    images = _indexed(doc, "images")
    annotations = _indexed(doc, "annotations")
    categories = _indexed(doc, "categories")
    names = {key: _name(row.get("name"), "범주") for key, row in categories.items()}
    info = project.asset(asset)
    index = project.index(asset)
    size = _size(index.meta)
    proof, groups = None, []
    if native:
        require(verified is None, "Studio COCO는 원래 대응표로 검증합니다. 일반 COCO용 추출본 선택을 해제하세요.")
        require(header["vr_format"] in (FORMAT, LEGACY_FORMAT) and header.get("vr_split") in SPLITS and
                names == {1: "object"}, "지원하지 않는 Studio COCO 형식 또는 범주입니다.")
        selected = _native_images(project, asset, info, index, images)
        mapping = _mapping(header["vr_split"], images.values(), annotations.values())
        require(header.get("vr_mapping_sha256") == mapping,
                "원래 추적·프레임 대응 정보가 바뀌었습니다.")
        if header["vr_format"] == FORMAT:
            for key in selected:
                frame = images[key]
                incoming = frame.get("vr_groups")
                lineage = _sha(frame.get("vr_lineage_sha256"))
                require(type(incoming) is list and incoming and incoming == sorted({_sha(g) for g in incoming}),
                        "원래 출처 묶음 목록을 확인하세요.")
                require(not proof or (lineage == proof and incoming == groups), "영상의 출처 묶음 또는 계보가 다릅니다.")
                proof, groups = lineage, incoming
    else:
        require(not any(k.startswith("vr_") for k in header), "Studio 판본 표기가 누락되었습니다.")
        _name(event, "일반 COCO 사건 ID")
        _name(target, "일반 COCO 보호 대상")
        selected = _external_images(doc, images)
    for key, n in selected.items():
        _xywh(images[key])
        require(_size(images[key]) == size and n < len(index.timeline),
                "이미지 크기 또는 프레임 순번이 열린 영상과 다릅니다.")
        if verified:
            require(verified["start"] <= n < verified["stop"] and images[key].get("file_name") == filename(n),
                    f"COCO 이미지가 추출한 PNG의 이름·범위와 다릅니다. {n+1}번 장")

    result, metadata, tracks, seen = [], {}, defaultdict(dict), set()
    for i, (annotation_id, row) in enumerate(sorted(annotations.items()), 1):
        progress("COCO 박스 확인", i, len(annotations))
        image_id = _integer(row.get("image_id"), "이미지 ID")
        category = _integer(row.get("category_id"), "범주 ID")
        require(image_id in images and category in names, "주석이 가리키는 이미지 또는 범주가 없습니다.")
        if image_id not in selected:
            continue
        n = selected[image_id]
        require(_integer(row.get("iscrowd", 0), "iscrowd") == 0, "군집 주석은 물체 하나로 복원할 수 없습니다.")
        _xywh(row)
        bbox = _box(row.get("bbox"), size)
        if not native:
            require(not any(k.startswith("vr_") for k in row), "Studio 주석과 일반 주석이 섞여 있습니다.")
            if "video_id" in row:
                require(_integer(row["video_id"], "주석 영상 ID") == images[image_id].get("video_id"),
                        "주석과 이미지에 다른 영상이 섞여 있습니다.")
            signature = (n, category, bbox)
            require(signature not in seen, "같은 장에 동일한 박스가 중복되었습니다.")
            seen.add(signature)
            subject = f"{names[category]} · COCO #{annotation_id}"
            label = Label(event, subject, target, n, n + 1, track={n: Observation(box=bbox, method="imported")})
            result.append((None, None, label, f"COCO 주석 {annotation_id}에서 박스 가져옴"))
            continue

        require(row.get("vr_asset") == images[image_id]["vr_asset"] and
                _integer(row.get("vr_ordinal"), "주석 순번") == n, "주석과 이미지의 원본 대응이 다릅니다.")
        refs = row.get("vr_tracks")
        require(type(refs) is list and refs, "원래 물체 추적 정보가 없습니다.")
        physical = None
        for item in refs:
            key, fields = _track(item, n, len(index.timeline))
            parent = None
            if header["vr_format"] == FORMAT:
                require("parent" in item and "parent_rev" in item, "상위 주석 기록이 빠졌습니다.")
                if item["parent"] is not None:
                    parent = identifier(item["parent"])
                    _integer(item["parent_rev"], "상위 주석 판본", 1)
                else:
                    require(item["parent_rev"] is None, "연결되지 않은 상위 판본입니다.")
            fields = (*fields, parent, item.get("parent_rev"))
            obj = (n, identity(fields[1]), identity(fields[2]))
            require(physical in (None, obj) and obj not in seen, "물체가 중복되거나 잘못 묶였습니다.")
            require(metadata.setdefault(key, fields) == fields and n not in tracks[key],
                    "추적 정보가 일치하지 않거나 한 장에 같은 추적 ID가 중복되었습니다.")
            tracks[key][n] = Observation(item["visibility"], box=bbox, method="imported")
            physical = obj
        seen.add(physical)

    for key, (rev, old_event, subject, original_target, start, stop, parent, _) in sorted(metadata.items()):
        # Preserve incident identity across cameras, import calls and CSV/COCO.
        label = Label(old_event, subject, original_target, start, stop, track=tracks[key])
        result.append((key, parent, label, f"COCO 추적 {key} r{rev}에서 박스 가져옴"))
    require(result, "선택한 영상으로 가져올 객체 박스가 없습니다.")
    return result, groups, proof


def import_coco(project: Project, asset: str, path: Path, actor: str, *, event: str = "", target: str = "",
                progress=quiet, frames_manifest: Path | None = None) -> list[Revision]:
    """Only the user's optional extraction manifest can enable reading local PNGs."""
    progress("COCO 읽기", 0, 1)
    path = Path(path).resolve()
    stamps = {path: file_identity(path)}
    data = parse_json(path.read_text(encoding="utf-8-sig"))
    verified = None
    if frames_manifest is not None:
        verified = verify_extraction(project, asset, frames_manifest, progress, file_stamps=stamps)
    else:
        project.verify_file(asset, progress, file_stamps=stamps)
    rows, groups, proof = _labels(data, project, asset, event, target, progress, verified)
    warnings = ("COCO 박스만 가져왔습니다. 추적·가시성·사건 구간을 검수하세요. 접촉·위험 판정은 미상입니다.",)
    saved = []
    with project.db(True) as db:
        batch = _DraftBatch(db, actor)
        if proof:
            require(_live_proofs(batch.ctx)(asset, None) == proof,
                    "영상 계보·출처·역할 또는 촬영 시계가 원래 COCO 자료와 다릅니다. 영상 정보를 확인하세요.")
            batch.bind_groups(asset, groups)
        else:
            warnings += ("원래 출처 묶음을 확인할 수 없습니다. 사건·중복·계보를 검토하세요.",)
        for i, (key, parent, label, reason) in enumerate(rows, 1):
            if verified:
                reason += " · 추출 PNG 대조 · frames.json SHA-256 " + verified["manifest_sha256"]
            saved.append(batch.add(asset, label, reason, warnings, key=key, parent_id=parent))
            progress("COCO 초안 저장", i, len(rows))
        check_files(stamps)
    return saved
