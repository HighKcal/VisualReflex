"""Optional, externally measured camera-clock intervals for original display ordinals."""
from __future__ import annotations

import csv
from fractions import Fraction
import hashlib
import json
from pathlib import Path
import re

from .media import DEMO_TAG, EDIT_TAG, Index, quiet
from .project import Project, dumps, new_output


STATUS = {"measured": "측정됨", "missing": "기록 누락", "unknown": "미상"}
REFERENCE = {"exposure_start": "노출 시작", "exposure_midpoint": "노출 중간",
             "exposure_end": "노출 끝", "first_row_start": "첫 행 노출 시작"}
_COLUMNS = ["source_sha256", "stream", "time_base", "ordinal", "pts", "clock_id",
            "reference", "status", "lower_ns", "upper_ns", "evidence", "table_sha256"]


def _source(info, index):
    if index.meta.get("studio_tag") == DEMO_TAG:
        raise ValueError("Studio 모의 예제에는 실제 카메라 노출 시각을 연결할 수 없습니다.")
    if info.get("kind") != "original" or index.meta.get("studio_tag") == EDIT_TAG:
        raise ValueError("촬영 기록은 가져온 원본 영상에만 연결할 수 있습니다.")
    if (type(info.get("frames")) is not int or info["frames"] != len(index.timeline)
            or not isinstance(info.get("sha256"), str)
            or not re.fullmatch("[0-9a-f]{64}", info["sha256"])
            or type(index.meta.get("stream")) is not int):
        raise ValueError("원본 영상의 지문·스트림·장수를 확인하세요.")
    return info["sha256"], index.meta["stream"], str(index.timeline.base)


def _fingerprint(data):
    body = {k: v for k, v in data.items() if k != "sha256"}
    return hashlib.sha256(dumps(body).encode("utf-8")).hexdigest()


def _text(value):
    # Evidence is a portable log identifier or concise description, never a local file path.
    return (type(value) is str and bool(value) and value.strip() == value and value.isprintable()
            and value[0] not in "=+-@" and not re.search(r"(?:^|[^\w])(?:/|\\|[A-Za-z]:[/\\])", value))


def validate_capture(info: dict, index: Index, data: dict | None) -> None:
    """Check a JSON snapshot against an original asset and its raw PTS. None means absent."""
    if data is None:
        return
    identity = _source(info, index)
    if (type(data) is not dict or set(data) != {"version", "source_sha256", "stream", "time_base",
                                               "clock_id", "reference", "rows", "sha256"}
            or type(data["version"]) is not int or data["version"] != 1):
        raise ValueError("촬영 기록 형식 또는 판본이 맞지 않습니다.")
    if (type(data["stream"]) is not int
            or (data["source_sha256"], data["stream"], data["time_base"]) != identity):
        raise ValueError("대상 영상의 지문·스트림·시간 단위가 다릅니다.")
    if (not _text(data["clock_id"]) or len(data["clock_id"]) > 128 or type(data["reference"]) is not str
            or data["reference"] not in REFERENCE):
        raise ValueError("센서 시계 ID와 노출 기준을 확인하세요.")
    rows = data["rows"]
    if type(rows) is not list or len(rows) != len(index.timeline):
        raise ValueError("원본 영상의 모든 장을 한 줄씩 기록하세요.")
    previous = None
    for i, (row, stamp) in enumerate(zip(rows, index.timeline.stamps, strict=True)):
        if type(row) is not list or len(row) != 6:
            raise ValueError(f"원본 {i+1}번의 기록 형식이 잘못되었습니다.")
        ordinal, pts, status, lower, upper, evidence = row
        if (type(ordinal) is not int or ordinal != i or type(pts) is not type(stamp.pts)
                or pts != stamp.pts):
            raise ValueError(f"원본 {i+1}번의 순번 또는 원시 PTS가 다릅니다.")
        if type(status) is not str or status not in STATUS or not _text(evidence):
            raise ValueError(f"원본 {i+1}번의 상태와 근거를 확인하세요. 절대 경로는 제외하세요.")
        if status == "measured":
            if type(lower) is not int or type(upper) is not int or lower >= upper:
                raise ValueError(f"원본 {i+1}번에 하한 < 상한인 정수 ns 구간을 입력하세요.")
            if previous is not None and (lower <= previous[0] or upper <= previous[1]):
                raise ValueError(f"원본 {i+1}번의 측정 하한과 상한이 순서대로 증가하지 않습니다.")
            previous = lower, upper
        elif lower is not None or upper is not None:
            raise ValueError(f"원본 {i+1}번은 미상 또는 기록 누락입니다. 시각 칸을 비우세요.")
    if previous is None:
        raise ValueError("측정된 구간이 없습니다. 센서 기록이 없으면 표를 연결하지 마세요.")
    if data["sha256"] != _fingerprint(data):
        raise ValueError("촬영 기록의 내용 지문이 다릅니다.")


