"""Verify persistent records before and after work through the CLI."""
from dataclasses import replace
from hashlib import sha256
import json
from pathlib import Path
import shutil
from unittest.mock import patch

from cli_support import CliCase
from visualreflex.cli.common import Context, Problem
from visualreflex.cli.main import catalogue, invoke
from visualreflex.dataset import digest, plan
from visualreflex.duplicates import save_decision
from visualreflex.labels import Label, Observation
from visualreflex.project import Conflict, Project, dumps
from visualreflex.releases import freeze


class InventoryTests(CliCase):
    def setUp(self):
        super().setUp()
        self.asset = self.original(0)
        self.path = self.root / "기준표.json"

    def before(self):
        return self.cli("project", "verify", "--out", self.path)["result"]

    def against(self, *options, status=0, project=None):
        payload = self.cli("project", "verify", "--against", self.path, *options, status=status, project=project)
        return payload["error"] if status else payload["result"]

    def test_private_deterministic_inventory_and_repeat_on_relocated_project(self):
        self.approved(self.asset, "비공개 사건", notes="공유하지 않는 구절")
        original = self.cli("project", "verify")["result"]
        saved = self.before()
        self.assertEqual({k: saved[k] for k in original}, original)
        self.assertEqual(Path(saved["manifest"]), self.path)
        contents = self.path.read_bytes()
        self.assertEqual(saved["manifest_sha256"], sha256(contents).hexdigest())
        for value in ("비공개 사건", "공유하지 않는 구절", "원본 0", "검수", str(self.p.root)):
            self.assertNotIn(value.encode(), contents)
        doc = json.loads(contents)
        self.assertEqual(doc["format"], "visualreflex.inventory/1")
        self.assertEqual(doc["project"], self.p.id)
        self.assertEqual(len(doc["items"]["labels"]), 1)

        # Preview JPEGs, the view location and an unfinished edit are session data.
        replacement = shutil.copytree(self.p.root, self.root / "복사.vrstudio")
        p = Project(replacement)
        with p.db(True) as db:
            db.execute("DELETE FROM previews")
        p.save_work(self.asset, "view", [1, 0, 3, None])
        p.save_work(self.asset, "batch", {"value": "미완성"})
        confirmed = self.against("--sha256", saved["manifest_sha256"], project=replacement)
        self.assertTrue(confirmed["pinned"])
        self.assertTrue(all(row["changed"] == row["missing"] == row["added"] == 0
                            for row in confirmed["changes"].values()))
        second_path = self.root / "다시.json"
        self.cli("project", "verify", "--out", second_path, project=replacement)
        self.assertEqual(second_path.read_bytes(), contents)

    def test_old_history_and_track_changes_are_reported_even_when_latest_labels_match(self):
        heads = []
        for event in ("작성자 이력", "관측 이력", "누락 이력"):
            data = Label(event, "공", "표적", 0, 4, track={0: Observation(point=(20, 42))})
            old = self.book.save(self.asset, data, "주석")
            heads.append(self.book.save(self.asset, replace(data, notes="현재"), "작성",
                                        annotation=old.id, expected=old.rev, reason="메모 갱신"))
        self.before()
        actor, track, removed = (r.id for r in heads)
        with self.p.db(True) as db:
            db.execute("UPDATE revisions SET actor=? WHERE annotation=? AND rev=1", ("별도 작성자", actor))
            old = json.loads(db.execute("SELECT data FROM revisions WHERE annotation=? AND rev=1", (track,)).fetchone()[0])
            old["track"]["0"]["point"] = [21, 42]
            db.execute("UPDATE revisions SET data=? WHERE annotation=? AND rev=1", (dumps(old), track))
            db.execute("DELETE FROM revisions WHERE annotation=?", (removed,))
            db.execute("DELETE FROM annotations WHERE id=?", (removed,))
        self.assertEqual([self.book.get(actor), self.book.get(track)], heads[:2])
        extra = self.book.save(self.asset, Label("새 관측", "공", "표적", 0, 4), "주석")
        failure = self.against("--allow-additions", status=5)
        self.assertEqual(failure["code"], "inventory_changed")
        self.assertEqual(failure["details"]["changes"]["labels"],
                         dict(changed=2, missing=1, added=1,
                              examples=dict(changed=sorted([actor, track]), missing=[removed], added=[extra.id])))

    def test_only_new_videos_labels_and_releases_can_be_allowed(self):
        self.approved(self.asset, "원본 사건")
        saved = self.before()
        child = self.cli("edit", "render", self.asset, "--brightness", "10", "--apply")["result"]["items"][0]["id"]
        proposed = self.book.latest(child)[0]
        self.assertEqual(proposed.state, "proposed")
        other = self.original(1)
        added = self.approved(other, "새 사건")
        first = freeze(self.p, "첫 판본", plan(self.p))
        second = freeze(self.p, "다음 판본", plan(self.p))

        self.assertEqual(self.against(status=5)["code"], "inventory_changed")
        result = self.against("--allow-additions", "--sha256", saved["manifest_sha256"])
        self.assertEqual(result["assets"], 3)
        self.assertTrue(result["replayed"])
        expected = dict(assets=[child, other], labels=[proposed.id, added.id], releases=[first, second])
        for kind, row in result["changes"].items():
            self.assertEqual(row["changed"], 0)
            self.assertEqual(row["missing"], 0)
            self.assertEqual(row["added"], len(expected.get(kind, [])))
            self.assertEqual(row["examples"]["added"], sorted(expected.get(kind, [])))

        self.p.save_mark(other, "관심 구간", 0, 1)
        self.assertEqual(self.against("--allow-additions", status=5)["details"]["changes"]["marks"]["added"], 1)

    def test_project_video_clock_mark_sync_and_duplicates_counts_and_examples(self):
        other = self.original(1)
        mark = self.p.save_mark(self.asset, "초기 구간", 0, 2)
        self.p.align(self.asset, other, [[0, 0]])
        save_decision(self.p, self.asset, other, "separate", "초기 검사")
        self.before()
        self.p.rename("프로젝트 이름 수정")
        self.p.update(self.asset, notes="영상 메모")
        self.p.delete_mark(mark)
        added = [self.p.save_mark(self.asset, f"새 구간 {i}", 0, 2) for i in range(7)]
        self.p.align(self.asset, other, [[1, 1]])
        save_decision(self.p, self.asset, other, "separate", "근거 보강")
        info, index = self.p.asset(other), self.p.index(other)
        clock = dict(version=1, source_sha256=info["sha256"], stream=index.meta["stream"],
                     time_base=str(index.timeline.base), clock_id="camera", reference="exposure_start",
                     rows=[[i, stamp.pts, "measured", i * 10, i * 10 + 5, "측정표"]
                           for i, stamp in enumerate(index.timeline.stamps)])
        self.p.save_work(other, "capture", dict(clock, sha256=digest(clock)))
        changes = self.against("--allow-additions", status=5)["details"]["changes"]
        for kind, ids in dict(project=[self.p.id], assets=[self.asset, other],
                              alignments=[":".join(sorted([self.asset, other]))],
                              duplicate_links=[":".join(sorted([self.asset, other]))]).items():
            self.assertEqual(changes[kind]["changed"], len(ids))
            self.assertEqual(changes[kind]["examples"]["changed"], sorted(ids))
        self.assertEqual(changes["marks"], dict(changed=0, missing=1, added=7,
                                              examples=dict(changed=[], missing=[mark], added=sorted(added)[:5])))

    def test_strict_pinned_manifest_and_option_validation(self):
        saved = self.before()
        contents = self.path.read_bytes()
        original = json.loads(contents)
        self.assertEqual(self.against("--sha256", "0" * 64, status=5)["code"], "inventory_invalid")
        other = Project.create(self.root / "다른 프로젝트")
        self.assertEqual(self.against(project=other.root, status=5)["code"], "inventory_invalid")

        changed = json.loads(contents)
        changed["items"]["assets"][self.asset] = "a" * 64
        changed_fingerprint = dumps(changed) + "\n"
        malformed = json.loads(contents)
        malformed["items"]["assets"][self.asset] = True
        malformed["sha256"] = digest({k: v for k, v in malformed.items() if k != "sha256"})
        for tampered in (changed_fingerprint, dumps(malformed) + "\n", "{}\n",
                         contents.decode().replace('"format":', '"format":null,"format":'),
                         dumps(original) + "\n\n"):
            self.path.write_text(tampered)
            self.assertEqual(self.against(status=5)["code"], "inventory_invalid")
        self.path.unlink()
        self.assertEqual(self.against(status=5)["code"], "inventory_invalid")
        other_path = self.root / "실제 기준표.json"
        other_path.write_bytes(contents)
        self.path.symlink_to(other_path)
        self.assertEqual(self.against(status=5)["code"], "inventory_invalid")
        self.path.unlink()
        self.path.write_bytes(contents)
        self.assertTrue(self.against("--sha256", saved["manifest_sha256"])["pinned"])
        for args in (("--out", "새.json", "--against", self.path),
                     ("--allow-additions",), ("--out", "새.json", "--sha256", saved["manifest_sha256"])):
            self.cli("project", "verify", *args, status=2)
        self.assertFalse((self.root / "새.json").exists())

    def test_full_verification_gates_comparison_and_atomic_publication_retries(self):
        media = self.p.path(self.asset)
        raw = media.read_bytes()
        media.write_bytes(b"changed media")
        self.cli("project", "verify", "--out", self.path, status=5)
        self.assertFalse(self.path.exists())
        media.write_bytes(raw)

        stray = media.parent / "미등록.mov"
        stray.write_bytes(raw)
        problem = self.cli("project", "verify", "--out", self.path, status=5)["error"]
        self.assertEqual(problem["code"], "project_review")
        self.assertFalse(self.path.exists())
        stray.unlink()

        args = catalogue().parse_args(["project", "verify", "--out", str(self.path)])
        ctx = Context(self.p.root)

        def during_verify(phase, count, total):
            if phase == "보관본 확인":
                self.p.update(self.asset, notes="외부 변경")

        ctx.progress = during_verify
        with self.assertRaises(Conflict):
            invoke(ctx, args, {})
        self.assertFalse(self.path.exists())

        def racing_target(ready, target):
            self.assertTrue(json.loads(ready.read_bytes())["sha256"])
            target.write_bytes(b"concurrent new file")
            raise FileExistsError(target)

        with patch("visualreflex.cli.inventory.os.link", side_effect=racing_target):
            with self.assertRaises(FileExistsError):
                invoke(Context(self.p.root), args, {})
        self.assertEqual(self.path.read_bytes(), b"concurrent new file")
        self.assertFalse(list(self.root.glob(".inventory-*")))
        self.path.unlink()
        self.before()
        self.cli("project", "verify", "--out", self.path, status=4)
        self.against()
        args = catalogue().parse_args(["project", "verify", "--against", str(self.path)])
        ctx = Context(self.p.root)

        def remove_reference(phase, count, total):
            if phase == "보관본 확인":
                self.path.unlink()

        ctx.progress = remove_reference
        with self.assertRaises(Problem) as error:
            invoke(ctx, args, {})
        self.assertEqual(error.exception.code, "inventory_invalid")
        self.before()
        media.write_bytes(b"changed media")
        self.assertEqual(self.against(status=5)["code"], "project_invalid")

    def test_batch_binds_manifest_and_exact_sha256(self):
        self.approved(self.asset, "원본 사건")
        jobs = dumps([
            dict(id="before", args=["project", "verify", "--out", "baseline.json"]),
            dict(id="edit", args=["edit", "render", self.asset, "--brightness", "10"]),
            dict(id="after", args=["project", "verify", "--against", "@before.manifest",
                                  "--sha256", "@before.manifest_sha256", "--allow-additions"]),
        ])
        out = self.root / "batch"
        checked = self.cli("batch", "check", jobs)["result"]
        self.assertTrue(checked["changes_project"])
        self.assertEqual(checked["items"][2]["depends"], ["before"])
        result = self.cli("batch", "run", jobs, "--out", out, "--confirm", checked["confirmation"], "--apply")["result"]
        self.assertTrue(result["complete"])
        before, edit, after = [json.loads(Path(row["response"]).read_bytes())["result"] for row in result["steps"]]
        self.assertEqual(after["manifest"], before["manifest"])
        self.assertEqual(after["manifest_sha256"], before["manifest_sha256"])
        self.assertTrue(after["pinned"])
        self.assertEqual(after["changes"]["assets"]["examples"]["added"], [edit["items"][0]["id"]])
        self.assertEqual((after["changes"]["labels"]["changed"], after["changes"]["labels"]["added"]), (0, 1))
        self.assertTrue(self.cli("batch", "verify", out)["result"]["complete"])
