import tempfile
import unittest
from fractions import Fraction
from pathlib import Path
from random import Random
from unittest.mock import patch

import av
import numpy as np

from support import movie, sample
from visualreflex.media import Cancelled, Index, Reader, scan


class MediaTests(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.path = Path(d.name) / "시험 파일.mov"

    def test_png_vfr_and_restore(self):
        original = movie(self.path, 37, start=1500)
        index = scan(self.path)
        self.assertEqual(original, {s.pts: s.duration for s in index.timeline.stamps})
        self.assertEqual(index.timeline.base, Fraction(1, 90000))
        self.assertIn(36, index.thumbnails)
        restored = Index.restore(index.meta, index.records(), index.thumbnails)
        with Reader(self.path, restored, cache_bytes=0) as r:
            for i in (0, 36, 11, 22, 11, 1):
                np.testing.assert_array_equal(r.frame(i), sample(i))
                self.assertFalse(r.frame(i).flags.writeable)
            with self.assertRaises(IndexError):
                r.frame(37)

    def test_b_frames_random_matches_full_sequential(self):
        ticks = movie(self.path, 73, h264=True)
        index = scan(self.path)
        with av.open(str(self.path)) as src:
            decoded = [f.to_ndarray(format="rgb24") for f in src.decode(video=0)]
        self.assertTrue(index.meta["b_frames"])
        self.assertEqual([s.pts for s in index.timeline.stamps], list(ticks))
        order = list(range(len(ticks)))
        Random(773).shuffle(order)
        with Reader(self.path, index, cache_bytes=0) as r:
            for i in order:
                np.testing.assert_array_equal(r.frame(i), decoded[i])

    def test_sparse_forward_reads_only_seek_past_another_keyframe(self):
        movie(self.path, count=112, h264=True, keyint=72)
        index = scan(self.path)
        self.assertEqual([i for i, s in enumerate(index.timeline.stamps) if s.key], [0, 72])
        with av.open(str(self.path)) as src:
            expected = [f.to_ndarray(format="rgb24") for f in src.decode(video=0)]
        with Reader(self.path, index, cache_bytes=0) as r, patch.object(r, "_seek", wraps=r._seek) as seek:
            for i in (0, 30, 60, 90, 91, 18, 55, 108):
                np.testing.assert_array_equal(r.frame(i), expected[i])
            self.assertEqual([call.args[0] for call in seek.call_args_list], [90, 18, 108])

    def test_display_matrix(self):
        for k in range(4):
            for flip in [False, True]:
                with self.subTest(k=k, flip=flip):
                    movie(self.path, 2, rotate=90*k, mirror=flip)
                    a = scan(self.path)
                    expected = np.rot90(sample(0), k)
                    if flip:
                        expected = expected[:, ::-1]
                    with Reader(self.path, a) as r:
                        np.testing.assert_array_equal(r.frame(0), expected)

    def test_wrong_media_never_returned(self):
        movie(self.path)
        original = scan(self.path)
        movie(self.path, variant=2)
        with Reader(self.path, original, cache_bytes=0) as r:
            with self.assertRaisesRegex(ValueError, "색인"):
                r.frame(14)

    def test_sequential_seek_can_be_interrupted_and_resumed(self):
        movie(self.path, count=100)
        index = scan(self.path)
        checks = iter([False, False, True])
        with Reader(self.path, index, cache_bytes=0, interrupted=lambda: next(checks, False)) as reader:
            reader._seekable = False
            with self.assertRaises(Cancelled):
                reader.frame(99)
            self.assertEqual(reader._next, 32)
            np.testing.assert_array_equal(reader.frame(40), sample(40))
            np.testing.assert_array_equal(reader.frame(2), sample(2))

    def test_bad_file(self):
        self.path.write_bytes(b"not a movie")
        with self.assertRaises((av.FFmpegError, ValueError)):
            scan(self.path)
        with self.assertRaises(FileNotFoundError):
            scan(self.path.with_suffix(".missing"))