def _integer(text):
    if not text:
        return None
    if not re.fullmatch(r"0|-?[1-9][0-9]*", text):
        raise ValueError("정수는 소수점·지수·공백 없이 입력하세요.")
    return int(text)


def read_capture(path: Path, info: dict, index: Index, progress=quiet) -> dict:
    """Read a complete candidate. Nothing is committed during preview."""
    sha, stream, base = _source(info, index)
    rows = []
    n = len(index.timeline)
    with Path(path).open(encoding="utf-8-sig", newline="") as source:
        reader = csv.reader(source, strict=True)
        try:
            if next(reader, None) != _COLUMNS:
                raise ValueError("CSV 머리글이 다릅니다. 이 영상의 양식을 사용하세요.")
            for i, cells in enumerate(reader):
                if i % 256 == 0:
                    progress("촬영 기록 읽기", i, n)
                if i >= n or len(cells) != len(_COLUMNS):
                    raise ValueError("행 또는 열 수가 맞지 않습니다.")
                if cells[:3] != [sha, str(stream), base]:
                    raise ValueError("원본 지문·스트림·시간 단위가 다릅니다.")
                if i == 0:
                    clock, reference, digest = cells[5], cells[6], cells[11]
                elif (cells[5], cells[6], cells[11]) != (clock, reference, digest):
                    raise ValueError("시계 ID·노출 기준·표 지문은 모든 행에서 같아야 합니다.")
                rows.append([_integer(cells[3]), _integer(cells[4]), cells[7],
                             _integer(cells[8]), _integer(cells[9]), cells[10]])
        except (csv.Error, ValueError) as exc:
            raise ValueError(f"CSV {reader.line_num}행 · {exc}") from exc
    if not rows:
        raise ValueError("CSV에 촬영 기록이 없습니다.")
    data = dict(version=1, source_sha256=sha, stream=stream, time_base=base,
                clock_id=clock, reference=reference, rows=rows)
    data["sha256"] = digest or _fingerprint(data)
    validate_capture(info, index, data)
    progress("촬영 기록 검증", n, n)
    return data


def write_capture(path: Path, info: dict, index: Index, data=None, progress=quiet) -> Path:
    """Create a new CSV. The blank template only pre-fills known display data."""
    sha, stream, base = _source(info, index)
    validate_capture(info, index, data)
    path = Path(path)
    n = len(index.timeline)
    with new_output(path, encoding="utf-8-sig") as target:
        writer = csv.writer(target)
        writer.writerow(_COLUMNS)
        for i, stamp in enumerate(index.timeline.stamps):
            if i % 256 == 0:
                progress("촬영 기록 CSV 저장", i, n)
            cells = [sha, stream, base, i, stamp.pts]
            if data is None:
                cells.extend(["", "", "unknown", "", "", "", ""])
            else:
                cells.extend([data["clock_id"], data["reference"], *data["rows"][i][2:],
                              data["sha256"]])
            writer.writerow(cells)
        progress("촬영 기록 CSV 저장", n, n)
    return path


def capture_source(project: Project, asset: str):
    """Resolve only the base-image branch. A repeated frame keeps one source ordinal."""
    info = project.asset(asset)
    ordinals = range(info["frames"])
    seen, edits = set(), set()
    while info["kind"] != "original":
        if asset in seen:
            raise ValueError("원본 연결이 순환합니다.")
        seen.add(asset)
        link = next((p for p in project.parents(asset) if p["role"] == "source"), None)
        mapping = project.mapping(asset)
        if not link or not isinstance(mapping, list) or len(mapping) != info["frames"]:
            raise ValueError("원본 장 대응 기록이 맞지 않습니다.")
        edit = json.loads(info["recipe"])["edit"]
        if info["kind"] == "composite":
            edits.add("합성")
        if edit["fps"] or edit["stride"] != 1:
            edits.add("재표본")
        if Fraction(edit["speed"]) != 1:
            edits.add("배속 변경")
        asset = link["parent"]
        info = project.asset(asset)
        start, stop = link["start"], link["stop"]
        if not 0 <= start < stop <= info["frames"]:
            raise ValueError("부모 영상의 구간이 맞지 않습니다.")
        for i, item in enumerate(mapping):
            if (not isinstance(item, list) or len(item) != 2 or type(item[0]) is not int
                    or not start <= item[0] < stop or (i and item[0] < mapping[i - 1][0])):
                raise ValueError("부모 영상의 장 대응이 잘못되었습니다.")
        ordinals = [mapping[i][0] for i in ordinals]
    index = project.index(asset)
    _source(info, index)
    return info, index, ordinals, edits
