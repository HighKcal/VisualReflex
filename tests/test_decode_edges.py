"""Decoder regressions using local fixtures and optional, already-present recordings."""
import tempfile
import unittest
from fractions import Fraction
from itertools import product
from pathlib import Path
from unittest.mock import patch
from zlib import crc32

import av
import numpy as np

from support import movie, sample
from visualreflex import media


RECORDINGS = Path(__file__).resolve().parents[1] / "data" / "real"
SKYBALL = RECORDINGS / "Skyballslowmotion.ogv"
THROWING = RECORDINGS / "Throwing-slowmotion-man2013.ogv"


def transport_segment(path, start, *, sar=Fraction(1), transfer=1):
    """Produce 20 H.264 frames with continuous PTS across successive segments."""
    with av.open(str(path), "w", format="mpegts", options={"mpegts_copyts": "1"}) as out:
        stream = out.add_stream("libx264", rate=25)
        ctx = stream.cctx
        ctx.width, ctx.height, ctx.pix_fmt = 160, 90, "yuv420p"
        ctx.time_base = Fraction(1, 25)
        ctx.sample_aspect_ratio = sar
        ctx.color_trc = transfer
        ctx.options = {"x264-params": "keyint=5:bframes=0:qp=0"}
        for i in range(start, start + 20):
            frame = av.VideoFrame.from_ndarray(sample(i), format="rgb24")
            frame.pts, frame.time_base = i, ctx.time_base
            out.mux(stream.encode(frame))
        out.mux(stream.encode())


def matroska(path, codec, start, *, audio=False):
    with av.open(str(path), "w", format="matroska") as out:
        stream = out.add_stream(codec, rate=24)
        ctx = stream.cctx
        ctx.width, ctx.height, ctx.pix_fmt = 160, 90, "yuv420p"
        ctx.time_base = stream.time_base = Fraction(1, 1000)
        if audio:
            sound = out.add_stream("pcm_s16le", rate=48000)
            sound.cctx.layout = "mono"
        for i in range(48):
            frame = av.VideoFrame.from_ndarray(sample(i), format="rgb24")
            frame.pts = start + round(i * 1000 / 24)
            frame.time_base = ctx.time_base
            out.mux(stream.encode(frame))
            if audio:
                silence = av.AudioFrame.from_ndarray(np.zeros((1, 2000), np.int16), format="s16", layout="mono")
                silence.sample_rate = 48000
                silence.pts, silence.time_base = start * 48 + i * 2000, Fraction(1, 48000)
                out.mux(sound.encode(silence))
        out.mux(stream.encode())
        if audio:
            out.mux(sound.encode())


class DecodeEdgeTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)

    def test_change_in_sar_or_transfer_requires_a_split(self):
        first, second, joined = (self.root / name for name in ("first.ts", "second.ts", "all.ts"))
        transport_segment(first, 0)
        for settings, reason in [({}, None), ({"sar": Fraction(4, 3)}, "종횡비"),
                                 ({"transfer": 16}, "색 정보")]:
            with self.subTest(settings=settings):
                transport_segment(second, 20, **settings)
                joined.write_bytes(first.read_bytes() + second.read_bytes())
                if reason is None:
                    index = media.scan(joined)
                    self.assertEqual(index.timeline.times, tuple(Fraction(i, 25) for i in range(40)))
                else:
                    with self.assertRaisesRegex(ValueError, f"21번째.*{reason}"):
                        media.scan(joined)

    def test_matroska_cut_at_packet_boundary(self):
        path = self.root / "recording.mkv"
        for codec, start, audio in product(("ffv1", "libx264"), (0, 500), (False, True)):
            with self.subTest(codec=codec, start_ms=start, audio=audio):
                matroska(path, codec, start, audio=audio)
                full = media.scan(path)
                self.assertEqual((len(full.timeline), full.timeline.end), (48, 2))
                self.assertEqual(full.timeline.origin, Fraction(start, 1000))
                self.assertFalse(full.meta["warnings"])
                with av.open(str(path)) as src:
                    cut = [packet.pos for packet in src.demux(video=0) if packet.size][12]
                path.write_bytes(path.read_bytes()[:cut])
                short = media.scan(path)
                self.assertEqual((len(short.timeline), short.timeline.end), (12, Fraction(1, 2)))
                self.assertIsNone(short.meta["stream_duration"])
                self.assertEqual(short.timeline.origin, full.timeline.origin)
                self.assertEqual(short.meta["container_duration_us"], (2000 + start) * 1000)
                self.assertTrue(any("누락" in message for message in short.meta["warnings"]))

    def test_rotation_inverts_non_square_pixel_aspect(self):
        path = self.root / "portrait.mov"
        movie(path, count=2, rotate=90, mirror=True, sar=Fraction(4, 3))
        index = media.scan(path)
        self.assertEqual((index.meta["source_sar"], index.meta["sar"]), ("4/3", "3/4"))
        with media.Reader(path, index) as reader:
            np.testing.assert_array_equal(reader.frame(1), np.rot90(sample(1))[:, ::-1])


class TheoraRecordingTests(unittest.TestCase):
    @unittest.skipUnless(SKYBALL.is_file(), "Skyballslowmotion.ogv is not present locally")
    def test_sparse_forward_reads_use_one_pass(self):
        index = media.scan(SKYBALL)
        self.assertEqual([s.pts for s in index.timeline.stamps], list(range(-1, 76)))
        self.assertEqual(index.meta["empty_packets"], [[76, 1]])
        decode = media._decode
        passes = []

        def count_decoded(*args, **kwargs):
            passes.append(0)
            for frame in decode(*args, **kwargs):
                passes[-1] += 1
                yield frame

        with media.Reader(SKYBALL, index, cache_bytes=0) as reader:
            with patch.object(media, "_decode", count_decoded):
                for i in (0, 25, 50, 75):
                    self.assertEqual(crc32(reader.frame(i)), index.signatures[i])
            self.assertEqual(passes, [76])
            self.assertEqual(crc32(reader.frame(2)), index.signatures[2])

    @unittest.skipUnless(THROWING.is_file(), "Throwing-slowmotion-man2013.ogv is not present locally")
    def test_visible_rectangle_includes_unaligned_left_crop(self):
        index = media.scan(THROWING)
        self.assertEqual((index.meta["width"], index.meta["height"]), (420, 340))
        self.assertEqual(len(index.timeline), 418)
        with av.open(str(THROWING)) as src, media.Reader(THROWING, index, cache_bytes=0) as reader:
            stream = src.streams.video[0]
            # Decode the complete coded rectangle and crop it explicitly as a reference.
            stream.cctx.options = {"apply_cropping": "0"}
            checked = []
            for i, frame in enumerate(src.decode(stream)):
                if i in (0, 209, 417):
                    self.assertEqual((frame.width, frame.height), (432, 352))
                    self.assertEqual((frame.crop_left, frame.crop_top, frame.crop_right,
                                      frame.crop_bottom), (6, 6, 6, 6))
                    expected = frame.to_ndarray(format="rgb24")[6:-6, 6:-6]
                    np.testing.assert_array_equal(reader.frame(i), expected)
                    checked.append(i)
            self.assertEqual(checked, [0, 209, 417])
