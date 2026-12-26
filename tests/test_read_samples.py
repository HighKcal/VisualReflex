from fractions import Fraction
import json
import sqlite3
from unittest.mock import patch

import numpy as np

from scripts.read_samples import Samples
from support import sample
from test_releases import Workspace
from visualreflex.dataset import plan
from visualreflex.exchange import export_research
from visualreflex.project import Project
from visualreflex.releases import freeze, review_export
from visualreflex.split import SPLITS


class ReadSamplesTests(Workspace):
    def setUp(self):
        super().setUp()
        self.a, self.b = self.original(0), self.original(1)
        self.first = self.approved(self.a, "앞 사건", outcome="unknown", risk="unknown",
                                   contact=None, start=1, stop=6, first_seen=None, track={})
        self.second = self.approved(self.a, "뒤 사건", safe=True, start=4, stop=9,
                                    first_seen=None, track={})
        self.last = self.approved(self.a, "별도 구간", safe=True, start=10, stop=12,
                                  first_seen=None, track={})
        self.approved(self.b, "다른 자료")
        preview = plan(self.p)
        self.split = preview.assignment[self.a]
        self.other = preview.assignment[self.b]
        self.release = freeze(self.p, "검사", preview)
        self.folder = self.root / "연구용 내보내기"
        export_research(self.p, self.release, self.folder)
        self.project = Project(self.p.root, read_only=True)

    def read(self):
        return Samples(self.project, self.folder, self.split)

    def test_split_streams_exact_rgb_in_display_order_and_keeps_labels_separate(self):
        samples = self.read()
        self.assertEqual(samples.version, self.release)
        self.assertEqual(samples.verified, {"frames": 20, "labels": 4, "boxes": 2})
        ordinals, times = [], []
        for rgb, frame in samples.frames():
            ordinal = frame["ordinal"]
            self.assertIsInstance(rgb, np.ndarray)
            self.assertEqual(rgb.dtype, np.uint8)
            np.testing.assert_array_equal(rgb, sample(ordinal))
            self.assertEqual((frame["asset"], frame["split"]), (self.a, self.split))
            self.assertNotIn("outcome", frame)
            ordinals.append(ordinal)
            times.append(Fraction(frame["display_time_s"]))
        self.assertEqual(ordinals, [1, 2, 3, 4, 5, 6, 7, 8, 10, 11])
        self.assertTrue(all(a < b for a, b in zip(times, times[1:])))
        self.assertGreater(len({b - a for a, b in zip(times, times[1:])}), 1)

        def ids(ordinal):
            return {row["id"] for row in samples.labels_for(self.a, ordinal)}

        self.assertEqual(ids(1), {self.first.id})
        self.assertEqual(ids(4), {self.first.id, self.second.id})
        self.assertEqual(ids(6), {self.second.id})
        self.assertEqual(ids(9), set())
        self.assertEqual(ids(10), {self.last.id})
        unknown = samples.labels_for(self.a, 1)[0]["data"]
        self.assertEqual((unknown["outcome"], unknown["risk"], unknown["contact"]), ("unknown", "unknown", None))
        self.assertIsNone(unknown["track"].get("1"))
        self.assertEqual(samples.labels_for(self.b, 1), ())

    def test_empty_split_and_invalid_split_folder_project_or_release(self):
        empty = next(split for split in SPLITS if split not in {self.split, self.other})
        self.assertEqual(list(Samples(self.project, self.folder, empty).frames()), [])
        with self.assertRaisesRegex(ValueError, "한 분할"):
            Samples(self.project, self.folder, "all")
        with self.assertRaisesRegex(ValueError, "출력 폴더"):
            Samples(self.project, self.root / "없는 폴더", self.split)
        with self.assertRaisesRegex(ValueError, "판본이 없습니다"):
            Samples(Project.create(self.root / "다른 프로젝트"), self.folder, self.split)
        descriptor = self.folder / "dataset.json"
        data = json.loads(descriptor.read_text(encoding="utf-8"))
        data["version"] = freeze(self.p, "다른 판본", plan(self.p))
        descriptor.write_text(json.dumps(data), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "판본"):
            self.read()

    def test_blocked_by_current_rights_and_review_state(self):
        self.p.update(self.a, rights="pending")
        with self.assertRaisesRegex(ValueError, "사용권·승인·근거 변경"):
            self.read()
        self.p.update(self.a, rights="allowed")
        self.book.transition(self.first.id, self.first.rev, "withdrawn", "검수", "철회 확인")
        with self.assertRaisesRegex(ValueError, "사용권·승인·근거 변경"):
            self.read()

    def test_verifies_unselected_split_before_reading_any_pixels(self):
        other_image = next((self.folder / "images" / self.other).glob("*.png"))
        other_image.write_bytes(other_image.read_bytes() + b"modified")
        with self.assertRaisesRegex(ValueError, "지문"):
            self.read()

    def test_open_reader_cannot_use_withdrawn_rows_even_before_first_frame(self):
        samples = self.read()
        frames = samples.frames()
        self.book.transition(self.first.id, self.first.rev, "withdrawn", "검수", "연구 철회")
        for get in [lambda: samples.labels_for(self.a, 1), lambda: next(frames), lambda: next(samples.frames())]:
            with self.assertRaisesRegex(ValueError, "사용권·승인·근거 변경"):
                get()

    def test_rights_are_rechecked_during_a_pass_including_wal_only_writes(self):
        with sqlite3.connect(self.p.db_path) as live:
            self.addCleanup(live.close)
            self.assertEqual(live.execute("PRAGMA journal_mode=WAL").fetchone()[0], "wal")
            live.execute("SELECT count(*) FROM assets").fetchone()
            samples = self.read()
            frames = samples.frames()
            next(frames)
            self.p.save_mark(self.a, "무관한 변경", 2, 3)
            self.assertEqual(next(frames)[1]["ordinal"], 2)
            self.p.update(self.b, rights="pending")
            self.assertGreater(self.p.db_path.with_name(self.p.db_path.name + "-wal").stat().st_size, 0)
            with self.assertRaisesRegex(ValueError, "사용권·승인·근거 변경"):
                next(frames)
            with self.assertRaisesRegex(ValueError, "사용권·승인·근거 변경"):
                samples.labels_for(self.a, 1)
            self.p.update(self.b, rights="allowed")
            self.assertEqual(samples.labels_for(self.a, 1)[0]["id"], self.first.id)
            self.assertEqual(len(list(samples.frames())), 10)

    def test_change_during_check_does_not_whitelist_a_later_catalog(self):
        samples = self.read()

        def change_after_reading(project, value):
            result = review_export(project, value)
            self.p.update(self.a, rights="pending")
            return result

        with patch("scripts.read_samples.review_export", side_effect=change_after_reading):
            with self.assertRaisesRegex(ValueError, "프로젝트가 바뀌"):
                next(samples.frames())
        with self.assertRaisesRegex(ValueError, "사용권·승인·근거 변경"):
            samples.labels_for(self.a, 1)

    def test_rejects_a_png_changed_after_verification(self):
        samples = self.read()
        path = self.folder / f"images/{self.split}/{self.a}-000000001.png"
        path.write_bytes(path.read_bytes() + b"modified")
        with self.assertRaisesRegex(ValueError, "PNG가 변경"):
            next(samples.frames())

    def test_rejects_a_ledger_changed_after_verification(self):
        samples = self.read()
        path = self.folder / "frames.jsonl"
        with path.open("a", encoding="utf-8") as handle:
            handle.write("{}\n")
        with self.assertRaisesRegex(ValueError, "frames.jsonl이 변경"):
            next(samples.frames())
