"""Rebind stored edit inputs only to the same footage and transformation history."""
from dataclasses import replace
import json

from test_releases import Workspace
from visualreflex.audit import verify_project
from visualreflex.edit import Motion, Recipe
from visualreflex.effects import Look
from visualreflex.media import Index
from visualreflex.motion import Box
from visualreflex.project import Project, dumps
from visualreflex.queuefile import read_queue, write_queue
from visualreflex.render import render


class QueueTests(Workspace):
    def setUp(self):
        super().setUp()
        self.src = self.original(0)
        self.plate = self.original(1, blank=True)
        self.other = Project.create(self.root / "다른 작업")
        self.target = self.other.import_video(self.p.path(self.src))
        self.blank = self.other.import_video(self.p.path(self.plate))
        self.path = self.root / "편집.json"

    def recipe(self, plate):
        motion = Motion("move", {0: Box(12, 35, 17, 17), 11: Box(23, 35, 17, 17)},
                        {0: Box(49, 12, 16, 16), 11: Box(80, 24, 24, 24)}, plate=(plate, 3))
        return Recipe(0, 12, Look(mirror=True, seed=94, noise=1), "3/2", "50", motion=motion)

    def save(self, *plates):
        entries = [(str(i), self.recipe(a)) for i, a in enumerate(plates)]
        write_queue(self.path, self.p, self.src, self.p.index(self.src), entries)
        return entries

    def load(self):
        return read_queue(self.path, self.other, self.target, self.other.index(self.target))

    def test_repeat_source_and_separate_background_in_new_project(self):
        before = self.save(self.src, self.plate, self.plate)
        text = self.path.read_bytes()
        self.assertNotIn(str(self.root).encode(), text)
        entries, changed = self.load()
        self.assertEqual(changed, 2)
        self.assertEqual([r.motion.plate for _, r in entries], [(self.target, 3), (self.blank, 3), (self.blank, 3)])
        for (name, a), (_, b) in zip(before[:2], entries[:2], strict=True):
            left = render(self.p, self.src, name, a)
            right = render(self.other, self.target, name, b)
            self.assertEqual(self.p.index(left).signatures, self.other.index(right).signatures)
            self.assertEqual(self.p.mapping(left), self.other.mapping(right))
            self.assertEqual(self.p.index(left).timeline.times, self.other.index(right).timeline.times)
            self.assertEqual(json.loads(self.other.asset(right)["recipe"])["physical_truth"], "invalid")
            self.assertEqual(self.other.asset(right)["rights"], "pending")
        self.assertTrue(verify_project(self.other)["replayed"])
        self.assertEqual(self.path.read_bytes(), text)

    def test_stored_plate_and_timeline_required_even_when_id_is_same(self):
        self.save(self.plate)
        obj = json.loads(self.path.read_text())
        for change in ({"timeline_sha256": "e"*64}, {"stream": False}, {"self": True}, {"lineage": "c"*64}):
            changed = json.loads(dumps(obj))
            changed["inputs"]["plates"][self.plate].update(change)
            self.path.write_text(dumps(changed))
            with self.subTest(change=change), self.assertRaisesRegex(ValueError, "계보"):
                read_queue(self.path, self.p, self.src, self.p.index(self.src))
        obj["items"][0][1]["motion"]["plate"][1] = 12
        self.path.write_text(dumps(obj))
        with self.assertRaisesRegex(ValueError, "장 번호"):
            self.load()

    def test_ambiguous_derivative_and_missing_plate_never_fall_back_to_first(self):
        edit = Recipe(0, 12, Look(cover=(0, 0, 160, 90)))
        selected = render(self.p, self.plate, "빈 장면", edit)
        self.save(selected)
        wrong = render(self.other, self.target, "같은 화소", edit)
        self.assertEqual(self.p.asset(selected)["sha256"], self.other.asset(wrong)["sha256"])
        with self.assertRaisesRegex(ValueError, "계보"):
            self.load()
        correct = render(self.other, self.blank, "같은 편집", edit)
        entries, count = self.load()
        self.assertEqual((count, entries[0][1].motion.plate), (1, (correct, 3)))
        duplicate = render(self.other, self.blank, "다른 승인", edit)
        self.other.update(duplicate, rights="allowed")
        with self.assertRaisesRegex(ValueError, "여럿"):
            self.load()
        self.assertIsNone(self.other.work(self.target, "batch"))

    def test_missing_frame_duration_binds_the_inferred_clock(self):
        original = self.p.index(self.src)
        samples = original.records()[:1]
        samples[0][1] = None
        left, right = (Index.restore(dict(original.meta, nominal=fps), samples) for fps in ("30", "60"))
        choice = Recipe(0, 1, fps="60")
        self.assertEqual(left.records(), right.records())
        self.assertEqual([len(choice.plan(v.timeline)) for v in (left, right)], [2, 1])
        write_queue(self.path, self.p, self.src, left, [("60 FPS", choice)])
        self.assertEqual(read_queue(self.path, self.other, self.target, left)[0], [("60 FPS", choice)])
        with self.assertRaisesRegex(ValueError, "시각 지문"):
            read_queue(self.path, self.other, self.target, right)
        data = json.loads(self.path.read_text())
        self.path.write_text(dumps({k: data[k] for k in ("source_sha256", "items")}))
        with self.assertRaisesRegex(ValueError, "시간표"):
            read_queue(self.path, self.other, self.target, right)

    def test_draft_only_and_distinct_original_plate_ids_cannot_collapse(self):
        recipe = self.recipe(self.plate)
        write_queue(self.path, self.p, self.src, self.p.index(self.src), [], ("초안", recipe))
        entries, count = self.load()
        expected = replace(recipe, motion=replace(recipe.motion, plate=(self.blank, 3)))
        self.assertEqual((entries, count), ([("초안", expected)], 1))
        self.path.unlink()
        edit = Recipe(0, 12, Look(contrast=1.2))
        twins = [render(self.p, self.plate, str(i), edit) for i in range(2)]
        self.save(*twins)
        render(self.other, self.blank, "한 후보", edit)
        with self.assertRaisesRegex(ValueError, "한 영상"):
            self.load()
