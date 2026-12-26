"""PyAV input and indexed random access to decoded, display-oriented RGB frames."""
from __future__ import annotations

import hashlib
import os
import re
from bisect import bisect_left
from collections import OrderedDict
from contextlib import AbstractContextManager
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path
from typing import Callable, Iterator
from zlib import crc32

import av
import cv2
import numpy as np

from .timing import Stamp, Timeline

# Deliberately free of paths, hashes and project IDs. A positive marker
# disallows claims about an original. Its absence proves nothing.
EDIT_TAG = "VisualReflex Studio / derivative / project required"
DEMO_TAG = "VisualReflex Studio / synthetic demonstration"


class Cancelled(Exception):
    """An operation was cancelled before publishing its results."""


Progress = Callable[[str, int, int], None]


def quiet(_phase: str, _current: int, _total: int):
    pass


def file_hash(path: Path, progress: Progress = quiet) -> str:
    original = path.stat()
    total = original.st_size
    digest = hashlib.sha256()
    with path.open("rb") as source:
        while block := source.read(2**20):
            digest.update(block)
            progress("파일 확인", source.tell(), total)
        if (source.tell() != total or stat_identity(os.fstat(source.fileno())) != stat_identity(original)
                or file_identity(path) != stat_identity(original)):
            raise ValueError(f"지문 확인 중 파일이 바뀌었습니다. · {path.name}")
    return digest.hexdigest()


def _fraction(q, default=None):
    if q is not None and q.numerator > 0 and q.denominator > 0:
        return Fraction(q.numerator, q.denominator)
    return default


def _track_duration(stream):
    """Matroska stores a per-track end tag even when stream.duration is absent."""
    tag = next((v for k, v in stream.metadata.items() if k.casefold() == "duration"), "")
    match = re.fullmatch(r"(\d{1,8}):([0-5]\d):([0-5]\d(?:\.\d{1,12})?)", tag)
    if match:
        h, m, s = match.groups()
        return int(h) * 3600 + int(m) * 60 + Fraction(s)
    return None


def stat_identity(info):
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def file_identity(path):
    return stat_identity(path.stat())


def check_files(stamps):
    """Recheck files already read in full before publishing their results."""
    for path, expected in stamps.items():
        try:
            if stat_identity(path.lstat()) != expected:
                raise ValueError(f"검사 중에 보관본이 바뀌었습니다. {path.name}")
        except FileNotFoundError:
            raise ValueError(f"검사 중에 보관본이 사라졌습니다. {path.name}") from None


def open_local(path: Path):
    """Local media only. Reject external manifests instead of fetching resources."""
    if not path.is_file():
        raise FileNotFoundError(f"영상 파일을 찾을 수 없습니다. {path.name}")
    c = av.open(str(path.resolve()), options={"protocol_whitelist": "file"})
    if c.format.name in {"hls", "dash", "concat", "sdp", "image2", "image2pipe"}:
        c.close()
        raise ValueError("단일 영상 파일을 선택하세요.")
    # Honor the visible rectangle even when a decoder would round the left
    # crop down for CPU alignment. RGB arrays are made contiguous by _rgb.
    for track in c.streams.video:
        track.cctx.flags |= av.codec.context.Flags.unaligned
    return c


def _video_streams(container):
    return [s for s in container.streams.video if not s.disposition & av.stream.Disposition.attached_pic]


def video_tracks(path: Path) -> dict[str, int]:
    """Stream indices belong to the container, including its non-video tracks."""
    with open_local(path) as container:
        tracks = {}
        for stream in _video_streams(container):
            ctx = stream.cctx
            title = stream.metadata.get("title", "")[:60]
            name = f"#{stream.index}    {ctx.name}    {ctx.width}×{ctx.height}    {title}".strip()
            tracks[name] = stream.index
        if not tracks:
            raise ValueError("영상 스트림이 없는 파일입니다.")
        return tracks


def _decode(c, stream, empty_packets: list | None = None) -> Iterator:
    for packet in c.demux(stream):
        # A timed zero-length Theora packet is not the un-timed drain packet.
        # Preserve its location. This packet contains no new decoded picture.
        if stream.cctx.name == "theora" and packet.size == 0 and packet.pts is not None:
            if empty_packets is not None:
                empty_packets.append([packet.pts, packet.duration])
            continue
        for frame in packet.decode():
            if frame.is_corrupt:
                raise ValueError(f"손상된 영상 프레임입니다 (PTS {frame.pts}).")
            yield frame


