#!/usr/bin/python3
"""Independent Ubuntu GStreamer reference for VFR, B frames and 2-D edits.

A drawing on a fixed grid with exact known pixel bounds and time ticks. It
carries no physical collision label. Run with the system Python, not the app.
"""
import argparse
import hashlib
import json
import math
from pathlib import Path

import gi
from PIL import Image, ImageDraw

gi.require_version("Gst", "1.0")
from gi.repository import Gst

Gst.init(None)
TICKS = 90000


def make_frame(i, count, width, height, direction, blank=False):
    image = Image.new("RGB", (width, height), "#183b45")
    d = ImageDraw.Draw(image)
    unit = max(8, width // 18)
    for x in range(0, width, unit):
        d.line((x, 0, x, height), "#214650")
    for y in range(0, height, unit):
        d.line((0, y, width, y), "#214650")
    d.line((0, height * .8, width, height * .8), "#708b94", 2)
    d.text((6, 6), f"SIM   {i:05d}", fill="white")
    u = i / max(1, count - 1)
    x = round(width * (.5 + direction * (.32 - .5 * u)))
    y = round(height * (.55 - .23 * math.sin(math.pi * u)))
    radius = max(4, round(height * (.028 + .08 * u ** 2)))
    box = (x - radius, y - radius, x + radius + 1, y + radius + 1)
    if not blank:
        d.ellipse((box[0], box[1], box[2] - 1, box[3] - 1), fill="#f9ce39")
        d.ellipse((x - radius // 2, y - radius // 2, x, y), fill="#fff2b7")
    return image, box


def make(path, *, count=48, width=384, height=216, h264=False, direction=-1, blank=False):
    if width % 4 or height % 2 or count < 1:
        raise ValueError("Width must be divisible by 4, height even, count positive")
    encoder = ("videoconvert ! video/x-raw,format=I420 ! x264enc speed-preset=veryfast "
               "bframes=2 b-adapt=false key-int-max=12 bitrate=4000" if h264 else "pngenc")
    pipeline = Gst.parse_launch(
        f"appsrc name=src format=time block=true ! {encoder} ! "
        f"qtmux movie-timescale={TICKS} trak-timescale={TICKS} ! filesink name=out"
    )
    source = pipeline.get_by_name("src")
    source.props.caps = Gst.Caps.from_string(
        f"video/x-raw,format=RGB,width={width},height={height},framerate=0/1"
    )
    pipeline.get_by_name("out").props.location = str(path)
    pts = 0
    records = []
    bus = pipeline.get_bus()
    pipeline.set_state(Gst.State.PLAYING)
    try:
        for i in range(count):
            im, box = make_frame(i, count, width, height, direction, blank)
            raw = im.tobytes()
            delta = [3003, 4500, 1500, 3000, 3003, 3003][i % 6]
            records.append(dict(n=i, pts=pts, duration=delta, bbox=None if blank else box,
                                rgb_sha256=hashlib.sha256(raw).hexdigest()))
            buf = Gst.Buffer.new_wrapped(raw)
            buf.pts = buf.dts = round(pts * Gst.SECOND / TICKS)
            pts += delta
            buf.duration = round(pts * Gst.SECOND / TICKS) - buf.pts
            if source.emit("push-buffer", buf) != Gst.FlowReturn.OK:
                raise RuntimeError("GStreamer refused test input")
        source.emit("end-of-stream")
        msg = bus.timed_pop_filtered(30 * Gst.SECOND, Gst.MessageType.ERROR | Gst.MessageType.EOS)
        if msg is None:
            raise TimeoutError("GStreamer fixture timeout")
        if msg.type == Gst.MessageType.ERROR:
            raise RuntimeError(msg.parse_error())
    finally:
        pipeline.set_state(Gst.State.NULL)
    manifest = dict(synthetic=True, time_base=f"1/{TICKS}", codec="h264" if h264 else "png",
                    width=width, height=height, frames=records)
    path.with_suffix(".json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    parser.add_argument("--frames", type=int, default=48)
    parser.add_argument("--width", type=int, default=384)
    parser.add_argument("--height", type=int, default=216)
    args = parser.parse_args()
    args.folder.mkdir(parents=True, exist_ok=False)
    for name, options in [("vfr", {}), ("bframes", dict(h264=True)), ("plate", dict(blank=True)),
                          ("opposite", dict(direction=1))]:
        make(args.folder / f"{name}.mov", count=args.frames, width=args.width, height=args.height,
             **options)
