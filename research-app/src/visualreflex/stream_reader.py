"""Read VisualReflex stream/1 with just the standard library and NumPy.

This module can be copied on its own. It never opens a Studio project or
private annotations. Only Frame crosses the boundary to the consumer.
"""
from dataclasses import dataclass
from fractions import Fraction
from hashlib import file_digest, sha256
import json
import os
from pathlib import Path
import re
import stat
import zlib

import numpy as np


FORMAT = "visualreflex.stream/1"
SPLITS = ("train", "val", "test")
INPUT = ("time.jsonl", "rgb.bin")
MAX_MANIFEST = 64 * 2**20
MAX_TIME_LINE = 512


@dataclass(frozen=True, slots=True)
class Frame:
    rgb: np.ndarray
    ordinal: int
    elapsed_pts_s: Fraction | None
    pts_status: str


def _require(valid, message):
    if not valid:
        raise ValueError(message)


def _stamp(info):
    _require(stat.S_ISREG(info.st_mode), "일반 파일만 읽을 수 있습니다.")
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def _check_file(path, handle, stamp):
    _require(_stamp(os.fstat(handle.fileno())) == stamp == _stamp(path.lstat()),
             "읽는 동안 연속 입력 파일이 변경됐습니다.")


def _directory(path, names=None, *, guard=None):
    info = path.lstat()
    _require(stat.S_ISDIR(info.st_mode), "링크가 아닌 연속 입력 폴더가 필요합니다.")
    if guard is not None:
        stamp = info.st_dev, info.st_ino, info.st_mtime_ns, info.st_ctime_ns
        _require(guard.setdefault(path, stamp) == stamp, "읽는 동안 연속 입력 폴더가 변경됐습니다.")
    if names is not None:
        _require({p.name for p in path.iterdir()} == set(names), "연속 입력 폴더에 누락되거나 추가된 항목이 있습니다.")
    return path


def _hash(value):
    return isinstance(value, str) and re.fullmatch("[0-9a-f]{64}", value)


def _unique(pairs):
    row = dict(pairs)
    _require(len(row) == len(pairs), "연속 입력 JSON에 중복 키가 있습니다.")
    return row


def _manifest(folder, expected):
    path = _directory(folder) / "manifest.json"
    stamp = _stamp(path.lstat())
    _require(_hash(expected) and 0 < stamp[2] <= MAX_MANIFEST, "목차 크기와 외부 기준 지문을 확인하세요.")
    with path.open("rb") as handle:
        raw = handle.read(stamp[2] + 1)
        _check_file(path, handle, stamp)
    _require(sha256(raw).hexdigest() == expected, "목차가 보관한 기준 지문과 다릅니다.")
    doc = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique)
    _require(isinstance(doc, dict) and set(doc) == {"format", "snapshot_sha256", "private_sha256", "streams"}
             and doc["format"] == FORMAT and _hash(doc["snapshot_sha256"]) and _hash(doc["private_sha256"])
             and isinstance(doc["streams"], list) and doc["streams"], "연속 입력 형식 또는 목록이 잘못됐습니다.")
    seen = set()
    for row in doc["streams"]:
        _require(isinstance(row, dict) and set(row) == {"key", "split", "width", "height", "frames", "files"}
                 and isinstance(row["key"], str) and re.fullmatch("[0-9a-f]{32}", row["key"])
                 and row["key"] not in seen and row["split"] in SPLITS, "연속 입력의 식별자·분할을 확인하세요.")
        _require(all(type(row[k]) is int and row[k] > 0 for k in ("width", "height", "frames"))
                 and row["width"] * row["height"] <= 40_000_000, "연속 입력의 크기·장수를 확인하세요.")
        _require(isinstance(row["files"], dict) and set(row["files"]) == set(INPUT)
                 and all(_hash(value) for value in row["files"].values()), "연속 입력의 파일 지문을 확인하세요.")
        seen.add(row["key"])
    return doc["streams"], stamp


def _max_encoded(size):
    return size + size // 100 + 64


def read_rgb(handle, width, height):
    """One independent, length-prefixed zlib stream. Bound input and expansion."""
    size = 3 * width * height
    prefix = handle.read(4)
    count = int.from_bytes(prefix, "big")
    _require(len(prefix) == 4 and 0 < count <= _max_encoded(size), "RGB 블록 길이가 잘못됐습니다.")
    encoded = handle.read(count)
    _require(len(encoded) == count, "RGB 블록이 잘렸습니다.")
    decoder = zlib.decompressobj()
    try:
        raw = decoder.decompress(encoded, size + 1)
    except zlib.error as exc:
        raise ValueError("RGB 압축 자료가 손상됐습니다.") from exc
    _require(len(raw) == size and decoder.eof and not decoder.unused_data, "RGB 크기 또는 끝이 다릅니다.")
    return prefix, encoded, np.frombuffer(raw, dtype=np.uint8).reshape(height, width, 3)


