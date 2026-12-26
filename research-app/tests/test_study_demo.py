"""Check the toy geometry, uncut sources and evidence without submitting human votes."""
from collections import Counter, defaultdict
from fractions import Fraction
from math import hypot
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from visualreflex import study
from visualreflex.dataset import Policy, plan
from visualreflex.labels import LabelBook
from visualreflex.media import Cancelled, DEMO_TAG
from visualreflex.project import Project
from visualreflex.releases import snapshot, versions
from visualreflex.study_demo import _FLIGHTS, create_study_demo


class StudyDemoTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        root = Path(cls.enterClassContext(TemporaryDirectory()))
        cls.project = Project(create_study_demo(root / "모의.vrstudio").root)
        version, = versions(cls.project)
        cls.frozen = snapshot(cls.project, version["id"])
        cls.view = study.View(snapshot=cls.frozen)
        cls.proposals = {r["asset"]: r["data"]["answer"]
                         for r in cls.frozen["study"] if r["kind"] == "suggestion"}

    def test_fixed_split_mix_and_no_shared_inputs(self):
        p = self.frozen
        self.assertEqual((p["name"], p["policy"]["task"]), ("모의 연속 01", "stream"))
        self.assertFalse(p["capture"] or p["tables"]["parents"])
        self.assertEqual(len(set(p["groups"].values())), 15)
        self.assertEqual(len(p["stream_inputs"]), 15)
        self.assertEqual(len(p["included"]), 12)
        self.assertEqual(plan(self.project, Policy(task="stream")).assignment, p["assignment"])
        self.assertFalse(plan(self.project, Policy(task="stream", simulations=False)).inputs)
        sources = [r["data"]["source"] for r in self.view.log.sources.values()]
        for key in ("recording", "background"):
            self.assertEqual(len({s[key] for s in sources}), 15)
        seen = set()
        buckets = defaultdict(set)
        frames = Counter()
        for asset, a in self.view.assets.items():
            self.assertEqual((a["kind"], a["origin"], a["meta"]["studio_tag"]), ("original", "simulation", DEMO_TAG))
            index = self.project.index(asset)
            self.assertTrue(seen.isdisjoint(index.signatures))
            seen.update(index.signatures)
            self.assertEqual(list(index.timeline.times), [Fraction(i, 60) for i in range(a["frames"])])
            r = self.proposals[asset]
            split = p["assignment"][asset]
            frames[split] += a["frames"]
            buckets[split].add((r["outcome"], r["risk"], r["passage"], r["anchor_kind"]))
        self.assertEqual(frames, {"train": 171, "val": 172, "test": 181})
        for mix in buckets.values():
            self.assertEqual(mix, {("hit", "danger", "unknown", "contact"),
                                   ("clear", "danger", "near", "closest"),
                                   ("clear", "safe", "far", "unknown"),
                                   ("unknown", "unknown", "unknown", "unknown"),
                                   ("clear", "safe", "unknown", "unknown")})

    def test_pending_cases_have_only_private_proposals(self):
        book = LabelBook(self.project)
        self.assertEqual(Counter(r["kind"] for r in self.frozen["study"]),
                         {"source": 15, "case": 15, "suggestion": 15})
        cases = study.cases(self.project, blind=True)
        self.assertEqual(Counter(c["kind"] for c in cases), {"event": 12, "ordinary": 3})
        self.assertEqual(len({c["protocol_sha256"] for c in cases}), 1)
        for c in cases:
            a = c["asset"]
            self.assertEqual((c["status"], c["label"], c["decision"], c["readings"]), ("pending", None, None, []))
            self.assertEqual(c["evidence"]["kind"], "simulation")
            truth = self.view.truth(a, self.frozen["included"])
            self.assertEqual(truth["unmarked"], "unknown")
            r = self.proposals[a]
            self.assertNotIn(r["reason"], str(truth))
            self.assertIsNone(r["anchor_ns"])
            if c["kind"] == "ordinary":
                self.assertFalse(truth["events"] or book.latest(a))
                review, = truth["windows"]
                self.assertEqual((c["start"], c["stop"]), (0, self.project.asset(a)["frames"]))
            else:
                event, = truth["events"]
                review = event["review"]
                obs, = book.latest(a)
                self.assertTrue(all("자동" in entry.actor for entry in book.history(obs.id)))
                self.assertEqual(obs.state, "approved")
                for key in ("outcome", "risk", "first_seen", "contact"):
                    self.assertEqual(event[key], r[key])
                first = r["first_seen"]
                self.assertTrue(0 < c["start"] < first)
                self.assertEqual(set(obs.label.track), set(range(first, c["stop"])))
                pixels = self.project.index(a).signatures
                self.assertEqual(set(pixels[:first]), {pixels[0]})
                self.assertNotIn(pixels[0], pixels[first:c["stop"]])
                if r["risk"] != "unknown":
                    self.assertEqual(set(pixels[c["stop"]:]), {pixels[0]})
            self.assertEqual((review["status"], review["decision"]), ("pending", None))

    def test_continuous_geometry_supports_proposals(self):
        for flights in _FLIGHTS.values():
            for f in flights:
                r = f.proposal()
                xyz = [f.centre(n / 60) for n in range(f.first, f.stop)]
                self.assertTrue(all(.30 < y and 3.3 < z < 5.6 for _, y, z in xyz))
                if r["risk"] == "unknown":
                    self.assertEqual(f.stop, f.frames)
                    self.assertLess(f.frames, f.apex)
                    self.assertIsNone(r["anchor"])
                    continue
                gaps = [hypot(x - f.gate, max(y - 1.67, 0)) - .15 for x, y, _ in xyz]
                if not f.vx:
                    self.assertGreater(min(gaps), .10)
                    continue
                n = f.apex
                self.assertEqual(f.first + gaps.index(min(gaps)), n)
                if r["outcome"] == "hit":
                    self.assertAlmostEqual(min(gaps), 0)
                    self.assertEqual(r["contact"], [n, n + 1])
                    self.assertEqual(r["anchor"], r["contact"])
                else:
                    # The derivative of squared distance has the sign of t - t_apex.
                    self.assertGreater(f.vx**2, 9.81 * (f.height - 1.67))
                    self.assertGreater(min(gaps), 0)
                    self.assertIsNone(r["contact"])
                    self.assertEqual(r["anchor"], [n, n + 1] if min(gaps) <= .10 else None)

    def test_cancel_and_preserve_existing_folder(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        target = root / "중단"

        def cancel(name, at, total):
            if at == 4:
                raise Cancelled()

        with self.assertRaises(Cancelled):
            create_study_demo(target, cancel)
        self.assertFalse(list(root.iterdir()))
        target.mkdir()
        with self.assertRaises(FileExistsError):
            create_study_demo(target)
        self.assertFalse(list(target.iterdir()))
