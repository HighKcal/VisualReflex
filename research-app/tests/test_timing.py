import unittest
from fractions import Fraction as F

from visualreflex.timing import Stamp, Sync, Timeline, clock


def timeline(pts, duration=20):
    return Timeline((Stamp(p, duration) for p in pts), F(1, 1000))


class TimingTests(unittest.TestCase):
    def test_estimate_note_distinguishes_instants_durations_and_ancestors(self):
        for pts in ([None, 20, 40], [0, None, 40], [0, 20, 20, 15], [0, 20, 40]):
            for length in (None, 10):
                t = timeline(pts, length)
                for i in range(len(t)):
                    self.assertEqual(bool(t.estimate_note(i)), t.estimated(i))
                    self.assertEqual(bool(t.estimate_note(i, interval=False)), i in t.issues or 0 in t.issues)
                    self.assertIn("상위", t.estimate_note(i, inherited=True))

    def test_variable_hold_and_endpoints(self):
        t = timeline([100, 133, 183, 200])
        self.assertTrue(t.variable)
        self.assertEqual(t.origin, F(1, 10))
        self.assertEqual(t.times, tuple(F(x, 1000) for x in [0, 33, 83, 100]))
        self.assertEqual(
            [t.at(F(ms, 1000)) for ms in [-1, 0, 32, 33, 82, 83, 100, 119, 120]],
            [None, 0, 0, 1, 1, 2, 3, 3, None],
        )
        self.assertEqual(clock(t.end), "00:00:00.120")
        self.assertEqual(t.at(t.end), None)

    def test_invalid_stamps_untouched_and_visible(self):
        pts = [None, -1, None, -1, -2, 99, None]
        t = timeline(pts)
        self.assertEqual(list(t.issues), [0, 2, 3, 4, 6])
        self.assertEqual([x.pts for x in t.stamps], pts)
        self.assertEqual(t.times[5] - t.times[1], F(1, 10))
        self.assertEqual([t.at(v) for v in t.times], list(range(len(pts))))
        self.assertEqual(timeline([None] * 4).end, F(8, 100))
        self.assertTrue(timeline([10], None).estimated_tail)

    def test_vfr_resampling_and_drops(self):
        t = timeline([100, 133, 183, 200])
        self.assertEqual([s.source for s in t.plan(0, 4, fps=50)], [0, 0, 1, 1, 1, 3])
        self.assertEqual([s.source for s in t.plan(1, 4, fps=50, stride=2)], [1, 1, 1, 1, 3])
        self.assertEqual([s.source for s in t.plan(0, 4, speed=2, fps=50)], [0, 1, 1])
        retained = list(t.plan(1, 4, speed=F(1, 2), stride=2))
        self.assertEqual([s.source for s in retained], [1, 3])
        self.assertEqual(sum(s.duration for s in retained), F(174, 1000))
        self.assertEqual(list(t.plan(2, 3))[0].duration, F(17, 1000))
        for params in [dict(stride=0), dict(fps=0), dict(speed=-1), dict(stride=1.5)]:
            with self.assertRaises(ValueError):
                list(t.plan(0, 4, **params))
        for lo, hi in [(0, 0), (-1, 2), (2, 6)]:
            with self.assertRaises(ValueError):
                t.check(lo, hi)

    def test_rational_large_offset(self):
        offset = 2**54
        t = Timeline([Stamp(offset + 3003 * i, 3003) for i in range(1001)], F(1, 90000))
        self.assertEqual(t.times[1], F(1001, 30000))
        self.assertEqual([s.source for s in t.plan(0, len(t), fps=F(30000, 1001))],
                         list(range(len(t))))
        self.assertEqual(clock(F(35999999, 10000)), "01:00:00.000")

    def test_sync_offset_drift_and_reject_conflicts(self):
        self.assertEqual(Sync.fit([(1, 2)])(F(1, 2)), F(3, 2))
        drift = Sync.fit([(5, F(101, 20)), (10, F(101, 10)), (0, 0)])
        self.assertEqual(drift(F(100)), 101)
        for pairs in [[(0, 2), (0, 1)], [(0, 1), (1, 0)]]:
            with self.assertRaises(ValueError):
                Sync.fit(pairs)
