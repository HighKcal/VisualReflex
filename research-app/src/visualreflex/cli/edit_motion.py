"""Translate an explicit observation or an approved run into Studio motion keys."""
from __future__ import annotations

from dataclasses import replace

from ..audit import require, same
from ..edit import Motion, rate, register_plate
from ..exchange import _ledger_hash
from ..labels import LabelBook
from ..motion import Box
from ..projection import SphereProjection
from .common import read_json


def _boxes(data, start, stop):
    require(isinstance(data, dict) and data, '박스는 {"0":[x,y,w,h], ...} 형식입니다.')
    keys = {}
    for key, box in data.items():
        require(key.isdecimal() and str(int(key)) == key and start <= int(key) < stop,
                f"구간 안의 0 시작 순번을 사용하세요. ({key})")
        require(isinstance(box, list) and len(box) == 4, f"{key}번 박스는 [x,y,w,h] 형식입니다.")
        keys[int(key)] = Box(*box)
    require(start in keys and stop-1 in keys, "구간의 첫 장과 마지막 장에 박스를 지정하세요.")
    return keys


def observation_keys(ctx, asset, index, start, stop, spec):
    if "label" in spec:
        require(not {"observed", "method", "source"}.intersection(spec),
                "승인 주석과 직접 입력한 박스는 함께 쓸 수 없습니다.")
        require(isinstance(spec["label"], str), "승인 주석 ID를 지정하세요.")
        key = ctx.label(spec.pop("label"))
        book = LabelBook(ctx.project)
        rev = next((r for r in book.box_tracks(asset, start, stop) if r.id == key), None)
        require(rev is not None, "현재 영상의 구간 전체에 보임 박스가 있는 유효한 승인 주석이 필요합니다.")
        require(same(spec.pop("revision", rev.rev), rev.rev) and book.get(key) == rev,
                "주석이 바뀌었습니다. 최신 승인본을 확인하세요.")
        boxes = {i: Box(*rev.label.track[i].box) for i in range(start, stop)}
        return boxes, dict.fromkeys(boxes, f"label:{key}:r{rev.rev}")

    require("method" not in spec or "source" in spec, "추적 제안 파일에는 원본 지문과 표시 시각이 필요합니다.")
    if "source" in spec:
        expected = dict(sha256=ctx.project.asset(asset)["sha256"], asset=asset,
                        stream=index.meta["stream"], timeline_sha256=_ledger_hash(index.records(), index.meta))
        require(same(spec.pop("source"), expected), "추적한 영상의 ID·내용·스트림·표시 시각이 다릅니다.")
    keys = _boxes(spec.pop("observed", None), start, stop)
    methods = dict.fromkeys(keys, "manual")
    if "method" in spec:
        method = spec.pop("method")
        require(method in ("color", "template"), "추적 방식은 color 또는 template입니다.")
        for i in keys:
            if i != start:
                methods[i] = "suggested_color" if method == "color" else "suggested"
    return keys, methods


def read_motion(ctx, value, asset, index, start, stop):
    spec = read_json(value)
    require(isinstance(spec, dict), "--motion은 원본 관측 키 또는 승인 주석을 담은 JSON 객체입니다.")
    observed, methods = observation_keys(ctx, asset, index, start, stop, spec)
    projection = None
    target = {}
    if "projection" in spec:
        require("target" not in spec, "가상 투영과 직접 만든 목표 박스 중 하나를 선택하세요.")
        projection = SphereProjection(**spec.pop("projection"))
        target = projection.track(index.timeline, start, stop)
    elif "target" in spec:
        target = _boxes(spec.pop("target"), start, stop)
    require("tempo" not in spec or target, "목표가 없으면 --paths와 --tempos로 경로와 물체 배속을 정하세요.")
    tempo = str(rate(spec.pop("tempo", "1"), "물체 배속"))

    plate = None
    if "plate" in spec:
        ref = spec.pop("plate")
        require(isinstance(ref, list) and len(ref) == 2 and isinstance(ref[0], str),
                "빈 배경은 [영상 ID 또는 이름, 0 시작 순번] 형식입니다.")
        plate = ctx.asset(ref[0]), ref[1]
        require(type(plate[1]) is int and 0 <= plate[1] < ctx.project.asset(plate[0])["frames"],
                "빈 배경의 순번을 확인하세요.")
    align = spec.pop("align", None)
    omitted = spec.pop("omit", [])
    fallback = spec.pop("allow_inpaint", False)
    require(type(fallback) is bool and isinstance(omitted, list) and all(type(i) is int for i in omitted),
            "allow_inpaint는 참·거짓, omit은 직접 제외할 순번 배열입니다.")
    require(align is not None or not (omitted or fallback), "omit·allow_inpaint에는 align이 필요합니다.")
    unknown = spec.keys() - {"shape", "feather", "padding", "difference", "occluder", "polygon"}
    require(not unknown, f"알 수 없는 물체 설정입니다. {', '.join(sorted(unknown))}")
    if "polygon" in spec:
        require(spec.setdefault("shape", "polygon") == "polygon", "다각형을 사용하려면 shape을 polygon으로 지정하세요.")
        spec["polygon"] = tuple(tuple(point) for point in spec["polygon"])
    if "occluder" in spec:
        spec["occluder"] = tuple(spec["occluder"])
    motion = Motion("move" if target else "restore", observed, target, methods=methods,
                    projection=projection, plate=plate, tempo=tempo, **spec)
    motion.validate(index.timeline, start, stop)
    if align is not None:
        fit = register_plate(ctx.project, asset, motion, start, stop, align, ctx.progress)
        require(not fit.rejected or fallback,
                f"배경 정렬 {fit.rejected}장 보류. 주변 보간과 빈 배경 없는 물체 분리를 허용하려면 "
                "차분을 끄고 allow_inpaint를 true로 설정하세요.")
        motion = replace(motion, alignment=replace(fit, omitted=tuple(sorted(omitted))))
        motion.validate(index.timeline, start, stop)
    return motion
