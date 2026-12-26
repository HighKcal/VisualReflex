import csv
import json

from test_releases import Workspace
from visualreflex.dataset import Policy, digest, plan
from visualreflex.distribution import METRICS, distribution
from visualreflex.edit import Motion, Recipe
from visualreflex.exchange import export_research
from visualreflex.labels import Label, Observation
from visualreflex.media import Cancelled
from visualreflex.motion import Box
from visualreflex.releases import freeze, snapshot
from visualreflex.render import render
from visualreflex.split import SPLITS


class DistributionTests(Workspace):
    def test_preview_and_frozen_figures_match_png_and_coco_without_double_counting(self):
        a, b, c, d, m, original = self.scenario()
        # One object against two targets, two views of the same incident.
        # One view is excluded because it is a reference recording.
        self.approved(a, "e17", safe=True, target="다른 표적")
        self.approved(a, "E17", subject="공 2", start=5, stop=12,
                      first_seen=5, track={5: Observation(box=(32, 31, 14, 12))})
        current = plan(self.p)
        self.assertEqual(current.issues, [])
        preview = distribution(current)
        self.assertFalse(preview.blocked)
        self.assertIsNone(preview.version)
        self.assertEqual(preview.stamp, current.stamp)
        stats = preview.counts[current.assignment[a]]
        self.assertEqual(stats["events"], 1)
        self.assertEqual(stats["assets"], 2)
        self.assertEqual(stats["simulations"], 1)
        self.assertEqual(stats["labels"], 4)
        self.assertEqual(stats["frames"], 22)
        self.assertEqual(stats["box_frames"], 5)
        self.assertEqual(stats["boxes"], 5)
        self.assertEqual((stats["danger"], stats["safe"]), (3, 1))
        self.assertEqual((stats["danger_events"], stats["safe_events"]), (1, 1))
        self.assertEqual(preview.values("events")[-1], 3)
        self.assertEqual(preview.values("risk_unknown")[-1], 1)
        self.assertEqual(preview.values("outcome_unknown")[-1], 1)
        version = freeze(self.p, "표본 집계", current)
        value = snapshot(self.p, version)
        report = distribution(value)
        self.assertEqual(report.stamp, digest(value))
        self.assertEqual(report.counts, preview.counts)
        folder = self.root / "연구"
        counts = export_research(self.p, version, folder)
        for key, n in counts.items():
            self.assertEqual(report.values(key)[-1], n)
        for s in SPLITS:
            row = report.counts[s]
            self.assertEqual(len(list((folder / "images" / s).glob("*.png"))), row["frames"])
            doc = json.loads((folder / "annotations" / f"instances_{s}.json").read_text())
            self.assertEqual(len(doc["annotations"]), row["boxes"])
            self.assertEqual(len(doc["images"]), row["box_frames"])
        self.book.transition(original.id, original.rev, "withdrawn", "검수", "근거 철회")
        self.assertEqual(distribution(snapshot(self.p, version)), report)
        self.assertNotEqual(distribution(plan(self.p)).counts, report.counts)

    def test_distinguishes_synthetic_movement_future_and_missing_observations(self):
        a, b = self.original(0), self.original(1)
        self.p.update(a, origin="recording")
        self.accept(self.book.save(a, Label("원본", "공", "사람", 0, 12, basis="미상"), "작성"))
        m = Motion("remove", {0: Box(11, 34, 18, 18), 11: Box(22, 34, 18, 18)}, {}, (b, 0))
        child = render(self.p, a, "복원", Recipe(0, 12, motion=m))
        self.p.update(child, rights="allowed")
        self.accept(self.book.save(child, Label("출력", "공", "사람", 0, 12, basis="합성"), "작성"))
        current = plan(self.p, Policy(composites=True))
        report = distribution(current)
        for key in ("views", "recordings", "future", "invalid"):
            self.assertEqual(report.values(key)[-1], 1)
        for key in ("simulations", "boxes", "box_frames", "clear", "safe"):
            self.assertEqual(report.values(key)[-1], 0)
        self.assertEqual(report.values("risk_unknown")[-1], 2)
        self.assertEqual(distribution(plan(self.p)).values("frames")[-1], 12)

    def test_blocked_empty_selection_and_private_csv(self):
        report = distribution(plan(self.p))
        self.assertTrue(report.blocked)
        self.assertEqual(report.values("frames"), (0, 0, 0, 0))
        path = self.root / "표.csv"
        report.save(path)
        with path.open(encoding="utf-8-sig", newline="") as f:
            rows = list(csv.DictReader(f))
        self.assertEqual([r["metric"] for r in rows], [m[0] for m in METRICS])
        self.assertEqual({r["scope"] for r in rows}, {"blocked_preview"})
        with self.assertRaises(FileExistsError):
            report.save(path)
        a = self.original(0)
        self.approved(a, "민감한 이름")
        v = freeze(self.p, "개인 정보", plan(self.p))
        distribution(snapshot(self.p, v)).save(self.root / "확정.csv")
        text = (self.root / "확정.csv").read_text(encoding="utf-8-sig")
        self.assertIn("frozen," + v, text)
        for token in ("민감한 이름", "개인 정보", str(self.p.root), a):
            self.assertNotIn(token, text)

        def cancel(*_):
            raise Cancelled()

        with self.assertRaises(Cancelled):
            distribution(plan(self.p), cancel)
