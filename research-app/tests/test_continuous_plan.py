"""A full recording is an input even when no label exists in it."""
from dataclasses import replace

from cli_support import CliCase
from test_releases import Workspace
from visualreflex.audit import verify_project
from visualreflex.dataset import Policy, plan
from visualreflex.distribution import distribution
from visualreflex.edit import Recipe
from visualreflex.exchange import compare_releases, export_research
from visualreflex.releases import (export_bundle, freeze, restore_bundle, review_export,
                                   snapshot)
from visualreflex.render import render
from visualreflex.study import stream_truth


class ContinuousPlanTests(Workspace):
    def test_exposures_lock_full_unworked_originals_and_exclude_all_children(self):
        a, b, c, d = [self.original(n) for n in range(4)]
        self.p.update(c, role="reference")
        self.p.update(d, rights="local")
        self.approved(a, "E")
        child = render(self.p, a, "view", Recipe(0, 12))
        self.p.update(child, rights="allowed")
        self.accept(self.book.latest(child)[0])
        settings = Policy(task="stream", composites=True)
        full = plan(self.p, settings)
        self.assertEqual(full.inputs, {a, b})
        self.assertNotIn(child, full.inputs)
        self.assertEqual(plan(self.p, replace(settings, local=True)).inputs, {a, b, d})
        self.assertTrue(plan(self.p, replace(settings, group_sessions=False)).issues)
        self.assertFalse(plan(self.p, replace(settings, simulations=False)).inputs)
        self.assertFalse(settings.composites or settings.derivatives)
        self.assertEqual(set(full.exposure), {a, b, child})
        key = freeze(self.p, "연속", full)
        value = snapshot(self.p, key)
        self.assertEqual(value["stream_inputs"], sorted((a, b)))
        self.assertEqual(stream_truth(value, b)["events"], [])
        self.assertEqual(stream_truth(value, b)["unmarked"], "unknown")
        self.assertEqual(distribution(full).counts, distribution(value).counts)
        self.assertEqual(distribution(value).values("frames")[-1], 24)
        self.assertEqual(distribution(value).values("labels")[-1], 1)
        with self.assertRaisesRegex(ValueError, "stream export"):
            export_research(self.p, key, self.root / "no")
        restored = restore_bundle(export_bundle(self.p, key, self.root / "local"), self.root / "copy")
        self.assertEqual(verify_project(restored)["versions"], 1)
        self.assertEqual(snapshot(restored, key), value)
        self.assertFalse(review_export(restored, value)[1])
        self.p.update(b, rights="pending")
        self.assertTrue(review_export(self.p, value)[1])
        self.p.update(b, rights="allowed")
        self.approved(b, "new")
        self.assertTrue(review_export(self.p, value)[1])
        self.assertEqual(plan(self.p).assignment[b], full.assignment[b])

    def test_no_event_full_input_does_not_become_a_negative_or_zero_frame_comparison(self):
        a = self.original(0)
        full = plan(self.p, Policy(task="stream"))
        self.assertFalse(full.issues or full.included or full.events)
        key = freeze(self.p, "before", full)
        self.approved(a, "E", safe=True)
        other = freeze(self.p, "after", plan(self.p))
        diff = compare_releases(self.p, key, other)
        self.assertEqual(diff["frames"][full.assignment[a]], dict(before=12, after=10, removed=2, added=0))
        self.assertEqual(verify_project(self.p)["versions"], 2)
        self.assertEqual(distribution(snapshot(self.p, key)).values("safe_events")[-1], 0)

    def test_ordinary_plan_compatibility_and_session_linking(self):
        a, b = (self.original(n, session="take") for n in (1, 2))
        self.approved(a, "E")
        before = freeze(self.p, "관측", plan(self.p))
        self.assertEqual(snapshot(self.p, before)["format"], "visualreflex.local/2")
        self.assertIn(b, plan(self.p).locked)
        preview = plan(self.p, Policy(task="stream"))
        self.assertEqual(preview.assignment[a], preview.assignment[b])
        self.assertEqual(preview.inputs, {a, b})


class ContinuousCliTests(CliCase):
    def test_batch_can_publish_check_and_verify_the_opaque_input_files(self):
        from test_cli_batch import jobs
        self.original(1)
        release = freeze(self.p, "check", plan(self.p, Policy(task="stream")))
        spec = jobs(("export", "stream", "export", release, "--out", "rgb"),
                    ("check", "stream", "verify", release, "@export.out", "--sha256", "@export.manifest_sha256"))
        out = self.root / "outputs"
        result = self.cli("batch", "run", spec, "--out", out)["result"]
        self.assertEqual(result["succeeded"], 2)
        self.assertTrue(self.cli("batch", "verify", out)["result"]["same_inputs"])
        path = self.root / "inputs"
        self.cli("stream", "export", release, "--out", path)
        external = jobs(("check", "stream", "verify", release, str(path)))
        report = self.cli("batch", "check", external)["result"]
        self.assertEqual(report["input_files"], sum(p.is_file() for p in path.rglob("*")))

    def test_unmarked_stream_plan_uses_separate_source_rows(self):
        a = self.original(0)
        path = self.root / "plan.json"
        self.cli("dataset", "plan", "--task", "stream", "--out", path)
        self.cli("dataset", "check", path)
        result = self.cli("dataset", "selection", path, "--status", "included")["result"]
        row, = result["items"]
        self.assertEqual((row["asset"], row["unit"]), (a, "source"))
        key = self.cli("dataset", "freeze", path, "--name", "all", "--apply")["result"]["id"]
        self.assertEqual(self.cli("release", "check", key)["result"]["labels"], 0)
        self.cli("project", "verify")
