#!/usr/bin/python3
"""Check video frames independently with system GStreamer, without the app.

GStreamer timestamps are in nanoseconds. --png-table checks the native ticks
of a single-track PNG MOV against decoded times and optional fixture data.
"""
import argparse
from fractions import Fraction
import hashlib
import json
from mmap import ACCESS_READ, mmap
from pathlib import Path
import struct

import gi

gi.require_version("Gst", "1.0")
from gi.repository import Gst

Gst.init(None)


def _ns(value):
    return None if value == Gst.CLOCK_TIME_NONE else value


def _decode(path, start_ns=None, metadata=None):
    pipeline = Gst.parse_launch(
        "filesrc name=file ! decodebin force-sw-decoders=true ! video/x-raw ! "
        "videoconvert ! video/x-raw,format=RGB ! videoflip name=flip video-direction=auto ! "
        "appsink name=sink max-buffers=3 sync=false"
    )
    pipeline.get_by_name("file").props.location = str(path)
    sink = pipeline.get_by_name("sink")
    bus = pipeline.get_bus()

    def check_error():
        msg = bus.pop_filtered(Gst.MessageType.ERROR)
        if msg:
            raise RuntimeError(msg.parse_error())

    try:
        pipeline.set_state(Gst.State.PAUSED)
        state, _, _ = pipeline.get_state(10 * Gst.SECOND)
        check_error()
        if state != Gst.StateChangeReturn.SUCCESS:
            raise RuntimeError(f"Video preroll failed or timed out: {path}")
        if metadata is not None:
            pad = pipeline.get_by_name("flip").get_static_pad("sink")
            info = pad.get_current_caps().get_structure(0)
            ok, duration = pipeline.query_duration(Gst.Format.TIME)
            metadata.update(
                decoder=Gst.version_string(), stream=pad.get_stream_id(),
                source_width=info.get_value("width"), source_height=info.get_value("height"),
                duration_ns=duration if ok and duration >= 0 else None,
            )
            index = 0
            while event := pad.get_sticky_event(Gst.EventType.TAG, index):
                tags = event.parse_tag()
                for key in ("container-format", "video-codec", "image-orientation"):
                    present, value = tags.get_string(key)
                    if present:
                        metadata[key] = value
                index += 1
        if start_ns is not None:
            flags = Gst.SeekFlags.FLUSH | Gst.SeekFlags.KEY_UNIT | Gst.SeekFlags.SNAP_BEFORE
            if not pipeline.seek_simple(Gst.Format.TIME, flags, start_ns):
                raise RuntimeError(f"Seek rejected at {start_ns} ns")
        pipeline.set_state(Gst.State.PLAYING)
        while True:
            sample = sink.emit("try-pull-sample", 10 * Gst.SECOND)
            if sample is None:
                check_error()
                if not sink.props.eos:
                    raise TimeoutError(path)
                break
            b = sample.get_buffer()
            if b.has_flags(Gst.BufferFlags.CORRUPTED):
                raise ValueError(f"Corrupt frame at {b.pts} ns")
            info = sample.get_caps().get_structure(0)
            w, h = info.get_value("width"), info.get_value("height")
            raw = b.extract_dup(0, b.get_size())
            pitch, remainder = divmod(len(raw), h)
            if remainder or pitch < w * 3:
                raise ValueError("Unexpected RGB stride")
            if pitch != w * 3:
                raw = b"".join(raw[j:j + w * 3] for j in range(0, len(raw), pitch))
            pts = _ns(b.pts)
            time = None if pts is None else _ns(sample.get_segment().to_stream_time(Gst.Format.TIME, pts))
            yield w, h, time, raw, pts, _ns(b.duration)
    finally:
        pipeline.set_state(Gst.State.NULL)


def read_rgb(path):
    """Yield (display width, height, stream time in ns or None, tightly packed RGB)."""
    for w, h, time, raw, _, _ in _decode(path):
        yield w, h, time, raw


def _rows(path, start_ns=None, metadata=None):
    for i, (w, h, time, raw, pts, duration) in enumerate(_decode(path, start_ns, metadata)):
        row = dict(index=i, width=w, height=h, ns=time, sha256=hashlib.sha256(raw).hexdigest())
        if metadata is not None:
            row.update(buffer_pts_ns=pts, reported_duration_ns=duration)
        yield row


