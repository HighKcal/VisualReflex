"""Research judgements remain separate from machine-generated evidence and proposals."""
import csv
import json
from dataclasses import replace

from cli_support import CliCase
from visualreflex.dataset import plan
from visualreflex.edit import Recipe
from visualreflex.effects import Look
from visualreflex.exchange import event_rows, export_research, write_events
from visualreflex.labels import Label, LabelBook, Observation
from visualreflex.project import Project, pack
from visualreflex.releases import freeze, snapshot
from visualreflex.render import render


class AnnotationCliTests(CliCase):
    def test_new_track_history_review_and_gui_self_review_guard(self):
        a = self.original(1)
        name = self.root / "물체.json"
        self.cli("frame", "track", a, "--start", 1, "--stop", 9, "--box", "13,35,17,17",
                 "--method", "color", "--out", name)
        draft = self.cli("label", "draft", a[:8], "--start", 1, "--stop", 9, "--event", "E1",
                         "--subject", "공", "--target", "벽", "--actor", "Codex", "--track", name, "--apply")["result"]
        self.assertEqual((draft["state"], draft["observations"], draft["outcome"], draft["risk"]),
                         ("draft", 8, "unknown", "unknown"))
        k = draft["id"]
        show = self.cli("label", "show", k, "--track")["result"]
        self.assertEqual(Label.from_dict(show["data"]), self.book.get(k).label)
        self.assertEqual(show["data"]["track"]["2"]["method"], "color")
        self.assertEqual(self.cli("label", "events", "--event", "e1")["result"]["items"][0]["pending"], 1)
        self.cli("label", "submit", k, "--rev", 1, "--apply", status=2)
        patch = ("label", "revise", k, "--rev", 1, "--actor", "Codex", "--apply", "--reason", "원본 확인")
        self.cli(*patch, "--data", "-", stdin='{"basis":"접촉 장면 없음. 판단 보류","first_seen":1}')
        self.cli(*patch, "--data", "{}", status=4)
        self.cli("label", "submit", k, "--rev", 2, "--actor", "Codex", "--apply")
        self.assertFalse(plan(self.p).included)
        self.cli("label", "approve", k, "--apply", status=2)
        with self.assertRaisesRegex(ValueError, "자체 검수 사유"):
            self.book.transition(k, 3, "approved", "codex")
        self.cli("label", "return", k, "--rev", 3, "--reason", "시작 장 재검토", "--actor", "검토", "--apply")
        self.cli("label", "revise", k, "--rev", 4, "--reason", "보완", "--data", '{"notes":"첫 장 확인"}', "--apply")
        self.cli("label", "submit", k, "--rev", 5, "--apply")
        self.book.transition(k, 6, "approved", "연구 검토자")
        history = self.cli("label", "history", k[:7])["result"]["items"]
        self.assertEqual([r["state"] for r in history],
                         ["draft", "draft", "submitted", "returned", "draft", "submitted", "approved"])
        self.assertCountEqual(history[1]["changed"], ["basis", "first_seen"])
        self.assertFalse(self.cli("label", "show", k, "--rev", 1)["result"]["current"])
        self.cli("label", "revise", k, "--rev", 7, "--reason", "삭제", "--data", "{}", "--apply", status=4)
        self.assertEqual(self.book.get(k).rev, 7)
        self.cli("project", "verify")

    def test_invalid_patch_and_tracking_source_refuse_wrong_inputs(self):
        a, b = self.original(0), self.original(1)
        draft = self.book.save(a, Label("E", "공", "벽", 0, 12, first_seen=0), "작성")
        for data in ('{"first_seen":false}', '{"track":[]}', '{"risk":"safe","outcome":"hit"}',
                     '{"state":"approved"}', '{"track":{"0":{"box":[0,0,800,8]}}}'):
            self.cli("label", "revise", draft.id, "--rev", 1, "--reason", "잘못된 입력",
                     "--data", data, "--apply", status=2)
        path = self.root / "단서.json"
        self.cli("frame", "track", a, "--box", "12,35,17,17", "--method", "color", "--out", path)
        self.cli("label", "draft", b, "--data", json.dumps(draft.label.to_dict() | {"track": {}}),
                 "--track", path, "--apply", status=2)
        self.cli("label", "draft", b, "--start", 0, "--stop", 12, "--event", "E", "--target", "벽",
                 "--subject", "공", "--track", path, "--apply", status=2)
        self.p.path(a).write_bytes(b"broken")
        self.cli("label", "submit", draft.id, "--rev", 1, "--apply", status=5)
        self.assertEqual(self.book.latest(), [draft])

    def test_observations_crosscheck_limit_rates_and_withdrawn(self):
        a = self.original(0)
        track = {i: Observation(box=(10 + i*3, 12, 10, 10)) for i in (0, 1, 2, 5)}
        row = self.book.save(a, Label("E1", "공", "보호면", 0, 8, movement="left",
                                     basis="접촉 여부 미상", track=track), "작성")
        other = self.book.save(a, replace(row.label, target="벽", track={0: Observation(box=(5, 6, 7, 8))}), "작성")
        audit = self.cli("label", "audit", "--event", "e1", "--query", "보호면")["result"]
        self.assertEqual(audit["counts"], {"observations_differ": 1, "opposite_movement": 1})
        self.assertEqual(self.book.get(row.id), row)
        path = self.root / "관측.csv"
        result = self.cli("label", "trace", row.id, "--out", path, "--limit", 2)["result"]
        self.assertAlmostEqual(result["items"][1]["dx_px_per_display_s"], 3*90000/3003)
        with path.open(encoding="utf-8-sig", newline="") as source:
            rows = list(csv.DictReader(source))
        self.assertEqual(len(rows), 8)
        self.assertEqual(rows[5]["dx_px_per_display_s"], "")
        self.book.transition(other.id, 1, "withdrawn", "검토자", "중복")
        self.assertEqual(self.cli("label", "list", "--state", "withdrawn", "--filter", "pending")["result"]["total"], 0)
        self.assertEqual(self.cli("label", "list", "--filter", "unknown")["result"]["total"], 1)

    def test_approval_conflict_and_stale_approval_remain_visible(self):
        a, b = self.original(0), self.original(1)
        r = self.approved(a, "E")
        self.approved(b, "e", safe=True)
        results = self.cli("label", "audit", "--risk", "danger")["result"]
        self.assertEqual(results["counts"]["approved_conflict"], 1)
        self.p.update(a, role="reference")
        status = self.cli("project", "status")["result"]["labels"]
        self.assertEqual((status["pending"], status["stale"], status["approved_current"]), (1, 1, 1))
        details = self.cli("video", "info", a)["result"]
        self.assertEqual((details["approved_current"], details["stale"]), (0, 1))
        pending = self.cli("label", "list", "--filter", "pending")["result"]["items"]
        self.assertEqual([item["id"] for item in pending], [r.id])

    def test_refresh_checks_derivative_before_remapping(self):
        a = self.original(0)
        self.approved(a, "E1")
        b = render(self.p, a, "좌우", Recipe(0, 12, Look(mirror=True)))
        old, = self.book.latest(b)
        changed = self.p.mapping(b)
        changed[0][0] = 1
        with self.p.db(True) as db:
            db.execute("UPDATE frame_index SET mapping=? WHERE asset=?", (pack(changed), b))
        self.cli("label", "refresh", old.id, "--rev", 1, "--apply", status=5)
        self.assertEqual(self.book.get(old.id), old)
        self.cli("video", "info", b, "--verify", status=5)


