"""Exercise the projected box files separately from the full event ledger."""
from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import cv2

from support import movie
from visualreflex.audit import verify_project
from visualreflex.coco import export_coco, import_coco
from visualreflex.dataset import Policy, plan
from visualreflex.edit import Recipe
from visualreflex.exchange import export_research, verify_research
from visualreflex.frames import extract
from visualreflex.labels import Label, LabelBook, Observation
from visualreflex.media import Cancelled, Reader
from visualreflex.project import Project, uid
from visualreflex.releases import freeze
from visualreflex.render import render


class CocoTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)
        self.p = Project.create(self.folder / "첫 프로젝트")
        self.video = self.folder / "원본 이름 비공개.mov"
        movie(self.video, 12)
        self.a = self.p.import_video(self.video)
        self.p.update(self.a, origin="simulation", rights="allowed")
        self.book = LabelBook(self.p)
        self.label = Label("던지기17", "노란 공", "대상1", 1, 11, outcome="hit", risk="danger",
                           contact=(6, 7), evidence="simulation", basis="비공개 센서 자료",
                           criterion="모의 접촉 규칙", notes="개인 작업 메모",
                           track={1: Observation(box=(0., .5, 15.25, 9), point=(4, 3)),
                                  2: Observation(point=(3, 1)),
                                  5: Observation("partial", box=(159.25, 89., .75, 1.), method="color"),
                                  6: Observation("occluded"), 10: Observation("outside")})
        self.output = self.folder / "출력"
        self.output.mkdir()

    def row(self, asset=None, split="train", **fields):
        a = asset or self.a
        info = self.p.asset(a)
        index = self.p.index(a)
        data = self.label.to_dict()
        data.update(fields)
        return dict(id=uid(), asset=a, rev=3, split=split, sha256=info["sha256"],
                    stream=index.meta["stream"], width=160, height=90, frames=info["frames"], data=data)

    def frames(self, asset=None, split="train"):
        a = asset or self.a
        index = self.p.index(a)
        result = []
        with Reader(self.p.path(a), index) as reader:
            for n in range(len(index.timeline)):
                px = reader.frame(n)
                png = cv2.imencode(".png", cv2.cvtColor(px, cv2.COLOR_RGB2BGR))[1]
                result.append(dict(asset=a, ordinal=n, split=split, width=160, height=90,
                                   file_name=f"images/{split}/{a}-{n:09}.png",
                                   sample_rgb_crc32=index.signatures[n], sha256=sha256(png).hexdigest()))
        return result

    def read(self, split="train"):
        return json.loads((self.output / "annotations" / f"instances_{split}.json").read_text())

    def load(self, data, *, asset=None, **options):
        path = self.folder / "상자.json"
        path.write_text(data if type(data) is str else json.dumps(data), encoding="utf-8")
        return import_coco(self.p, asset or self.a, path, "외부 작업자", event="가져오기", target="영역", **options)

    @staticmethod
    def external():
        return {
            "images": [{"id": 5, "width": 160, "height": 90, "file_name": "frame-00000001.png"},
                       {"id": 7, "width": 160, "height": 90, "file_name": "frame-00000012.png"}],
            "categories": [{"id": 0, "name": "공"}],
            "annotations": [{"id": 2, "image_id": 7, "category_id": 0, "bbox": [140, 80, 20, 10]},
                            {"id": 9, "image_id": 5, "category_id": 0, "bbox": [0, 0, 16.5, 9]}],
        }

    def test_generic_boxes_against_explicit_pngs_remain_drafts(self):
        folder = self.folder / "검증할 추출본"
        extract(self.p, self.a, 0, 12, folder)
        manifest = folder / "frames.json"
        boxes = self.load(self.external(), frames_manifest=manifest)
        self.assertEqual({b.label.start for b in boxes}, {0, 11})
        for b in boxes:
            self.assertEqual((b.state, b.label.risk, b.label.outcome), ("draft", "unknown", "unknown"))
            self.assertIn(sha256(manifest.read_bytes()).hexdigest(), b.reason)
        self.assertEqual(verify_project(self.p)["annotations"], 2)

    def test_no_extra_ordinal_or_renaming_even_for_unlabelled_images(self):
        folder = self.folder / "일부"
        extract(self.p, self.a, 0, 10, folder)
        manifest = folder / "frames.json"
        data = self.external()
        data["annotations"].pop(0)
        with self.assertRaisesRegex(ValueError, "이름·범위"):
            self.load(data, frames_manifest=manifest)
        data["images"].pop()
        data["images"][0].update(file_name="crop.png", vr_ordinal=0)
        with self.assertRaisesRegex(ValueError, "이름·범위"):
            self.load(data, frames_manifest=manifest)
        self.assertFalse(self.book.latest())

    def test_changes_during_draft_save_abort_the_whole_batch(self):
        for i, name in enumerate(("frame-00000004.png", "frames.json", "상자.json", "frame-00000013.png")):
            folder = self.folder / f"세트-{i}"
            extract(self.p, self.a, 0, 12, folder)
            manifest = folder / "frames.json"
            file = (self.folder if name == "상자.json" else folder) / name

            def change(message, i, total):
                if message == "COCO 초안 저장" and i == total:
                    file.write_bytes(b"changed")

            with self.subTest(file=name), self.assertRaisesRegex(ValueError, "바뀌"):
                self.load(self.external(), frames_manifest=manifest, progress=change)
            self.assertFalse(self.book.latest())
            self.assertEqual(file.read_bytes(), b"changed")

    def test_release_to_research_to_new_project(self):
        for target in ("대상1", "대상2"):
            label = Label.from_dict(self.row(target=target)["data"])
            new = self.book.save(self.a, label, "기록자")
            submitted = self.book.transition(new.id, new.rev, "submitted", "기록자")
            self.book.transition(new.id, submitted.rev, "approved", "검수자")
        version = freeze(self.p, "박스 판본", plan(self.p, Policy(ratios=(1, 0, 0))))
        folder = self.folder / "내보내기"
        counts = export_research(self.p, version, folder)
        self.assertEqual(counts, dict(frames=10, labels=2, boxes=2))
        self.assertEqual(verify_research(self.p, version, folder), counts)
        src = folder / "annotations" / "instances_train.json"
        raw = src.read_text()
        for private in (self.video.name, self.label.basis, self.label.criterion, self.label.notes,
                        "contact", "outcome", "risk", "segmentation", "검수자"):
            self.assertNotIn(private, raw)
        doc = json.loads(raw)
        self.assertEqual([i["vr_ordinal"] for i in doc["images"]], [1, 5])
        self.assertEqual(doc["categories"], [{"id": 1, "name": "object"}])
        self.assertEqual([r["area"] for r in doc["annotations"]], [137.25, .75])
        self.assertTrue(all(len(r["vr_tracks"]) == 2 for r in doc["annotations"]))
        other = Project.create(self.folder / "새 프로젝트")
        asset = other.import_video(self.video)
        self.assertNotEqual(self.a, asset)
        with self.assertRaisesRegex(ValueError, "출처"):
            import_coco(other, asset, src, "수신자")
        other.update(asset, origin="simulation")
        folder = self.folder / "선택 구간"
        extract(self.p, self.a, 1, 11, folder)
        with self.assertRaisesRegex(ValueError, "추출본 선택을 해제"):
            import_coco(other, asset, src, "수신자", frames_manifest=folder / "frames.json")
        drafts = import_coco(other, asset, src, "수신자", event="복원", target="일반 자료용")
        audit = verify_project(other)
        self.assertEqual((audit["annotations"], audit["revisions"], audit["stale"]), (2, 2, 0))
        self.assertEqual({r.label.target for r in drafts}, {"대상1", "대상2"})
        for r in drafts:
            item = r.label
            self.assertEqual((r.state, r.rev, item.event, item.subject), ("draft", 1, "던지기17", "노란 공"))
            self.assertEqual((item.start, item.stop, set(item.track)), (1, 11, {1, 5}))
            self.assertEqual(item.track[5], Observation("partial", box=(159.25, 89, .75, 1), method="imported"))
            self.assertEqual((item.outcome, item.risk, item.evidence), ("unknown", "unknown", "none"))
            self.assertIsNone(item.contact)
            self.assertTrue(r.warnings)

    def test_deterministic_splits_and_only_observed_images(self):
        video = self.folder / "다른.mov"
        movie(video, 12, variant=2)
        b = self.p.import_video(video)
        rows = [self.row(), self.row(b, "test"), self.row(event="다른 사건")]
        frames = self.frames() + self.frames(b, "test")
        counts = export_coco(self.output, rows, frames)
        self.assertEqual(counts, {"annotations/instances_train.json": 4,
                                  "annotations/instances_val.json": 0,
                                  "annotations/instances_test.json": 2})
        self.assertEqual(self.read("val")["images"], [])
        self.assertEqual(self.read("val")["annotations"], [])
        self.assertTrue(all(x["vr_asset"] == b for x in self.read("test")["images"]))
        second = self.folder / "재생성"
        second.mkdir()
        export_coco(second, rows[::-1], frames[::-1])
        for path in counts:
            self.assertEqual((self.output / path).read_bytes(), (second / path).read_bytes())
        result = self.load(self.read())
        self.assertEqual({r.label.event for r in result}, {"던지기17", "다른 사건"})

    def test_per_camera_import_does_not_rename_or_split_same_incident(self):
        video = self.folder / "다른 시점.mov"
        movie(video, 12, variant=2)
        b = self.p.import_video(video)
        event = "가" * 300
        rows = [self.row(a, event=event) for a in (self.a, b)]
        export_coco(self.output, rows, self.frames() + self.frames(b))
        src = self.output / "annotations" / "instances_train.json"
        for k, asset in enumerate((self.a, b)):
            r, = import_coco(self.p, asset, src, "외부", event=f"시점{k}", target="일반용")
            self.assertEqual((r.id, r.label.event), (rows[k]["id"], event))
        groups = plan(self.p, Policy(group_sessions=False)).graph.groups
        self.assertEqual(groups[self.a], groups[b])
        self.book.transition(r.id, r.rev, "withdrawn", "검수", "오류")
        with self.assertRaisesRegex(ValueError, "이미"):
            import_coco(self.p, b, src, "외부")

    def test_explicit_asset_wins_and_ambiguous_digest_fallback_fails(self):
        a = render(self.p, self.a, "첫 변형", Recipe(0, 12))
        b = render(self.p, self.a, "둘째 변형", Recipe(0, 12))
        rows = [self.row(a), self.row(b, event="별도 촬영")]
        export_coco(self.output, rows, self.frames(a) + self.frames(b))
        data = self.read()
        one, = self.load(data, asset=a)
        self.assertEqual(one.label.event, "던지기17")
        self.assertEqual(self.book.latest(b), [])
        third = render(self.p, self.a, "세 번째", Recipe(0, 12))
        with self.assertRaisesRegex(ValueError, "원본 하나"):
            self.load(data, asset=third)
        with self.assertRaises(ValueError):
            self.load(data, asset=self.a)

    def test_local_content_ambiguity_is_not_guessed(self):
        a = render(self.p, self.a, "원본과 같은 생김새", Recipe(0, 12))
        export_coco(self.output, [self.row(a)], self.frames(a))
        other = Project.create(self.folder / "복원")
        source = other.import_video(self.video)
        b = render(other, source, "하나", Recipe(0, 12))
        render(other, source, "둘", Recipe(0, 12))
        with self.assertRaisesRegex(ValueError, "모호"):
            import_coco(other, b, self.output / "annotations/instances_train.json", "작업",
                        event="재입력", target="외부")
        self.assertEqual(LabelBook(other).latest(), [])

    def test_bad_native_links_are_not_plain_coco(self):
        export_coco(self.output, [self.row()], self.frames())
        data = self.read()
        for field, wrong in (("vr_ordinal", 2), ("vr_rgb_crc32", 0), ("vr_video_sha256", "0"*64),
                             ("vr_frame_sha256", "9"*64), ("width", 159), ("vr_stream", 5),
                             ("vr_asset", uid()), ("vr_ordinal", True)):
            changed = deepcopy(data)
            changed["images"][0][field] = wrong
            with self.subTest(field=field), self.assertRaises(ValueError):
                self.load(changed)
        changed = deepcopy(data)
        changed["annotations"][0]["vr_tracks"][0]["target"] = "바뀐 대상"
        with self.assertRaisesRegex(ValueError, "대응"):
            self.load(changed)
        changed.pop("info")
        with self.assertRaises(ValueError):
            self.load(changed)
        self.assertEqual(self.book.latest(), [])
        data["annotations"].reverse()
        data["images"].reverse()
        data["annotations"][1]["bbox"][0] = .75
        one, = self.load(data)
        self.assertEqual(one.label.track[1].box[0], .75)

    def test_invalid_projection_does_not_publish_partial_files(self):
        rows, frames = [self.row(), self.row(target="다른 표적")], self.frames()
        rows[1]["data"]["track"]["5"]["box"] = (0, 0, 1, 1)
        with self.assertRaisesRegex(ValueError, "다른 박스"):
            export_coco(self.output, rows, frames)
        with self.assertRaisesRegex(ValueError, "중복"):
            export_coco(self.output, [rows[0], rows[0]], frames)
        with self.assertRaisesRegex(ValueError, "중복"):
            export_coco(self.output, [rows[0]], frames + [frames[2]])
        frames[1]["split"] = "val"
        with self.assertRaisesRegex(ValueError, "분할"):
            export_coco(self.output, [rows[0]], frames)
        self.assertEqual(list(self.output.iterdir()), [])

    def test_cancel_projection_and_preexisting_files(self):
        def stop(phase, i, total):
            if phase == "COCO 주석 기록" and i == 1:
                raise Cancelled()

        rows, frames = [self.row()], self.frames()
        with self.assertRaises(Cancelled):
            export_coco(self.output, rows, frames, stop)
        self.assertFalse((self.output / "annotations").exists())
        folder = self.output / "annotations"
        folder.mkdir()
        original = folder / "instances_val.json"
        original.write_text("예전 기록")
        with self.assertRaises(FileExistsError):
            export_coco(self.output, rows, frames)
        self.assertEqual(list(folder.iterdir()), [original])
        self.assertEqual(original.read_text(), "예전 기록")

    def test_external_numbering_one_draft_per_annotation_and_duplicate_import(self):
        data = self.external()
        data["annotations"][0].update(track_id=3, risk="danger", outcome="hit")
        data["annotations"][1].update(track_id=3)
        first, second = self.load(data)
        self.assertEqual(first.label.track[11].box, (140, 80, 20, 10))
        self.assertEqual((first.label.start, first.label.stop), (11, 12))
        self.assertEqual((second.label.start, second.label.stop), (0, 1))
        self.assertNotEqual(first.label.subject, second.label.subject)
        self.assertEqual((first.label.event, first.label.target), ("가져오기", "영역"))
        self.assertEqual((first.label.outcome, first.label.risk), ("unknown", "unknown"))
        with self.assertRaisesRegex(ValueError, "이미"):
            self.load(data)
        self.assertEqual(len(self.book.latest()), 2)

    def test_explicit_zero_based_ordinal_and_no_image_access(self):
        data = self.external()
        data["images"][0].update(vr_ordinal=4, file_name="missing/추출되지않음.png")
        data["images"][1].pop("file_name")
        data["images"][1]["vr_ordinal"] = 7
        data["annotations"][1]["bbox"] = [.1, .2, .3, .4]
        at_seven, at_four = self.load(data)
        self.assertEqual(at_seven.label.start, 7)
        self.assertEqual(at_four.label.track[4].box, (.1, .2, .3, .4))

    def test_ambiguous_image_mappings_and_sources_fail(self):
        for change in (dict(width=159), dict(height=True), dict(vr_ordinal=1), dict(vr_ordinal=False),
                       dict(file_name="frame-00000000.png"), dict(file_name="frame-00000013.png"),
                       dict(file_name="001.png"), dict(file_name="../frame-00000001.png"),
                       dict(file_name="frame-00000012.png"), dict(file_name="foo", vr_ordinal=12),
                       dict(vr_asset="other"), dict(video_id=2), dict(id=7), dict(id=False)):
            data = self.external()
            data["images"][0].update(change)
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.load(data)
        data = self.external()
        data["images"][0]["video_id"] = 1
        data["images"][1]["video_id"] = 2
        with self.assertRaises(ValueError):
            self.load(data)
        with self.assertRaises(ValueError):
            self.load({**self.external(), "videos": [{"id": 1}, {"id": 2}]})
        self.assertFalse(self.book.latest())

    def test_incompatible_coordinate_declarations_block_subpixel_misinterpretation(self):
        for place in ("root", "info", "image", "annotation"):
            data = self.external()
            data["annotations"][0]["bbox"] = [.1, .2, .3, .4]
            slot = {"root": data, "info": data.setdefault("info", {}), "image": data["images"][1],
                    "annotation": data["annotations"][0]}[place]
            slot["normalized"] = True
            with self.subTest(place=place), self.assertRaisesRegex(ValueError, "픽셀"):
                self.load(data)
        self.assertFalse(self.book.latest())

    def test_unsupported_or_duplicate_annotations_fail(self):
        for change in (dict(id=2), dict(image_id=-1), dict(image_id=4), dict(category_id=False),
                       dict(category_id=6), dict(iscrowd=1), dict(normalized=True), dict(bbox_mode="xyxy"),
                       dict(bbox=[-1, 0, 1, 1]), dict(bbox=[0, 0, 161, 90]), dict(bbox=[0, 0, 0, 1]),
                       dict(bbox=[1, 1, 1]), dict(bbox=[False, 0, 1, 1]), dict(bbox=[0, 0, float("nan"), 1])):
            data = self.external()
            data["annotations"][1].update(change)
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.load(data)
        data = self.external()
        data["annotations"].append({**data["annotations"][0], "id": 12})
        with self.assertRaisesRegex(ValueError, "중복"):
            self.load(data)
        with self.assertRaisesRegex(ValueError, "중복"):
            self.load('{"images": [], "images": []}')
        self.assertFalse(self.book.latest())

    def test_cancel_and_late_conflict_roll_back_all_drafts(self):
        def cancel(phase, i, total):
            if phase == "COCO 초안 저장" and i == 1:
                raise Cancelled()

        data = self.external()
        with self.assertRaises(Cancelled):
            self.load(data, progress=cancel)
        self.assertEqual(self.book.latest(), [])
        self.assertEqual(self.p.rows("SELECT * FROM annotations"), [])
        self.load({**data, "annotations": [data["annotations"][1]]})
        with self.assertRaisesRegex(ValueError, "이미"):
            self.load(data)
        self.assertEqual(len(self.book.latest()), 1)
        self.assertEqual(self.book.latest()[0].label.start, 0)

    def test_tampered_video_blocks_even_external_drafts(self):
        self.p.path(self.a).write_bytes(b"changed")
        with self.assertRaisesRegex(ValueError, "지문"):
            self.load(self.external())
        self.assertEqual(self.book.latest(), [])
