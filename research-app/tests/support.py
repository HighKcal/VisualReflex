"""Small synthetic test assets with known display timestamps."""
from fractions import Fraction
from pathlib import Path

import av
import cv2
import numpy as np


def sample(i, width=160, height=90, variant=0, blank=False):
    rgb = np.empty((height, width, 3), np.uint8)
    rgb[:] = (24, 40 + variant * 5, 56)
    rgb[::9, :, 1] = 54
    rgb[:, ::11, 2] = 68
    if not blank:
        cv2.circle(rgb, (20 + i, 43), 8, (255, 210, 24), -1)
    rgb[2:6, 2:7, :] = (i % 255, variant, 255)
    rgb[2:6, width-7:width-2, :] = (255, variant, 0)
    return rgb


def without_pts(path):
    """A raw elementary stream has no container presentation timestamps."""
    with av.open(str(path), "w", format="h264") as out:
        stream = out.add_stream("libx264", rate=30)
        stream.cctx.width, stream.cctx.height, stream.cctx.pix_fmt = 160, 90, "yuv420p"
        for i in range(6):
            frame = av.VideoFrame.from_ndarray(sample(i, blank=True), format="rgb24")
            frame.pts, frame.time_base = i, Fraction(1, 30)
            out.mux(stream.encode(frame))
        out.mux(stream.encode())
    return path


def movie(path: Path, count=24, *, variant=0, blank=False, h264=False, keyint=12, rotate=0,
          mirror=False, size=(160, 90), sar=Fraction(1), start=0):
    base = Fraction(1, 90000)
    with av.open(str(path), "w", format="mov", options={
        "video_track_timescale": "90000", "movie_timescale": "90000",
    }) as c:
        s = c.add_stream("libx264" if h264 else "png", rate=30)
        ctx = s.cctx
        ctx.width, ctx.height = size
        ctx.pix_fmt = "yuv420p" if h264 else "rgb24"
        ctx.time_base = s.time_base = base
        ctx.sample_aspect_ratio = sar
        s.set_display_rotation(rotate, hflip=mirror)
        if h264:
            ctx.options = {"x264-params": f"keyint={keyint}:bframes=2:b-adapt=0"}
        c.start_encoding()
        ticks = {}
        t = start

        def write(packets):
            for p in packets:
                p.duration = ticks[p.pts]
                c.mux(p)

        for i in range(count):
            ticks[t] = [3003, 4500, 1500, 3000][i % 4]
            f = av.VideoFrame.from_ndarray(sample(i, *size, variant, blank), format="rgb24")
            f.time_base, f.pts, f.duration = base, t, ticks[t]
            write(s.encode(f))
            t += ticks[t]
        write(s.encode())
    return ticks


def two_streams(path):
    with av.open(str(path), "w", format="mov") as container:
        streams = [container.add_stream("png", rate=30) for _ in range(2)]
        for stream in streams:
            stream.cctx.width, stream.cctx.height, stream.cctx.pix_fmt = 160, 90, "rgb24"
            stream.cctx.time_base = stream.time_base = Fraction(1, 90000)
        container.start_encoding()
        for i in range(10):
            for k, stream in enumerate(streams):
                f = av.VideoFrame.from_ndarray(sample(i, variant=8*k), format="rgb24")
                f.time_base, f.pts, f.duration = Fraction(1, 90000), i*3000, 3000
                container.mux(stream.encode(f))
        for stream in streams:
            container.mux(stream.encode())
