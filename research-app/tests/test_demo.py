"""Exercise a real generated project, its proof data and its two export formats."""
from fractions import Fraction
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from visualreflex.audit import verify_project
from visualreflex.dataset import Policy, plan
from visualreflex.demo import create_demo
from visualreflex.exchange import export_research, read_events, verify_research
from visualreflex.labels import LabelBook
from visualreflex.media import Cancelled
from visualreflex.project import Project
from visualreflex.releases import export_bundle, restore_bundle, snapshot, versions


class DemoTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        directory = TemporaryDirectory()
        cls.addClassCleanup(directory.cleanup)
        cls.folder = Path(directory.name)
        made = create_demo(cls.folder / "연습 프로젝트")
        cls.project = Project(made.root)
        cls.book = LabelBook(cls.project)
        cls.assets = cls.project.assets()

    def test_sources_and_continuous_clearance(self):
        self.assertEqual(len(self.assets), 7)
        hit, clear, unknown, unworked, plate, _, _ = self.assets
        self.assertTrue(all(a["rights"] == "allowed" and "모의" in a["name"] for a in self.assets))
        self.assertEqual([a["frames"] for a in self.assets[:5]], [48, 36, 27, 42, 1])
        for a in self.assets[:5]:
            self.assertEqual((a["kind"], a["origin"]), ("original", "simulation"))
            timeline = self.project.index(a["id"]).timeline
            self.assertEqual(timeline.end, Fraction(a["frames"], 60))
            self.assertEqual(list(timeline.times), [Fraction(n, 60) for n in range(a["frames"])])
        self.assertEqual(plate["role"], "reference")
        self.assertFalse(self.book.latest(unworked["id"]))
        for asset, outcome, risk in ((hit, "hit", "danger"), (clear, "clear", "safe"),
                                     (unknown, "unknown", "unknown")):
            revision, = self.book.latest(asset["id"])
            label = revision.label
            self.assertEqual((label.evidence, label.outcome, label.risk), ("simulation", outcome, risk))
            self.assertEqual(set(label.track), set(range(asset["frames"])))
            self.assertEqual(label.first_seen, 0)
            self.assertTrue(label.basis and label.criterion and "v1" in label.target)
            history = sorted(self.book.history(revision.id), key=lambda r: r.rev)
            self.assertEqual([r.state for r in history], ["draft", "submitted", "approved"])
            self.assertTrue(all("자동" in r.actor and "자동" in r.reason for r in history))
        first = self.book.latest(hit["id"])[0].label
        self.assertEqual(first.contact, (30, 31))
        # Exact gate contact and a projected centre distinct from the box midpoint.
        t = Fraction(30, 60)
        x = Fraction("-1.65") + Fraction("5.70") * t
        y = Fraction("1.22") + Fraction("2.64") * t - Fraction("4.905") * t ** 2
        z = Fraction("5.10") - Fraction("1.60") * t
        self.assertEqual(x + Fraction(".15"), Fraction("1.35"))
        self.assertTrue(.30 < y < 1.67 and 3.3 < z < 5.6)
        u, v = first.track[30].point
        self.assertAlmostEqual(u, 383.5 + 675 * float(x / z))
        self.assertAlmostEqual(v, 77.5 + 675 * (1.90 - float(y)) / float(z))
        self.assertLess(first.track[29].point[0], u)
        self.assertLess(first.track[31].point[0], u)
        # A concave parabola reaches the minimum on this window at one of
        # its ends. Outside the window the linear X gap only gets larger.
        for t in (.4, .5):
            x, y = 1.125 - 5.5 * t, 1.47 + 3.4 * t - 4.905 * t ** 2
            self.assertGreater(y - .15 - 1.67, .10)
            self.assertGreater(abs(x + 1.35) - .15, .10)
            point = self.book.latest(clear["id"])[0].label.track[round(60 * t)].point
            self.assertAlmostEqual(point[0], 383.5 + 675 * x / (4.6 + .6 * t))
            self.assertAlmostEqual(point[1], 77.5 + 675 * (1.90 - y) / (4.6 + .6 * t))

    def test_demo_copy_cannot_be_reassigned_to_a_real_recording(self):
        from visualreflex.capture import capture_source, write_capture
        p = Project.create(self.folder / "예제 사본")
        key = p.import_video(self.project.path(self.assets[0]["id"]))
        self.assertEqual(p.asset(key)["origin"], "simulation")
        with self.assertRaisesRegex(ValueError, "모의 예제"):
            p.update(key, origin="recording")
        with self.assertRaisesRegex(ValueError, "모의 예제"):
            write_capture(self.folder / "노출표.csv", p.asset(key), p.index(key))
        for source in (self.assets[0], self.assets[-2]):
            with self.assertRaisesRegex(ValueError, "모의 예제"):
                capture_source(self.project, source["id"])
        self.assertEqual(verify_project(p)["assets"], 1)

    def test_edit_selection_lineage_and_splits(self):
        source, _, unknown, untouched, plate, mirror, composite = [a["id"] for a in self.assets]
        mark, = self.project.marks(source)
        self.assertEqual(self.project.work(source, "view"), [26, 16, 40, mark["id"]])
        self.assertEqual((mark["start"], mark["stop"]), (16, 40))
        parent, = self.book.latest(source)
        reflected, = self.book.latest(mirror)
        self.assertEqual((reflected.parent, reflected.state, reflected.label.movement),
                         (parent.id, "approved", "left"))
        for n, obs in parent.label.track.items():
            self.assertAlmostEqual(obs.point[0] + reflected.label.track[n].point[0], 767)
        proposal, = self.book.latest(composite)
        self.assertEqual((proposal.parent, proposal.state, proposal.label.outcome, proposal.label.risk),
                         (parent.id, "proposed", "unknown", "unknown"))
        self.assertFalse(proposal.label.track)
        self.assertIsNone(proposal.label.contact)
        self.assertEqual(json.loads(self.project.asset(composite)["recipe"])["physical_truth"], "invalid")
        self.assertEqual(self.project.mapping(composite), [[i, i] for i in range(16, 40)])
        preview = plan(self.project)
        self.assertFalse(preview.issues)
        self.assertEqual({preview.assignment[a] for a in preview.inputs}, {"train", "val", "test"})
        self.assertEqual(len(preview.events), 3)
        self.assertEqual(len({preview.graph.groups[a] for a in (source, plate, mirror, composite)}), 1)
        self.assertIn(unknown, preview.inputs)
        self.assertNotIn(unknown, plan(self.project, Policy(task="contact")).inputs)
        self.assertNotIn(untouched, preview.inputs)
        self.assertNotIn(composite, preview.inputs)

    def test_pinned_version_exports_and_restores(self):
        report = verify_project(self.project)
        self.assertEqual((report["assets"], report["frames"], report["stale"]), (7, 226, 0))
        self.assertTrue(report["replayed"])
        version, = versions(self.project)
        key = version["id"]
        data = snapshot(self.project, key)
        self.assertTrue(all(row["groups"] == 1 for row in data["counts"].values()))
        research = self.folder / "연구용"
        self.assertEqual(export_research(self.project, key, research), {"labels": 4, "frames": 159, "boxes": 159})
        self.assertEqual(read_events(research / "events.csv"), read_events(research / "events.jsonl"))
        self.assertEqual({row["origin"] for row in read_events(research / "events.csv")}, {"simulation"})
        bundle = self.folder / "보관본"
        export_bundle(self.project, key, bundle)
        restored = restore_bundle(bundle, self.folder / "복원")
        self.assertEqual(verify_project(restored), report)
        self.assertEqual(snapshot(restored, key), data)
        self.assertEqual(verify_research(restored, key, research), {"labels": 4, "frames": 159, "boxes": 159})


class DemoFailureTest(unittest.TestCase):
    def test_cancel_mid_encode_and_preserve_existing_folder(self):
        with TemporaryDirectory() as tmp:
            target = Path(tmp) / "연습"

            def interrupt(phase, current, total):
                if total == 48 and current == 3:
                    raise Cancelled()

            with self.assertRaises(Cancelled):
                create_demo(target, interrupt)
            self.assertFalse(list(Path(tmp).iterdir()))
            target.mkdir()
            with self.assertRaises(FileExistsError):
                create_demo(target)
            self.assertFalse(list(target.iterdir()))


if __name__ == "__main__":
    unittest.main()