def _orientation(frame) -> tuple[int, bool, list[int] | None]:
    # DISPLAYMATRIX is in row-vector convention. Factor each signed orthogonal
    # transformation into a counterclockwise rotation and a final horizontal flip.
    for kind, side in frame.side_data.items():
        if kind.name != "DISPLAYMATRIX":
            continue
        matrix = np.frombuffer(bytes(side), dtype=np.int32).reshape(3, 3)
        linear = matrix[:2, :2] / 65536
        if np.array_equal(matrix[:2, 2], [0, 0]) and matrix[2, 2] == 1 << 30:
            for k in range(4):
                r = np.linalg.matrix_power(np.array([[0, -1], [1, 0]]), k)
                for mirror in [False, True]:
                    expected = r @ np.diag([-1 if mirror else 1, 1])
                    if np.allclose(linear, expected, atol=1e-4, rtol=0):
                        return k, mirror, matrix.ravel().tolist()
        raise ValueError("직각 회전과 반전 이외의 표시 행렬은 지원하지 않습니다.")
    return 0, False, None


def _rgb(frame, meta: dict) -> np.ndarray:
    if (frame.width, frame.height) != (meta["coded_width"], meta["coded_height"]):
        raise ValueError("영상 중간에 해상도가 바뀌었습니다. 구간별로 분리해 주세요.")
    rgb = frame.to_ndarray(format="rgb24")
    if meta["turns"]:
        rgb = np.rot90(rgb, meta["turns"])
    if meta["mirror"]:
        rgb = rgb[:, ::-1]
    return np.ascontiguousarray(rgb)


def jpeg(rgb: np.ndarray, width=208, height=120) -> bytes:
    h, w = rgb.shape[:2]
    scale = min(width / w, height / h, 1)
    if scale < 1:
        rgb = cv2.resize(rgb, (max(1, round(w * scale)), max(1, round(h * scale))),
                         interpolation=cv2.INTER_AREA)
    ok, data = cv2.imencode(".jpg", cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR),
                            [cv2.IMWRITE_JPEG_QUALITY, 85])
    if not ok:
        raise ValueError("미리보기 생성 실패")
    return data.tobytes()


@dataclass(slots=True)
class Index:
    meta: dict
    timeline: Timeline
    signatures: list[int]
    thumbnails: dict[int, bytes]
    # Transient. A restored index must not be used to register different bytes.
    file_stamp: tuple | None = None

    def records(self) -> list:
        return [[s.pts, s.duration, s.key, code]
                for s, code in zip(self.timeline.stamps, self.signatures, strict=True)]

    @classmethod
    def restore(cls, meta, records, thumbnails=None):
        t = Timeline((Stamp(p, d, key) for p, d, key, _ in records), Fraction(meta["base"]),
                     Fraction(meta["nominal"]) if meta.get("nominal") else None)
        return cls(meta, t, [r[3] for r in records], thumbnails or {})


