import json
import sqlite3
import tempfile
import unittest
from fractions import Fraction
from pathlib import Path
from unittest.mock import patch

import cv2
import numpy as np

from support import movie, sample
from visualreflex.edit import Motion, MotionRenderer, Recipe
from visualreflex.effects import Filter, Look
from visualreflex.media import Cancelled, Reader, file_hash
from visualreflex.motion import Box
from visualreflex.project import Conflict, Project, dumps, new_folder, new_output
from visualreflex.render import extract, render, reproduce


class ProjectTests(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.root = Path(d.name)
        self.src = self.root / "주 영상.mov"
        movie(self.src)
        self.p = Project.create(self.root / "연구.vrstudio")
        self.a = self.p.import_video(self.src)

    def test_store_reopen_edit_archive_duplicates(self):
        p = self.p
        with self.assertRaises(FileExistsError):
            Project.create(p.root)
        p.rename("복원 실험")
        self.assertEqual(p.import_video(self.src), self.a)
        p.update(self.a, name="원본", notes="시험", session="A", tags="빠름, 주간",
                 rights="local", origin="recording", archived=1)
        self.assertEqual(p.assets(), [])
        self.assertEqual(p.import_video(self.src), self.a)
        self.assertEqual(len(p.assets()), 1)
        self.src.unlink()
        p = Project(p.root)
        self.assertEqual(p.name, "복원 실험")
        self.assertEqual(p.asset(self.a)["name"], "원본")
        self.assertEqual(file_hash(p.path(self.a)), p.asset(self.a)["sha256"])
        with self.assertRaises(ValueError):
            p.update(self.a, sha256="0")
        with self.assertRaises(ValueError):
            p.location("../evil", ".mov")
        with self.assertRaises(ValueError):
            p.location(self.a, "../../p")

    def test_read_only_never_updates_catalog_or_creates_work_files(self):
        p = self.p
        (p.root / ".work").rmdir()
        before = file_hash(p.db_path)
        ro = Project(p.root, read_only=True)
        self.assertEqual(ro.asset(self.a), p.asset(self.a))
        self.assertEqual(ro.verify_file(self.a), p.path(self.a))
        with self.assertRaises(PermissionError):
            ro.import_video(self.src)
        with self.assertRaises(PermissionError):
            ro.rename("다른 프로젝트")
        with ro.db() as db, self.assertRaises(sqlite3.OperationalError):
            db.execute("UPDATE settings SET value='different' WHERE key='name'")
        self.assertEqual(file_hash(p.db_path), before)
        with p.db(True) as db:
            db.execute("PRAGMA user_version=2")
            db.execute("UPDATE settings SET value='2' WHERE key='schema'")
        before = file_hash(p.db_path)
        with self.assertRaisesRegex(ValueError, "이전 형식"):
            Project(p.root, read_only=True)
        self.assertEqual(file_hash(p.db_path), before)
        self.assertFalse((p.root / ".work").exists())

    def test_rejected_project_does_not_create_directories(self):
        root = self.root / "잘못 고른 폴더"
        root.mkdir()
        catalog = root / self.p.db_path.name
        catalog.touch()
        with self.assertRaisesRegex(ValueError, "형식"):
            Project(root)
        self.assertEqual(list(root.iterdir()), [catalog])

    def test_organize_selection_is_atomic_additive_and_checked_for_changes(self):
        p = self.p
        b = render(p, self.a, "파생", Recipe(0, 3))
        p.update(self.a, tags="야간, Ball", rights="local")
        rows = p.assets()
        with self.assertRaisesRegex(ValueError, "파생"):
            p.organize(rows, session="실패", origin="recording")
        self.assertEqual(p.assets(), rows)
        p.update(b, notes="다른 창에서 수정")
        with self.assertRaisesRegex(ValueError, "새로 고친"):
            p.organize(rows, add_tags="검증", rights="allowed")
        self.assertEqual(p.asset(self.a), rows[0])
        self.assertEqual(p.asset(b)["notes"], "다른 창에서 수정")
        rows = p.assets()
        self.assertEqual(p.organize([*rows, rows[0]], add_tags="야간, ball, 낮, 낮, BAŁŁ",
                                    session="촬영 1", rights="pending"), 2)
        a, child = p.assets()
        self.assertEqual((a["tags"], child["tags"]), ("야간, Ball, 낮, BAŁŁ", "야간, ball, 낮, BAŁŁ"))
        self.assertEqual((a["session"], child["session"]), ("촬영 1", "촬영 1"))
        self.assertEqual((a["rights"], child["rights"]), ("pending", "pending"))
        self.assertEqual(child["notes"], "다른 창에서 수정")
        with self.assertRaises(ValueError):
            p.organize(p.assets(), add_tags=" , ")
        with self.assertRaises(ValueError):
            p.organize(p.assets(), name="덮어쓰기")

    def test_marks_and_sync(self):
        p = self.p
        movie(self.src, variant=1)
        b = p.import_video(self.src)
        mark = p.save_mark(self.a, "시작", 1, 2)
        p.save_mark(self.a, "한 장", 2, 3, "사건 직전", mark)
        with self.assertRaises(ValueError):
            p.save_mark(self.a, "범위 초과", 1, 25)
        p.align(self.a, b, [[0, 1], [10, 11]])
        with self.assertRaises(ValueError):
            p.align(self.a, b, [[0, 1], [1, 0]])
        p = Project(p.root)
        self.assertEqual(p.alignment(b, self.a), [[1, 0], [11, 10]])
        self.assertEqual(p.marks(self.a)[0]["note"], "사건 직전")
        p.delete_mark(mark)
        self.assertEqual(p.marks(self.a), [])

    def test_same_work_value_skips_catalog_write_after_expected_check(self):
        p, asset = self.p, self.a
        p.save_work(asset, "editor", {}, expected={})
        self.assertEqual(p.work(asset, "editor"), {})

        old_json = '{"10": [1, 2], "2": 0}'
        with p.db(True) as db:
            db.execute("UPDATE work SET value=? WHERE asset=? AND key='editor'", (old_json, asset))
        existing = {10: [1, 2], 2: 0}
        stamp = p.catalog_stamp()
        p.save_work(asset, "editor", existing)
        p.save_work(asset, "editor", existing, expected=existing)
        with self.assertRaises(Conflict):
            p.save_work(asset, "editor", existing, expected={})
        self.assertEqual(p.rows("SELECT value FROM work"), [{"value": old_json}])
        self.assertEqual(p.catalog_stamp(), stamp)

        p.save_work(asset, "editor", None, expected=existing)
        self.assertIsNone(p.work(asset, "editor", {}))
        self.assertNotEqual(p.catalog_stamp(), stamp)

    def test_lost_and_relinked(self):
        self.p.path(self.a).unlink()
        with self.assertRaises(FileNotFoundError):
            self.p.verify_file(self.a)
        other = self.root / "비슷한 파일.mov"
        movie(other, variant=2)
        with self.assertRaises(ValueError):
            self.p.relink(self.a, other)
        self.p.relink(self.a, self.src)
        self.p.verify_file(self.a)
        self.p.path(self.a).write_bytes(b"modified")
        with self.assertRaises(ValueError):
            self.p.verify_file(self.a)
        with self.assertRaises(FileExistsError):
            self.p.relink(self.a, self.src)

    def test_reimport_check_identity_and_managed_copy(self):
        p, a = self.p, self.a
        p.update(a, archived=1)
        path = p.path(a)
        path.unlink()
        self.assertEqual(p.import_video(self.src), a)
        self.assertEqual(p.verify_file(a).read_bytes(), self.src.read_bytes())
        p.update(a, archived=1)
        damaged = bytearray(path.read_bytes())
        damaged[-1] ^= 1
        path.write_bytes(damaged)
        with self.assertRaises(FileExistsError):
            p.import_video(self.src)
        self.assertEqual(path.read_bytes(), damaged)
        self.assertTrue(p.asset(a)["archived"])
        self.assertEqual(list((p.root / ".work").iterdir()), [])

    def test_copy_does_not_import_changing_files(self):
        path = self.root / "쓰는 중.mov"
        path.write_bytes(self.src.read_bytes() + bytes(2 ** 21))

        def change(phase, progress, _total):
            if phase == "프로젝트에 복사" and progress == 2 ** 20:
                with path.open("r+b") as file:
                    file.seek(progress + 10)
                    file.write(b"changed")
                # Also force a different mtime on coarse timestamp filesystems.
                import os
                os.utime(path, (100, 100))

        with self.assertRaisesRegex(ValueError, "복사 중"):
            self.p.import_video(path, change)
        self.assertEqual(len(self.p.assets()), 1)
        self.assertFalse(list((self.p.root / ".work").iterdir()))

    def test_export_cancel_full_disk_and_copy_validation_leave_no_partial(self):
        target = self.root / "사본.mov"

        def cancel(*_):
            raise Cancelled()

        for phase in ("동영상 복사", "파일 확인"):
            with self.subTest(phase=phase), self.assertRaises(Cancelled):
                self.p.export_movie(self.a, target, lambda name, *_: cancel() if name == phase else None)
            self.assertFalse(target.exists())
        with patch("visualreflex.project.shutil.disk_usage") as disk:
            disk.return_value.free = 0
            with self.assertRaisesRegex(OSError, "공간"):
                self.p.export_movie(self.a, target)
        self.assertFalse(target.exists())

        def corrupt_last_read(phase, count, total):
            if phase == "파일 확인" and count == total:
                with target.open("r+b") as out:
                    out.write(b"change")
                import os
                os.utime(target, (100, 100))

        with self.assertRaisesRegex(ValueError, "지문"):
            self.p.export_movie(self.a, target, corrupt_last_read)
        self.assertFalse(target.exists())
        with self.p.path(self.a).open("r+b") as out:
            out.write(b"broken")
        with self.assertRaisesRegex(ValueError, "지문"):
            self.p.export_movie(self.a, target)
        self.assertFalse(target.exists())

    def test_output_replacement_is_not_removed_or_accepted(self):
        def replace_target():
            target.unlink()
            target.write_text("사용자가 바꾼 파일")

        for i in range(2):
            target = self.root / f"교체 {i}.mov"

            def move(phase, *_):
                if phase == "동영상 복사" and not target.read_bytes().startswith("사용자".encode()):
                    replace_target()
                    if i == 0:
                        raise Cancelled()

            with self.assertRaises(Cancelled if i == 0 else ValueError):
                self.p.export_movie(self.a, target, move)
            self.assertEqual(target.read_text(), "사용자가 바꾼 파일")
        target = self.root / "조건.json"
        with self.assertRaisesRegex(ValueError, "대상 파일"):
            with new_output(target) as handle:
                handle.write("시험")
                replace_target()
        self.assertEqual(target.read_text(), "사용자가 바꾼 파일")
        self.assertEqual(file_hash(self.p.path(self.a)), file_hash(self.src))

    def test_reimport_and_transitive_composite_restrictions(self):
        p = self.p
        motion = Motion("remove", {3: Box(14, 34, 18, 18), 7: Box(18, 34, 18, 18)},
                        {}, (self.a, 15))
        child = render(p, self.a, "합성", Recipe(3, 8, motion=motion))
        copy = self.root / "직접 촬영.mov"
        copy.write_bytes(p.path(child).read_bytes())
        self.assertEqual(p.import_video(copy), child)
        self.assertEqual(p.asset(child)["kind"], "composite")
        with self.assertRaises(ValueError):
            p.update(child, origin="recording")
        g = render(p, child, "반전", Recipe(0, 5, Look(mirror=True), speed="2"))
        for a in (child, g, reproduce(p, g)):
            recipe = json.loads(p.asset(a)["recipe"])
            self.assertEqual(recipe["physical_truth"], "invalid")
            self.assertTrue(recipe["future_dependency"])

    def test_same_bytes_with_two_histories_require_exact_path(self):
        p = self.p
        movie(self.src, blank=True, count=7)
        blank = p.import_video(self.src)
        first = render(p, blank, "구간 추출", Recipe(0, 7))
        box = Box(40, 40, 10, 10)
        removal = Motion("remove", {0: box, 6: box}, {}, plate=(blank, 0),
                         shape="rect", feather=0, padding=0)
        second = render(p, blank, "빈 영역 합성", Recipe(0, 7, motion=removal))
        self.assertEqual(p.asset(first)["sha256"], p.asset(second)["sha256"])
        self.assertEqual(p.import_video(p.path(second)), second)
        self.assertEqual(p.import_video(p.path(first)), first)
        other = self.root / "출처를 모르는 복사본.mov"
        other.write_bytes(p.path(second).read_bytes())
        with self.assertRaisesRegex(ValueError, "여러 계보"):
            p.import_video(other)
        self.assertEqual(len(p.assets()), 4)

    def test_copied_edit_without_lineage_remains_viewable_but_has_no_physical_truth(self):
        from visualreflex.audit import verify_project
        from visualreflex.labels import Label, LabelBook
        from visualreflex.media import EDIT_TAG
        derivative = render(self.p, self.a, "자르기", Recipe(0, 5))
        offline = Project.create(self.root / "복사본")
        file = self.root / "다른 이름.mov"
        file.write_bytes(self.p.path(derivative).read_bytes())
        x = offline.import_video(file)
        self.assertEqual(offline.index(x).meta["studio_tag"], EDIT_TAG)
        self.assertIn("계보", offline.index(x).meta["warnings"][-1])
        self.assertEqual(offline.index(x).records(), self.p.index(derivative).records())
        for origin in ("recording", "simulation"):
            with self.assertRaisesRegex(ValueError, "계보"):
                offline.update(x, origin=origin)
        y = render(offline, x, "반전", Recipe(1, 4, Look(mirror=True)))
        self.assertEqual(json.loads(offline.asset(y)["recipe"])["physical_truth"], "invalid")
        normal = offline.import_video(self.src)
        book = LabelBook(offline)
        for clip in (x, y):
            with self.assertRaisesRegex(ValueError, "계보"):
                book.save(clip, Label("E", "공", "벽", 0, 2, outcome="clear"), "작업자")
        with self.assertRaisesRegex(ValueError, "근거"):
            book.save(normal, Label("E", "공", "벽", 0, 2, evidence="reference", reference=x), "작업자")
        book.save(x, Label("E", "공", "벽", 0, 2), "작업자")
        self.assertEqual(verify_project(offline)["assets"], 3)
        with offline.db(True) as db:
            db.execute("UPDATE assets SET origin='recording' WHERE id=?", (x,))
        with self.assertRaises(ValueError):
            verify_project(offline)

    def test_cancel_at_final_link_rolls_back(self):
        def abort(phase, i, count):
            if phase == "등록 확인":
                raise Cancelled()

        with self.assertRaises(Cancelled):
            render(self.p, self.a, "마지막에 취소", Recipe(0, 5), abort)
        self.assertEqual(len(self.p.assets()), 1)
        self.assertEqual(list((self.p.root / "media").iterdir()), [self.p.path(self.a)])
        self.assertEqual(list((self.p.root / ".work").iterdir()), [])

    def test_changed_publication_is_neither_registered_nor_unlinked(self):
        p = self.p
        source = p.path(self.a)
        for mode in ("render", "finish", "relink"):
            with self.subTest(mode=mode):
                changed = None
                prior = self.root / "건드리면 안 되는 파일"
                prior.write_text("보존")

                def replace(phase, *_):
                    nonlocal changed
                    if phase != "등록 확인":
                        return
                    changed = next(path for path in source.parent.iterdir()
                                   if mode == "relink" or path != source)
                    prior.replace(changed)
                    if mode != "finish":
                        raise Cancelled()

                with self.assertRaises(ValueError if mode == "finish" else Cancelled):
                    if mode == "relink":
                        source.unlink()
                        p.import_video(self.src, replace)
                    else:
                        render(p, self.a, "파생", Recipe(0, 4), replace)
                self.assertEqual(changed.read_text(), "보존")
                self.assertEqual([x["id"] for x in p.assets()], [self.a])
                self.assertFalse(list((p.root / ".work").iterdir()))
                changed.unlink()

    def test_replacement_during_extraction_preserves_the_other_folder(self):
        for cancel in (False, True):
            folder = self.root / f"추출 {cancel}"
            other = folder / "frame-00000001.png"

            def replace(phase, n, total):
                if phase == "프레임 추출" and n == 2:
                    self.assertFalse(folder.exists())
                    folder.mkdir()
                    other.write_text("별도 작업")
                    if cancel:
                        raise Cancelled()

            with self.assertRaises(Cancelled if cancel else FileExistsError):
                extract(self.p, self.a, 0, 4, folder, replace)
            self.assertEqual(list(folder.iterdir()), [other])
            self.assertEqual(other.read_text(), "별도 작업")
            self.assertFalse(list(self.root.glob(".vrstage-*")))

    def test_temporary_replacement_and_last_png_cancellation(self):
        with self.p.temporary() as path:
            path.unlink()
            path.write_text("교체됨")
        self.assertEqual(path.read_text(), "교체됨")

        def abort(phase, *_):
            if phase == "추출 확인":
                raise Cancelled()

        dest = self.root / "추출 취소"
        with self.assertRaises(Cancelled):
            extract(self.p, self.a, 0, 4, dest, abort)
        self.assertFalse(dest.exists())
        self.assertFalse(list(self.root.glob(".vrstage-*")))

    def test_temporary_movie_must_match_copy_decode_and_hash(self):
        p = self.p
        for stage in ("프로젝트에 복사", "프레임 색인", "출력 재검사"):
            with self.subTest(stage=stage):
                alt = self.root / "교체.mov"
                movie(alt, variant=2)
                expected = file_hash(alt)
                replaced = None

                def swap(phase, n, total):
                    nonlocal replaced
                    if phase == stage and not replaced:
                        replaced, = (p.root / ".work").glob("*.mov")
                        alt.replace(replaced)

                with self.assertRaisesRegex(ValueError, "바뀌었"):
                    if stage == "출력 재검사":
                        render(p, self.a, "실패", Recipe(0, 4), swap)
                    else:
                        p.import_video(self.src, swap)
                self.assertEqual(file_hash(replaced), expected)
                replaced.unlink()
                self.assertEqual([a["id"] for a in p.assets()], [self.a])
                self.assertEqual(file_hash(p.path(self.a)), file_hash(self.src))

    def test_input_changed_before_registration_including_separate_plate(self):
        p = self.p
        plate_file = self.root / "빈 장.mov"
        movie(plate_file, blank=True)
        plate = p.import_video(plate_file)
        motion = Motion("remove", {0: Box(12, 35, 17, 17), 3: Box(15, 35, 17, 17)}, {}, (plate, 3))
        for asset in (self.a, plate):
            path = p.path(asset)
            original = path.read_bytes()

            def change(phase, *_):
                if phase == "등록 확인":
                    path.write_bytes(b"changed")

            with self.subTest(asset=asset), self.assertRaisesRegex(ValueError, "보관본"):
                render(p, self.a, "실패", Recipe(0, 4, motion=motion), change)
            self.assertEqual(path.read_bytes(), b"changed")
            path.write_bytes(original)
            self.assertEqual(len(p.assets()), 2)
            self.assertEqual(len(list(path.parent.iterdir())), 2)

    def test_reject_changed_png_before_publishing(self):
        def change(phase, *_):
            if phase == "추출 확인":
                png, = self.root.glob(".vrstage-*/ready/frame-00000001.png")
                png.write_bytes(b"modified")

        dest = self.root / "추출 실패"
        with self.assertRaisesRegex(ValueError, "frame-00000001.png"):
            extract(self.p, self.a, 0, 4, dest, change)
        self.assertFalse(dest.exists())
        self.assertFalse(list(self.root.glob(".vrstage-*")))

    def test_folder_collision_and_replaced_staging_directories(self):
        dest = self.root / "동시 출력"
        with self.assertRaises(FileExistsError):
            with new_folder(dest) as staging:
                dest.mkdir()
                existing = dest.stat()
                (staging / "새 자료").touch()
        self.assertEqual(dest.stat().st_ino, existing.st_ino)
        self.assertEqual(list(dest.iterdir()), [])

        for parent in (True, False):
            for cancel in (True, False):
                output = self.root / f"교체 {parent} {cancel}"
                with self.subTest(parent=parent, cancel=cancel), self.assertRaises(Cancelled if cancel else ValueError):
                    with new_folder(output) as staging:
                        current = staging.parent if parent else staging
                        current.rename(output.with_suffix(".saved"))
                        current.mkdir()
                        other = current / "다른 사용자 파일"
                        other.write_text("유지")
                        if cancel:
                            raise Cancelled()
                self.assertEqual(other.read_text(), "유지")
                self.assertFalse(output.exists())

    def test_reproduction_compares_with_previous_rgb_before_publishing(self):
        p = self.p
        asset = render(p, self.a, "가" * 300, Recipe(0, 3, Look(mirror=True)))
        self.assertLessEqual(len(p.asset(reproduce(p, asset))["name"]), 300)
        apply = Filter.__call__

        def changed_reader(op, rgb, i):
            return apply(op, rgb, i) ^ 1

        with patch.object(Filter, "__call__", changed_reader), self.assertRaisesRegex(ValueError, "기존 결과"):
            reproduce(p, asset)
        self.assertEqual(len(p.assets()), 3)
        self.assertEqual(len(list((p.root / "media").iterdir())), 3)

    def test_limit_and_exact_mark_thumbnail(self):
        movie(self.src, count=180)
        other = self.p.import_video(self.src)
        self.assertIsNone(self.p.thumbnail(other, 17))
        self.p.save_mark(other, "정확한 장", 17, 18)
        self.assertIsNotNone(self.p.thumbnail(other, 17))
        with self.assertRaisesRegex(ValueError, "100만"):
            Recipe(0, 180, speed="0.01", fps="2000").plan(self.p.index(other).timeline)

    def test_extraction_no_overlays(self):
        folder = self.root / "추출"
        result = extract(self.p, self.a, 2, 5, folder)
        self.assertEqual(len(result), 3)
        pts = json.loads((folder / "frames.json").read_text())["frames"]
        self.assertEqual([x["ordinal"] for x in pts], [2, 3, 4])
        self.assertEqual(pts[0]["pts"], 7503)
        for i, path in enumerate(result, 2):
            np.testing.assert_array_equal(cv2.imread(str(path))[:, :, ::-1], sample(i))
        with self.assertRaises(FileExistsError):
            extract(self.p, self.a, 6, 7, folder)

    def test_vfr_and_reproduction(self):
        recipe = Recipe(3, 24, Look(noise=6, seed=98, size=(77, 43), mirror=True),
                        stride=2, speed="3/2")
        result = render(self.p, self.a, "1.5배", recipe)
        copy = reproduce(self.p, result)
        a, b, c = [self.p.index(i) for i in (self.a, result, copy)]
        self.assertEqual(b.signatures, c.signatures)
        self.assertEqual(b.timeline.times, c.timeline.times)
        self.assertEqual([m[0] for m in self.p.mapping(result)], list(range(3, 24, 2)))
        self.assertEqual(b.timeline.end, (a.timeline.end - a.timeline.times[3]) * Fraction(2, 3))
        with self.assertRaises(ValueError):
            self.p.update(result, origin="recording")

    def test_cfr_and_single_sample(self):
        r = render(self.p, self.a, "CFR", Recipe(0, 24, fps="60000/1001"))
        timing = self.p.index(r).timeline
        self.assertEqual(timing.times[1], Fraction(1001, 60000))
        self.assertEqual([m[0] for m in self.p.mapping(r)][:3], [0, 0, 1])
        r = render(self.p, self.a, "끝", Recipe(23, 24))
        self.assertEqual(len(self.p.index(r).timeline), 1)
        self.assertEqual(self.p.mapping(r), [[23, None]])

    def test_two_parents_and_object_time(self):
        movie(self.src, blank=True)
        b = self.p.import_video(self.src)
        observed = {0: Box(11, 34, 18, 18), 23: Box(34, 34, 18, 18)}
        target = {0: Box(80, 34, 18, 18), 23: Box(95, 34, 22, 22)}
        m = Motion("move", observed, target, (b, 0), tempo="2", methods={0: "manual"})
        recipe = Recipe(0, 24, motion=m)
        self.assertEqual(Recipe.from_dict(json.loads(dumps(recipe.to_dict()))), recipe)
        child = render(self.p, self.a, "가상 경로", recipe)
        self.assertEqual({r["parent"] for r in self.p.parents(child)}, {self.a, b})
        self.assertIsNone(self.p.mapping(child)[-1][1])
        self.assertEqual(self.p.mapping(child)[5][1], 9)
        self.assertEqual(json.loads(self.p.asset(child)["recipe"])["physical_truth"], "invalid")
        with Reader(self.p.path(child), self.p.index(child)) as rd:
            with MotionRenderer(self.p, self.a, m, 0, 24) as preview:
                np.testing.assert_array_equal(rd.frame(5), preview.frame(5))
            self.assertFalse((rd.frame(23)[30:55, :, 0] > 200).any())

    def test_cancel_and_validation_rollback(self):
        def abort(phase, i, n):
            if phase in ("프로젝트에 복사", "파생 영상 생성", "프레임 추출"):
                raise Cancelled()

        with self.assertRaises(Cancelled):
            self.p.import_video(self.src, abort)
        with self.assertRaises(Cancelled):
            render(self.p, self.a, "생성 취소", Recipe(0, 20), abort)
        with self.assertRaises(Cancelled):
            extract(self.p, self.a, 0, 24, self.root / "cancel", abort)
        with self.assertRaises(ValueError):
            render(self.p, self.a, "부적합", Recipe(0, 24, fps="not-a-rate"))
        with self.assertRaises(ValueError):
            render(self.p, self.a, "키 없음", Recipe(0, 24, motion=Motion("move", {}, {})))
        self.assertFalse((self.root / "cancel").exists())
        self.assertEqual(len(self.p.assets()), 1)
        self.assertEqual(len(list((self.p.root / "media").iterdir())), 1)
        self.assertFalse(list((self.p.root / ".work").iterdir()))