class LabelImportTests(CliCase):
    def test_coco_is_never_approved_or_allowed_to_bypass_frame_verification(self):
        a = self.original(0)
        path = self.root / "박스.json"
        frames = self.root / "frames"
        data = {"images": [{"id": 1, "width": 160, "height": 90, "file_name": "frame-00000001.png"}],
                "categories": [{"id": 0, "name": "공"}],
                "annotations": [{"id": 2, "image_id": 1, "category_id": 0, "bbox": [12, 35, 17, 17]}]}
        path.write_text(json.dumps(data))
        self.cli("frame", "extract", a, "--all", "--out", frames)
        command = ("label", "import", path, "--video", a, "--event", "E1", "--target", "벽", "--apply", "--frames")
        self.cli(*command, "", status=2)
        self.assertFalse(self.book.latest())
        result = self.cli(*command, frames)["result"]
        self.assertTrue(result["extraction_verified"])
        r = self.book.get(result["ids"][0])
        self.assertEqual((r.state, r.label.risk, r.label.outcome), ("draft", "unknown", "unknown"))
        self.assertTrue(r.warnings)
        self.cli(*command, frames, status=2)
        self.assertEqual(len(self.book.latest()), 1)

    def test_events_import_drafts_idempotence_and_csv_errors(self):
        a = self.original(2)
        self.approved(a, "E1")
        release = freeze(self.p, "판본 1", plan(self.p))
        folder = self.root / "연구용"
        export_research(self.p, release, folder)
        p = Project.create(self.root / "받을 곳")
        copied = p.import_video(self.root / "2.mov")
        p.update(copied, rights="allowed", origin="simulation")
        first = self.cli("label", "import", folder/"events.csv", "--apply", project=p.root)["result"]
        self.assertEqual((first["drafts"], first["approved"]), (1, 0))
        self.assertEqual(LabelBook(p).latest()[0].state, "draft")
        again = self.cli("label", "import", folder/"events.jsonl", "--apply", project=p.root)["result"]
        self.assertEqual(again["unchanged"], 1)
        self.assertEqual(again["group_links_before"], again["group_links_after"])
        (folder/"events.csv").write_text('"')
        self.cli("release", "verify", release, folder, status=5)
        self.cli("label", "import", folder/"events.csv", "--apply", project=p.root, status=2)

    def test_imported_links_reported_even_if_labels_identical(self):
        a, b = self.original(1), self.original(2)
        left = self.approved(a, "E1")
        self.approved(b, "E2")
        self.p.update(a, session="camera")
        self.p.update(b, session="camera")
        version = freeze(self.p, "카메라", plan(self.p))
        path = self.root / "events.jsonl"
        write_events(path, event_rows(snapshot(self.p, version)))
        receiver = Project.create(self.root / "기존 기록")
        book = LabelBook(receiver)
        for n, row in enumerate((left, self.book.latest(b)[0]), 1):
            key = receiver.import_video(self.root / f"{n}.mov")
            receiver.update(key, rights="allowed", origin="simulation")
            book.save(key, row.label, "이전 작성자")
        result = self.cli("label", "import", path, "--apply", project=receiver.root)["result"]
        self.assertEqual((result["drafts"], result["unchanged"]), (0, 2))
        self.assertEqual((result["group_links_before"], result["group_links_after"]), (0, 2))
        self.assertEqual(len(set(plan(receiver).graph.groups.values())), 1)