def scan(path: Path, progress: Progress = quiet, stream_id: int | None = None) -> Index:
    """The first full sequential decode is authoritative for display ordinals."""
    original = file_identity(path)
    with open_local(path) as c:
        streams = _video_streams(c)
        stream = next((s for s in streams if stream_id is None or s.index == stream_id), None)
        if stream is None:
            raise ValueError("영상 스트림이 없는 파일입니다.")
        base = _fraction(stream.time_base)
        if not base:
            raise ValueError("영상 시간 단위를 확인할 수 없습니다.")
        rate = _fraction(stream.average_rate) or _fraction(stream.guessed_rate)
        sar = _fraction(stream.sample_aspect_ratio, Fraction(1))
        ctx = stream.cctx
        meta = {
            "codec": ctx.name, "container": c.format.name,
            "stream": stream.index, "video_streams": [s.index for s in streams],
            "audio_streams": len(c.streams.audio), "decoder": f"PyAV {av.__version__}",
            "avcodec": ".".join(map(str, av.library_versions["libavcodec"])),
            "base": str(base), "nominal": str(rate) if rate else None,
            "stream_start": stream.start_time, "stream_duration": stream.duration,
            "container_start_us": c.start_time, "container_duration_us": c.duration,
            "reported_frames": stream.frames, "source_sar": str(sar),
            "bitrate": ctx.bit_rate or c.bit_rate, "b_frames": bool(ctx.has_b_frames),
            "empty_packets": [], "warnings": [],
        }
        tag = c.metadata.get("comment")
        if tag in (EDIT_TAG, DEMO_TAG):
            meta["studio_tag"] = tag
        stamps, signatures, thumbnails = [], [], {}
        thumb_step = 1
        for i, frame in enumerate(_decode(c, stream, meta["empty_packets"])):
            progress("프레임 색인", i + 1, stream.frames or 0)
            if _fraction(frame.time_base) != base:
                raise ValueError("중간에 프레임 시간 단위가 바뀌었습니다.")
            decoded_sar = _fraction(ctx.sample_aspect_ratio, sar)
            color = (frame.format.name, int(frame.color_range), int(frame.colorspace),
                     int(frame.color_trc), int(frame.color_primaries))
            if i == 0:
                first_sar, first_color = decoded_sar, color
                k, mirror, matrix = _orientation(frame)
                meta.update(
                    coded_width=frame.width, coded_height=frame.height, matrix=matrix,
                    turns=k, mirror=mirror, sar=str(1 / sar if k % 2 else sar),
                    width=frame.height if k % 2 else frame.width,
                    height=frame.width if k % 2 else frame.height, pixel_format=frame.format.name,
                    color_range=int(frame.color_range), colorspace=int(frame.colorspace),
                    transfer=int(frame.color_trc), color_primaries=int(frame.color_primaries),
                )
                if frame.width * frame.height > 40_000_000:
                    raise ValueError("영상 크기가 처리 한도(40 MP)를 초과합니다.")
            elif decoded_sar != first_sar:
                raise ValueError(f"{i + 1}번째에서 픽셀 종횡비가 바뀌었습니다. 영상을 분리해 주세요.")
            elif color != first_color:
                raise ValueError(f"{i + 1}번째에서 픽셀 형식·색 정보가 바뀌었습니다. 영상을 분리해 주세요.")
            elif len(frame.side_data):
                k, mirror, matrix = _orientation(frame)
                if matrix and (k, mirror) != (meta["turns"], meta["mirror"]):
                    raise ValueError("영상 도중 표시 방향이 바뀌었습니다.")
            rgb = _rgb(frame, meta)
            stamps.append(Stamp(frame.pts, frame.duration, bool(frame.key_frame)))
            signatures.append(crc32(rgb))
            if i % thumb_step == 0:
                thumbnails[i] = jpeg(rgb)
                if len(thumbnails) > 40:
                    thumb_step *= 2
                    thumbnails = {n: v for n, v in thumbnails.items() if n % thumb_step == 0}
        if not stamps:
            raise ValueError("디코딩된 영상 프레임이 없습니다.")
        thumbnails[len(stamps) - 1] = jpeg(rgb)
        timeline = Timeline(stamps, base, rate)
        warnings = meta["warnings"]
        if meta["reported_frames"] and meta["reported_frames"] != len(stamps):
            warnings.append("컨테이너의 장수와 실제 디코드 장수가 다릅니다.")
        if meta["empty_packets"]:
            warnings.append(f"시간값이 있는 빈 Theora 패킷 {len(meta['empty_packets'])}개를 기록했습니다.")
        if timeline.issues:
            warnings.append(f"PTS 이상 {len(timeline.issues)}장에 탐색용 추정 시각을 사용합니다.")
        if timeline.estimated_tail:
            warnings.append("마지막 프레임 길이는 추정값입니다.")
        if stream.duration and abs(timeline.end - stream.duration * base) > base:
            warnings.append("스트림 길이와 표시 시각으로 계산한 길이가 다릅니다.")
        elif not stream.duration and c.duration and len(c.streams) == 1:
            # Some muxers count a positive leading offset in the duration.
            # Only warn if both common interpretations exceed the decoded end.
            declared = Fraction(c.duration + min(0, c.start_time or 0), av.time_base)
            if declared - timeline.origin - timeline.end > max(2 * timeline.step, base):
                warnings.append("컨테이너보다 표시 구간이 짧습니다. 파일 끝의 누락 여부를 확인하세요.")
        elif not stream.duration and "matroska" in c.format.name:
            duration = _track_duration(stream)
            if duration and duration - max(0, timeline.origin) - timeline.end > max(2 * timeline.step, base):
                warnings.append("영상 트랙의 길이 표기보다 표시 구간이 짧습니다. 파일 끝의 누락 여부를 확인하세요.")
        if meta["transfer"] in (16, 18):
            warnings.append("HDR 영상은 RGB8 변환 후 색상과 밝기 검수가 필요합니다.")
        if len(streams) > 1:
            warnings.append(f"여러 영상 스트림 중 #{stream.index}을 사용합니다.")
        if file_identity(path) != original:
            raise ValueError("프레임 색인 중에 영상이 바뀌었습니다. 저장을 마친 뒤 다시 시도하세요.")
        return Index(meta, timeline, signatures, thumbnails, original)


