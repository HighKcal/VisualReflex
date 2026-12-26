"""Observation PNGs, presentation times and the identity of edited frames."""
from fractions import Fraction
from hashlib import sha256
import json

from test_releases import Workspace
from visualreflex.edit import Motion, Recipe
from visualreflex.frames import extract, verify_extraction
from visualreflex.media import Cancelled
from visualreflex.motion import Box
from visualreflex.project import Project
from visualreflex.render import render


class FrameChecks(Workspace):
    def frames(self, asset, a=2, b=10, name="추출본"):
        root = self.root / name
        paths = extract(self.p, asset, a, b, root)
        manifest = root / "frames.json"
        self.assertEqual([p.name for p in paths], [f"frame-{i+1:08}.png" for i in range(a, b)])
        return manifest, json.loads(manifest.read_text())

    def test_raw_vfr_display_orientation_and_portable_identity(self):
        a = self.original(0, rotate=90, mirror=True, start=900, sar=Fraction(4, 3))
        path, data = self.frames(a)
        self.assertEqual((data["usage"], data["physical_truth"]), ("observation_only", "not_assessed"))
        self.assertEqual((data["width"], data["height"], data["sar"]), (90, 160, "3/4"))
        row = data["frames"][0]
        self.assertEqual((row["pts"], row["duration_ticks"]), (8403, 1500))
        self.assertEqual(Fraction(row["elapsed"]), Fraction(7503, 90000))
        self.assertEqual(Fraction(row["display_duration_s"]), Fraction(1500, 90000))
        self.assertIs(row["estimated_time"], False)
        self.assertIsNone(row["source_parent_ordinal"])
        self.assertIsNone(row["object_parent_ordinal"])
        self.p.update(a, name="관찰 대상")
        expected = verify_extraction(self.p, a, path)
        self.assertEqual((expected["count"], expected["start"], expected["stop"]), (8, 2, 10))
        other = Project.create(self.root / "복원")
        b = other.import_video(self.p.path(a))
        self.assertNotEqual(a, b)
        self.assertEqual(verify_extraction(other, b, path), expected)
        c = self.original(1, rotate=90, mirror=True, start=900, sar=Fraction(4, 3))
        with self.assertRaisesRegex(ValueError, "다른 영상"):
            verify_extraction(self.p, c, path)
        with self.assertRaisesRegex(ValueError, "계보"):
            verify_extraction(other, other.import_video(self.p.path(c)), path)

    def test_composite_descendant_and_detached_movies_never_supply_physical_truth(self):
        a, plate = self.original(0), self.original(1, blank=True)
        m = Motion("move", {0: Box(12, 35, 17, 17), 11: Box(23, 35, 17, 17)},
                   {0: Box(50, 10, 17, 17), 11: Box(70, 30, 30, 30)}, (plate, 3), tempo="2")
        moved = render(self.p, a, "이동", Recipe(0, 12, motion=m))
        path, data = self.frames(moved)
        self.assertEqual(data["parents"], dict(source=self.p.asset(a)["sha256"], plate=self.p.asset(plate)["sha256"]))
        self.assertEqual(data["physical_truth"], "invalid")
        self.assertTrue(data["future_dependency"])
        mapping = [(r["source_parent_ordinal"], r["object_parent_ordinal"]) for r in data["frames"]]
        self.assertEqual(mapping, [tuple(pair) for pair in self.p.mapping(moved)[2:10]])
        self.assertTrue(any(src != obj for src, obj in mapping))
        child = render(self.p, moved, "건너뛰기", Recipe(0, 12, stride=2))
        sub, info = self.frames(child, 0, 6, "다시")
        self.assertEqual(verify_extraction(self.p, child, sub)["physical_truth"], "invalid")
        self.assertEqual([r["source_parent_ordinal"] for r in info["frames"]], list(range(0, 12, 2)))
        other = Project.create(self.root / "독립")
        detached = other.import_video(self.p.path(moved))
        with self.assertRaisesRegex(ValueError, "계보"):
            verify_extraction(other, detached, path)
        out = self.root / "출처 미상"
        extract(other, detached, 2, 10, out)
        check = verify_extraction(other, detached, out / "frames.json")
        self.assertEqual(check["physical_truth"], "invalid")

    def test_even_self_consistent_checksum_must_match_video_pixels(self):
        a = self.original(0)
        path, data = self.frames(a)
        first, second = data["frames"][:2]
        wrong = (path.parent / second["file"]).read_bytes()
        (path.parent / first["file"]).write_bytes(wrong)
        with self.assertRaisesRegex(ValueError, "지문"):
            verify_extraction(self.p, a, path)
        first["sha256"] = sha256(wrong).hexdigest()
        path.write_text(json.dumps(data))
        with self.assertRaisesRegex(ValueError, "RGB"):
            verify_extraction(self.p, a, path)

    def test_missing_extra_symlink_and_bad_ledgers(self):
        a = self.original(0)
        path, data = self.frames(a)
        png = path.parent / data["frames"][0]["file"]
        moved = png.rename(self.root / png.name)
        with self.assertRaisesRegex(ValueError, "PNG"):
            verify_extraction(self.p, a, path)
        png.symlink_to(moved)
        with self.assertRaisesRegex(ValueError, "PNG"):
            verify_extraction(self.p, a, path)
        png.unlink()
        moved.rename(png)
        extra = path.parent / "frame-00000499.png"
        extra.touch()
        with self.assertRaisesRegex(ValueError, "목록 밖"):
            verify_extraction(self.p, a, path)
        extra.unlink()
        for key, value in (("pts", 0), ("elapsed", "0"), ("ordinal", 2.0), ("estimated_time", 0),
                           ("source_parent_ordinal", 0), ("file", "../a.png")):
            with self.subTest(key=key):
                rows = [dict(data["frames"][0], **{key: value}), *data["frames"][1:]]
                path.write_text(json.dumps(dict(data, frames=rows)))
                with self.assertRaisesRegex(ValueError, "순번"):
                    verify_extraction(self.p, a, path)
        path.write_text(json.dumps({"frames": data["frames"]}))
        with self.assertRaisesRegex(ValueError, "다시 추출"):
            verify_extraction(self.p, a, path)

    def test_cancel_and_collection_modified_mid_check(self):
        a = self.original(0)
        path, _ = self.frames(a)

        def cancel(message, i, count):
            if "PNG" in message and i == 2:
                raise Cancelled()

        with self.assertRaises(Cancelled):
            verify_extraction(self.p, a, path, cancel)

        def change(message, i, count):
            if "PNG" in message and i == count:
                path.write_text("{}")

        with self.assertRaises(ValueError):
            verify_extraction(self.p, a, path, change)
        self.assertEqual(path.read_text(), "{}")