def _time(handle, ordinal, previous, seen_pts):
    line = handle.readline(MAX_TIME_LINE)
    _require(line.endswith(b"\n"), "표시 시각 행이 잘리거나 너무 깁니다.")
    row = json.loads(line.decode("utf-8"), object_pairs_hook=_unique)
    _require(isinstance(row, dict) and set(row) == {"ordinal", "pts_status", "elapsed_pts_s"}
             and type(row["ordinal"]) is int and row["ordinal"] == ordinal, "표시 순번·시각 필드가 다릅니다.")
    status, elapsed = row["pts_status"], row["elapsed_pts_s"]
    if status == "observed":
        _require(isinstance(elapsed, str) and re.fullmatch("[0-9]+(/[1-9][0-9]*)?", elapsed),
                 "경과 PTS는 분수 초로 표기해야 합니다.")
        elapsed = Fraction(elapsed)
        _require((ordinal == 0 and elapsed == 0) or (previous is not None and elapsed > previous),
                 "관측한 경과 PTS가 증가하지 않습니다.")
    else:
        _require(status in ("missing", "duplicate", "regression", "no_origin") and elapsed is None
                 and (seen_pts or status not in ("duplicate", "regression"))
                 and (ordinal or status == "missing") and (status != "no_origin" or previous is None),
                 "경과 PTS와 누락·이상 상태가 맞지 않습니다.")
    return status, elapsed


def replay(folder, split, expected, begin):
    """Call begin() once per video, then its callback once per display frame.

    Pass the SHA-256 returned at export through a trusted channel. Verify the
    chosen split before delivering anything. Never pass paths or iterators to
    the callback, nor prefetch a next frame while it is running.
    """
    _require(split in SPLITS, "train, val, test 중 한 분할을 지정하세요.")
    folder = Path(folder).expanduser().absolute()
    entries, stamp = _manifest(folder, expected)
    rows = [row for row in entries if row["split"] == split]
    directories = {}
    root = _directory(_directory(folder / "inputs") / split, [row["key"] for row in rows], guard=directories)
    files_seen = {folder / "manifest.json": stamp}
    checked = []
    for row in rows:
        directory = _directory(root / row["key"], INPUT, guard=directories)
        files = []
        block_size = 4 + _max_encoded(3 * row["width"] * row["height"])
        for name in INPUT:
            path = directory / name
            stamp = _stamp(path.lstat())
            limit = MAX_TIME_LINE if name == "time.jsonl" else block_size
            _require(0 < stamp[2] <= row["frames"] * limit, f"{name}의 크기와 장수가 맞지 않습니다.")
            with path.open("rb") as handle:
                _require(file_digest(handle, "sha256").hexdigest() == row["files"][name],
                         f"{name}의 지문이 목차와 다릅니다.")
                _check_file(path, handle, stamp)
            files.append((path, stamp))
            files_seen[path] = stamp
        checked.append((row, files))

    def unchanged():
        # Do not inspect private evidence or other splits, even at completion.
        _directory(folder)
        _directory(folder / "inputs")
        for directory in directories:
            _directory(directory, guard=directories)
        for file, saved in files_seen.items():
            _require(_stamp(file.lstat()) == saved, "읽는 동안 연속 입력 파일이 변경됐습니다.")

    unchanged()
    count = 0
    for row, ((times, t_stamp), (images, i_stamp)) in checked:
        consumer = begin()
        previous = None
        seen_pts = False
        with times.open("rb") as clock, images.open("rb") as rgb:
            _check_file(times, clock, t_stamp)
            _check_file(images, rgb, i_stamp)
            for ordinal in range(row["frames"]):
                status, elapsed = _time(clock, ordinal, previous, seen_pts)
                seen_pts |= status in ("observed", "no_origin")
                if elapsed is not None:
                    previous = elapsed
                pixels = read_rgb(rgb, row["width"], row["height"])[2]
                _check_file(times, clock, t_stamp)
                _check_file(images, rgb, i_stamp)
                consumer(Frame(pixels, ordinal, elapsed, status))
                count += 1
            _require(not clock.read(1) and not rgb.read(1), "연속 입력 끝에 추가 자료가 있습니다.")
            _check_file(times, clock, t_stamp)
            _check_file(images, rgb, i_stamp)
    unchanged()
    return count