class Reader(AbstractContextManager):
    """One reader per worker. Verify every returned image against the first scan."""

    def __init__(self, path: Path, index: Index, cache_bytes=96 * 2**20, *, interrupted=None):
        self.path, self.index = path, index
        self._identity = file_identity(path)
        self._interrupted = interrupted
        self._container = None
        self._next = 0
        self._frames = iter(())
        self._cache = OrderedDict()
        self._limit = max(1, min(192, cache_bytes // (index.meta["width"] * index.meta["height"] * 3)))
        self._seekable = not index.timeline.issues and index.meta["codec"] != "theora"

    def close(self):
        if self._container is not None:
            self._container.close()
            self._container = None
        self._frames = iter(())
        self._cache.clear()

    def __exit__(self, *args):
        self.close()

    def _open(self):
        if self._container is not None:
            self._container.close()
        self._container = open_local(self.path)
        self._stream = self._container.streams[self.index.meta["stream"]]
        self._frames = _decode(self._container, self._stream)
        self._next = 0

    def _seek(self, target: int) -> bool:
        if not self._seekable:
            return False
        timeline = self.index.timeline
        try:
            if self._container is None:
                self._open()
            self._container.seek(timeline.stamps[target].pts, stream=self._stream,
                                 backward=True, any_frame=False)
            self._frames = _decode(self._container, self._stream)
            first = next(self._frames)
            if first.pts is None:
                return False
            i = bisect_left(timeline.times, first.pts * timeline.base - timeline.origin)
            if i > target or not self._accept(first, i):
                return False
            self._next = i + 1
            return True
        except (av.FFmpegError, StopIteration, OSError, ValueError, OverflowError):
            return False

    def _accept(self, frame, i):
        if frame.pts != self.index.timeline.stamps[i].pts:
            return False
        rgb = _rgb(frame, self.index.meta)
        if crc32(rgb) != self.index.signatures[i]:
            return False
        rgb.flags.writeable = False
        self._cache[i] = rgb
        self._cache.move_to_end(i)
        if len(self._cache) > self._limit:
            self._cache.popitem(last=False)
        return True

    def frame(self, i: int) -> np.ndarray:
        if not 0 <= i < len(self.index.timeline):
            raise IndexError(f"없는 프레임 {i}")
        if file_identity(self.path) != self._identity:
            raise ValueError("읽는 동안 영상 파일이 바뀌었습니다. 파일 무결성을 확인하고 다시 여세요.")
        if i in self._cache:
            self._cache.move_to_end(i)
            return self._cache[i]
        # Seeking within the same GOP would decode the prefix again. Key flags
        # only guide the choice of path. Both paths verify PTS and RGB.
        jump = (self._seekable and i >= self._next + 24 and
                any(self.index.timeline.stamps[n].key for n in range(i, self._next, -1)))
        if self._container is None or i < self._next or jump:
            if i < 8 or not self._seek(i):
                self._open()
        for attempt in range(2):
            try:
                while self._next <= i:
                    if self._interrupted is not None and self._next % 16 == 0 and self._interrupted():
                        raise Cancelled()
                    frame = next(self._frames)
                    n = self._next
                    self._next += 1
                    if n > i - self._limit and not self._accept(frame, n):
                        break
                if i in self._cache:
                    return self._cache[i]
            except (av.FFmpegError, StopIteration):
                pass
            if not attempt:
                self._open()
        raise ValueError(f"{i + 1}번째 프레임의 원본과 색인이 다릅니다. 파일 무결성을 확인하세요.")