def _check_seek(path, rows):
    # A frame with a repeated time or an identical picture is not a unique anchor.
    # Compare every frame from the returned keyframe through EOS, including count.
    failures = []
    for target in sorted({0, min(1, len(rows) - 1), len(rows) // 2, len(rows) - 1}):
        time = rows[target]["ns"]
        if time is None:
            failures.append(f"frame {target} missing time")
            continue
        decoded = list(_rows(path, time))
        first = len(rows) - len(decoded)
        match = 0 <= first <= target and all(
            all(actual[k] == expected[k] for k in ("width", "height", "ns", "sha256"))
            for actual, expected in zip(decoded, rows[first:], strict=True)
        )
        if not match:
            observed = decoded[0]["ns"] if decoded else None
            failures.append(f"frame {target} ({time} ns) returned {len(decoded)} from {observed} ns")
    if failures:
        raise ValueError(f"{path.name} seek mismatch: {', '.join(failures)}")
    print(path.name, "seek suffixes match sequential decode")


def _child(data, bounds, wanted):
    """Find a direct MOV child atom, skipping compressed media without copying it."""
    pos, end = bounds
    while pos + 8 <= end:
        size, kind = struct.unpack_from(">I4s", data, pos)
        header = 8
        if size == 1:
            size, = struct.unpack_from(">Q", data, pos + 8)
            header = 16
        elif size == 0:
            size = end - pos
        if size < header or pos + size > end:
            raise ValueError(f"Invalid MOV atom {kind!r}")
        if kind == wanted:
            return pos + header, pos + size
        pos += size
    raise ValueError(f"Missing MOV atom {wanted!r}")


def _check_png_table(path, rows, truth):
    # PNG has no reordering. Do not interpret decoding deltas as PTS for H.264.
    with path.open("rb") as file, mmap(file.fileno(), 0, access=ACCESS_READ) as data:
        mdia = (0, len(data))
        for kind in (b"moov", b"trak", b"mdia"):
            mdia = _child(data, mdia, kind)
        mdhd, end = _child(data, mdia, b"mdhd")
        if end < mdhd + 16 or data[mdhd] not in (0, 1):
            raise ValueError("Invalid MOV media header")
        offset = mdhd + (20 if data[mdhd] == 1 else 12)
        if offset + 4 > end:
            raise ValueError("Truncated MOV timescale")
        timescale, = struct.unpack_from(">I", data, offset)
        table = _child(data, _child(data, mdia, b"minf"), b"stbl")
        stsd, end = _child(data, table, b"stsd")
        if not timescale or end < stsd + 16 or data[stsd + 12:stsd + 16] != b"png ":
            raise ValueError("Expected an unfragmented MOV with PNG in its first track")
        stts, end = _child(data, table, b"stts")
        count, = struct.unpack_from(">I", data, stts + 4)
        if end != stts + 8 + count * 8:
            raise ValueError("Incorrect stts entry count")
        base = Fraction(truth.get("time_base", "1/90000")) if truth else None
        index = pts = 0
        for n in range(count):
            repeat, delta = struct.unpack_from(">II", data, stts + 8 + n * 8)
            if not repeat or not delta or index + repeat > len(rows):
                raise ValueError("Invalid MOV sample count or duration")
            for _ in range(repeat):
                row = rows[index]
                for key, ticks in (("ns", pts), ("reported_duration_ns", delta)):
                    if row[key] is None or abs(row[key] * timescale - ticks * Gst.SECOND) > timescale:
                        raise ValueError(f"MOV {key} mismatch at frame {index}")
                if truth:
                    expected = truth["frames"][index]
                    if (Fraction(pts, timescale) != expected["pts"] * base or
                            Fraction(delta, timescale) != expected["duration"] * base):
                        raise ValueError(f"MOV tick mismatch at frame {index}")
                row.update(mov_timescale=timescale, mov_pts=pts, mov_duration=delta)
                pts += delta
                index += 1
        if index != len(rows):
            raise ValueError("Incomplete MOV sample table")
        print(path.name, "PNG MOV exact table", index, "samples", pts, "ticks at", timescale, "Hz")
        return timescale


def verify(path, output=None, *, audit=False, seek=False, png_table=False):
    metadata = {} if audit or png_table else None
    rows = list(_rows(path, metadata=metadata))
    if not rows:
        raise ValueError(f"No frames in {path}")
    print(path.name, len(rows), "frames", rows[0], rows[-1])
    truth = None
    truth_file = path.with_suffix(".json")
    if truth_file.is_file():
        candidate = json.loads(truth_file.read_text(encoding="utf-8"))
        if isinstance(candidate, dict) and {"frames", "codec"} <= candidate.keys():
            truth = candidate
            if len(rows) != len(truth["frames"]):
                raise ValueError("Frame count mismatch")
            base = Fraction(truth.get("time_base", "1/90000"))
            for row, expected in zip(rows, truth["frames"], strict=True):
                if (row["ns"] is None or rows[0]["ns"] is None or
                        abs(row["ns"] - rows[0]["ns"] - expected["pts"] * base * Gst.SECOND) > 1):
                    raise ValueError(f"Timestamp mismatch {row}")
                if truth["codec"] == "png" and row["sha256"] != expected["rgb_sha256"]:
                    raise ValueError(f"RGB mismatch {row}")
    if png_table:
        metadata["mov_timescale"] = _check_png_table(path, rows, truth)
    if metadata is not None:
        times = [row["ns"] for row in rows]
        metadata["missing"] = times.count(None)
        metadata["nonincreasing"] = [i for i, (a, b) in enumerate(zip(times, times[1:]), 1)
                                     if a is not None and b is not None and b <= a]
        print(path.name, json.dumps(metadata, ensure_ascii=False))
    if output:
        output.mkdir(exist_ok=True, parents=True)
        with (output / (path.name + ".json")).open("x", encoding="utf-8") as file:
            json.dump(rows, file)
    if seek:
        _check_seek(path, rows)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("files", type=Path, nargs="+")
    p.add_argument("--output", type=Path)
    p.add_argument("--audit", action="store_true", help="Expose buffer PTS, durations and stream tags")
    p.add_argument("--seek", action="store_true", help="Require keyframe seeks to match sequential RGB and time")
    p.add_argument("--png-table", action="store_true", help="Check the first PNG MOV track including its last duration")
    args = p.parse_args()
    for file in args.files:
        try:
            verify(file, args.output, audit=args.audit, seek=args.seek, png_table=args.png_table)
        except (RuntimeError, OSError, ValueError, struct.error) as exc:
            p.exit(1, f"{file}: {exc}\n")
