import csv
from fractions import Fraction
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from visualreflex.labels import Observation
from visualreflex.media import Cancelled, Index
from visualreflex.timing import Stamp, Timeline
from visualreflex.trace import Trace


class TraceTests(unittest.TestCase):
    def trace(self, track, *, stamps=(100, 110, 150, 175, 220, 230), start=0, estimated=False):
        t = Timeline(map(Stamp, stamps), Fraction(1, 1000))
        index = Index({"stream": 2, "sar": "2"}, t, [], {})
        info = dict(id="1" * 32, sha256="1" * 64, recipe='{"estimated_time":true}' if estimated else None,
                    kind="retimed" if estimated else "original")
        return Trace(index, info, track, start, len(t))

    def test_centres_and_display_rates_on_irregular_ticks(self):
        d = self.trace({1: Observation(box=(4, 8, 4, 2), point=(4, 9)),
                        0: Observation(box=(0, 0, 1, 1), point=(0, 0)),
                        2: Observation(box=(6, 8, 8, 2))})
        self.assertEqual(d.kinds, ("box", "point"))
        self.assertEqual(d.sample(0, "box").values, (0, 0, 1, 1))
        self.assertFalse(d.sample(0, "box").rates)
        self.assertEqual(d.sample(1, "box").values, (5.5, 8.5, 4, 2))
        self.assertEqual(d.sample(1, "box").rates, (550, 850, 300, 100))
        self.assertEqual(d.sample(1, "point").rates, (400, 900))
        self.assertEqual(d.sample(2, "box").rates, (100, 0, 100, 0))
        self.assertEqual(d.sample(2, "box").interval, Fraction(1, 25))
        self.assertFalse(d.sample(2, "point").values)
        self.assertEqual(list(d.track), [0, 1, 2])

    def test_none_missing_occluded_and_partial_never_imply_zero_velocity(self):
        o = Observation(box=(0, 0, 1, 1))
        d = self.trace({0: o, 1: Observation("occluded"), 2: o, 4: Observation("partial", box=o.box), 5: o})
        for i in range(6):
            self.assertFalse(d.sample(i, "box").rates)
        self.assertEqual(d.record(1, "box")["visibility"], "occluded")
        self.assertEqual(d.record(3, "box")["visibility"], "")
        self.assertTrue(d.sample(4, "box").values)
        self.assertEqual(self.trace({}).kinds, ())
        cropped = self.trace({0: o, 1: o, 2: o}, start=1)
        self.assertFalse(cropped.sample(1, "box").rates)
        self.assertEqual(cropped.sample(2, "box").rates, (0, 0, 0, 0))
        with self.assertRaises(ValueError):
            cropped.sample(0, "box")

    def test_repaired_clock_and_derived_uncertainty_suppress_rates(self):
        track = {i: Observation(point=(i, 0), method="linear") for i in range(5)}
        for pts in ((10, 10, 50, 60), (10, None, 50, 60), (10, 3, 50, 60)):
            d = self.trace(track, stamps=pts)
            self.assertTrue(d.record(1, "point")["estimated_time"])
            self.assertFalse(d.sample(1, "point").rates)
            self.assertFalse(d.sample(2, "point").rates)
            self.assertEqual(d.sample(3, "point").rates, (100, 0))
        for d in (self.trace(track, estimated=True), self.trace(track, stamps=(None, 40, 50))):
            self.assertFalse(d.sample(2, "point").rates)

    def test_single_frame_cannot_provide_a_rate(self):
        d = self.trace({0: Observation(point=(1, 2))}, stamps=(-5,))
        self.assertEqual(d.sample(0, "point").values, (1, 2))
        self.assertFalse(d.sample(0, "point").rates)
        self.assertEqual(d.record(0, "point")["pts"], -5)

    def test_csv_provenance_no_overwrite_or_partial_files(self):
        folder = Path(self.enterContext(TemporaryDirectory()))
        d = self.trace({0: Observation(point=(1, 0)), 1: Observation(point=(2, 0), method="template")})
        path = d.save(folder / "새 자료.csv", "point")
        with path.open(encoding="utf-8-sig", newline="") as f:
            rows = list(csv.DictReader(f))
        self.assertEqual(len(rows), 6)
        self.assertEqual(rows[1]["display_interval_s"], "1/100")
        self.assertEqual(rows[1]["method"], "template")
        self.assertEqual(rows[1]["sar"], "2")
        self.assertEqual(rows[2]["dx_px_per_display_s"], "")
        self.assertEqual(rows[5]["display_time_s"], "13/100")
        self.assertEqual(rows[5]["usage"], "observation_only")
        before = path.read_bytes()
        with self.assertRaises(FileExistsError):
            d.save(path, "point")
        self.assertEqual(path.read_bytes(), before)

        def cancel(_, i, total):
            if i == total:
                raise Cancelled

        with self.assertRaises(Cancelled):
            d.save(folder / "중단.csv", "point", cancel)
        self.assertEqual(list(folder.iterdir()), [path])
