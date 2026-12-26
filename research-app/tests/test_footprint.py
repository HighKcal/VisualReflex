"""Private split references across independent synthetic projects."""
from dataclasses import replace
import json
from unicodedata import normalize

from cli_support import CliCase
from support import movie
from test_cli_batch import jobs
from test_releases import Workspace
from visualreflex import footprint, study, study_log
from visualreflex.dataset import Policy, digest, plan
from visualreflex.exchange import event_rows, write_events
from visualreflex.exposure import inspect_references, read_reference
from visualreflex.labels import Label, LabelBook
from visualreflex.media import Cancelled, file_hash
from visualreflex.project import Project, dumps
from visualreflex.releases import export_bundle, freeze, restore_bundle, snapshot, versions
from visualreflex.split import group_id


STREAM = Policy(task="stream")


def take(project, asset, recording, previous=None):
    source = dict(study_log.SOURCE, recording=recording, camera="비공개 카메라", background="공용 배경",
                  basis="개인 경로 /tmp/private")
    return study.register_source(project, asset, "담당자 A", source, previous=previous)["id"]


class FootprintTests(Workspace):
    def test_import_citations_survive_grouping_with_another_file_in_external_footprint(self):
        a, b, c, d = [self.original(i) for i in range(4)]
        sha = {k: self.p.asset(k)["sha256"] for k in (a, b, c, d)}
        prior = Project.create(self.root / "이전")
        members = [prior.import_video(self.p.path(k)) for k in (b, d)]
        for k in members:
            prior.update(k, session="공통", rights="allowed", origin="simulation")
        with prior.db(True) as db:
            db.execute("INSERT INTO import_groups VALUES(?,?)", (members[0], group_id([sha[a]])))
        held = freeze(prior, "이전", plan(prior, STREAM, assignment=dict.fromkeys(members, "test")))
        path = self.root / "previous.vrref"
        footprint.save(prior, held, path)
        ref = read_reference(path)
        self.assertEqual(len(ref.associations), 2)
        other = Project.create(self.root / "새 프로젝트")
        x, y = [other.import_video(self.p.path(k)) for k in (a, c)]
        for k in (x, y):
            other.update(k, rights="allowed", origin="simulation")
        with other.db(True) as db:
            db.execute("INSERT INTO import_groups VALUES(?,?)", (y, group_id([sha[a], sha[b]])))
        preview = plan(other, STREAM, assignment={x: "test", y: "train"})
        report = inspect_references(other, preview, [ref])
        self.assertEqual((report.matched, report.blocked), (2, True))
        with self.assertRaisesRegex(ValueError, "배정 차이"):
            freeze(other, "차단", preview, references=[ref])

    def test_snapshot_only_includes_exposed_groups_and_carries_forward_aliases(self):
        a, b, c = (self.original(i) for i in range(3))
        self.p.update(b, role="reference")
        self.p.update(c, rights="pending")
        self.approved(a, "비공개 사건")
        first = freeze(self.p, "첫 판본", plan(self.p))
        early = self.root / "first.vrref"
        footprint.save(self.p, first, early)
        old, = read_reference(early, keep_records=True).records
        self.assertEqual(old["asset"], a)
        self.assertFalse(old["recording_sha256"])
        take(self.p, a, "촬영 01")
        take(self.p, b, "촬영 01")
        imported = "d" * 64
        with self.p.db(True) as db:
            db.execute("INSERT INTO import_groups VALUES(?,?)", (b, imported))
        freeze(self.p, "보조 시점", plan(self.p, STREAM))
        self.p.update(a, archived=True)
        self.p.update(c, rights="allowed")
        current = freeze(self.p, "미작업만", plan(self.p, STREAM))
        value = snapshot(self.p, current)
        self.assertEqual(value["stream_inputs"], [c])
        self.assertFalse(value["included"])
        latest = self.root / "latest.vrref"
        result = footprint.save(self.p, current, latest)
        self.assertEqual(result["sha256"], file_hash(latest))
        self.assertEqual((result["exposed_assets"], result["groups"]), (3, 2))
        table = read_reference(latest, keep_records=True)
        rows = {r["asset"]: r for r in table.records}
        self.assertEqual((table.release, table.snapshot_sha256), (current, digest(value)))
        self.assertEqual({k: r["split"] for k, r in rows.items()}, value["exposure"])
        self.assertEqual(set(rows[b]["source_groups"]), {old["group"], imported})
        self.assertEqual(rows[b]["group"], rows[a]["group"])
        self.assertFalse(rows[c]["source_groups"] or rows[c]["event_sha256"])
        other = Project.create(self.root / "다른 프로젝트")
        new = self.root / "다른 파일.mov"
        movie(new, 12, variant=7)
        local = other.import_video(new)
        other.update(local, rights="allowed", origin="simulation")
        with other.db(True) as db:
            db.execute("INSERT INTO import_groups VALUES(?,?)", (local, imported))
        linked = inspect_references(other, plan(other, STREAM), [table])
        self.assertEqual(linked.matched, 1)
        self.assertEqual(linked.links[rows[b]["group"]].local[0]["inputs"], 1)
        self.assertFalse(linked.links[rows[c]["group"]].local)
        for text in ("비공개", "카메라", "공용 배경", "촬영 01", "담당자 A", "/tmp", "원본 0",
                     "미작업만", "danger", "simulation", "접촉", "created", "first_seen", value["created"]):
            self.assertNotIn(text, latest.read_text())
        again = self.root / "again.vrref"
        footprint.save(self.p, first, again)
        self.assertEqual(early.read_bytes(), again.read_bytes())
        restored = restore_bundle(export_bundle(self.p, current, self.root / "bundle"), self.root / "copy")
        duplicate = self.root / "restored.vrref"
        footprint.save(restored, current, duplicate)
        self.assertEqual(latest.read_bytes(), duplicate.read_bytes())

    def test_previously_exposed_group_adds_a_new_camera_even_without_a_current_input(self):
        a = self.original(0)
        freeze(self.p, "첫", plan(self.p, STREAM, assignment={a: "test"}))
        self.p.update(a, archived=True)
        b, c, unused = (self.original(i) for i in (1, 2, 3))
        self.p.update(b, role="reference")
        self.p.update(unused, rights="pending")
        take(self.p, a, "이전")
        take(self.p, b, "이전")
        self.book.save(b, Label("같은 사건", "공", "대상", 0, 10), "작성")
        key = freeze(self.p, "추가", plan(self.p, STREAM))
        self.assertNotIn(b, snapshot(self.p, key)["exposure"])
        path = self.root / "complete.vrref"
        self.assertEqual(footprint.save(self.p, key, path)["exposed_assets"], 3)
        table = read_reference(path, keep_records=True)
        self.assertEqual({r["asset"] for r in table.records}, {a, b, c})
        local = Project.create(self.root / "other")
        imported = local.import_video(self.root / "1.mov")
        local.update(imported, rights="allowed", origin="simulation")
        preview = plan(local, STREAM)
        self.assertTrue(inspect_references(local, preview, [table]).blocked)
        with self.assertRaises(ValueError):
            freeze(local, "미허용", preview, references=[table])
        body, _ = footprint.read(path)
        del body["groups"][snapshot(self.p, key)["groups"][a]]["assets"][b]
        path.write_text(dumps(dict(body, sha256=digest(body))) + "\n")
        with self.assertRaisesRegex(ValueError, "빠진 영상"):
            read_reference(path)

    def test_corrected_event_and_recording_ids_match_separately_across_projects(self):
        a, b = self.original(1), self.original(2)
        old = self.approved(a, "원정 A")
        self.accept(self.book.save(a, replace(old.label, event="정정한 사건"), "수정자",
                                   annotation=old.id, expected=old.rev, reason="명칭 변경"))
        previous = take(self.p, b, "연속 B")
        take(self.p, b, "정정한 촬영", previous)
        key = freeze(self.p, "과거", plan(self.p, STREAM, assignment={a: "val", b: "test"}))
        path = self.root / "prior.vrref"
        footprint.save(self.p, key, path)
        table = read_reference(path, keep_records=True)
        other = Project.create(self.root / "별도")
        local = []
        for i in range(4):
            src = self.root / f"other{i}.mov"
            movie(src, 12, variant=10 + i)
            item = other.import_video(src)
            other.update(item, rights="allowed", origin="simulation", session=f"S-{i}")
            local.append(item)
        x, y, z, w = local
        LabelBook(other).save(x, Label(normalize("NFD", "원정 a"), "공", "대상", 0, 10), "작성")
        prior = take(other, y, normalize("NFD", "연속 b"))
        take(other, y, "다시 정정", prior)
        # Recording and event names have distinct domains. Same session or background
        # in two projects supplies no evidence on its own.
        take(other, z, "원정 A")
        LabelBook(other).save(w, Label("연속 B", "공", "대상", 0, 10), "작성")
        preview = plan(other, STREAM, assignment=dict.fromkeys(local, "train"))
        report = inspect_references(other, preview, [table, table])
        self.assertEqual((report.matched, report.conflicts), (2, ()))
        self.assertEqual(report.align(preview), {x: "val", y: "test", z: "train", w: "train"})
        self.assertIn("촬영 묶음 지문", str(report.details))
        self.assertIn("사건 지문", str(report.details))
        self.assertNotIn("연속 B", str(report.details))
        # A legacy row with different IDs and file but the old event name still conflicts.
        row, = event_rows(snapshot(self.p, key))
        row = dict(row, asset="a"*32, id="b"*32, sha256="c"*64, group="d"*64, split="train")
        row["data"]["event"] = "정정한 사건"
        legacy = self.root / "legacy.csv"
        write_events(legacy, [row])
        for refs in ([table, read_reference(legacy)], [read_reference(legacy), table]):
            conflict = inspect_references(other, preview, refs)
            self.assertEqual(len(conflict.conflicts), 1)
            with self.assertRaisesRegex(ValueError, "충돌"):
                conflict.align(preview)

    def test_tamper_and_cancellation_do_not_leave_an_accepted_file_or_release(self):
        a, b = self.original(1), self.original(2)
        view = plan(self.p, STREAM)
        key = freeze(self.p, "원본", view)
        path = self.root / "private.vrref"

        def cancel(phase, *_):
            if phase == "분할 대조표 저장":
                raise Cancelled()

        with self.assertRaises(Cancelled):
            footprint.save(self.p, key, path, cancel)
        self.assertFalse(path.exists())
        footprint.save(self.p, key, path)
        original = path.read_bytes()
        current = plan(self.p, STREAM)
        table = read_reference(path)
        path.write_bytes(original + b" ")
        with self.assertRaisesRegex(ValueError, "지문"):
            read_reference(path)
        self.assertTrue(inspect_references(self.p, current, [table]).stale)
        path.write_bytes(original)
        for field, bad in (("split", "other"), ("source_groups", ["a"*64]*2), ("extra", 0)):
            body = json.loads(original)
            del body["sha256"]
            body["groups"][view.graph.groups[a]][field] = bad
            path.write_text(dumps(dict(body, sha256=digest(body))) + "\n")
            with self.assertRaises(ValueError):
                read_reference(path)
        body = json.loads(original)
        del body["sha256"]
        body["groups"][view.graph.groups[b]]["assets"].update(body["groups"][view.graph.groups[a]]["assets"])
        path.write_text(dumps(dict(body, sha256=digest(body))) + "\n")
        with self.assertRaisesRegex(ValueError, "중복"):
            read_reference(path)
        path.write_bytes(original)

        def alter(phase, i, total):
            if phase == "판본 고정" and i == total:
                path.write_bytes(original + b" ")

        with self.assertRaisesRegex(ValueError, "바뀌"):
            freeze(self.p, "검사 중 변경", current, alter, references=[read_reference(path)])
        self.assertEqual(len(versions(self.p)), 1)


class FootprintCliTests(CliCase):
    def test_batch_reference_uses_completed_footprint_and_plan(self):
        self.original(2)
        key = freeze(self.p, "원본", plan(self.p, STREAM))
        spec = jobs(("prior", "release", "footprint", key, "--out", "split.vrref"),
                    ("plan", "dataset", "plan", "--task", "stream", "--reference", "@prior.out", "--out", "p.json"),
                    ("check", "dataset", "check", "@plan.out", "--include-matches"))
        out = self.root / "batch"
        self.assertEqual(self.cli("batch", "run", spec, "--out", out)["result"]["succeeded"], 3)
        self.assertTrue(self.cli("batch", "verify", out)["result"]["same_inputs"])

    def test_renamed_unmarked_reference_uses_saved_plan_and_rechecks_output(self):
        a = self.original(1)
        prior = Project.create(self.root / "과거")
        src = self.root / "도입.mov"
        movie(src, 12, variant=2)
        first = prior.import_video(src)
        second = prior.import_video(self.root / "1.mov")
        prior.update(first, rights="allowed", origin="simulation", session="A")
        prior.update(second, rights="allowed", origin="simulation", role="reference", name="다른 이름", session="A")
        key = freeze(prior, "기준", plan(prior, STREAM, assignment={first: "test", second: "test"}))
        ref = self.root / "old.vrref"
        result = self.cli("release", "footprint", "기준", "--out", ref, project=prior.root)["result"]
        self.assertEqual((result["id"], result["private"], result["exposed_assets"]), (key, True, 2))
        self.assertEqual(result["sha256"], file_hash(ref))
        self.cli("release", "footprint", key, "--out", ref, project=prior.root, status=4)
        self.cli("release", "footprint", key, "--out", self.root / "invalid.json", project=prior.root, status=2)
        blocked, allowed = self.root / "blocked.json", self.root / "allowed.json"
        self.cli("dataset", "plan", "--task", "stream", "--reference", ref, "--out", blocked, status=5)
        error = self.cli("dataset", "check", blocked, status=5)["error"]["details"]
        self.assertEqual(error["references"], [dict(path=str(ref), labels=0, release=key, exposed_assets=2,
                                                    sha256=result["sha256"], snapshot_sha256=result["snapshot_sha256"])])
        self.assertEqual(error["comparison"]["matched"], 1)
        rows = error["evidence"]["items"]
        self.assertEqual({r["record"]["asset"] for r in rows}, {first, second})
        self.assertEqual([s["id"] for r in rows for s in r["same_file"]], [a])
        self.assertTrue(all(r["reason"] == "assignment_diff" for r in rows))
        self.cli("dataset", "plan", "--from-plan", blocked, "--align", "--out", allowed)
        self.assertEqual(self.cli("dataset", "check", allowed, "--include-matches")["result"]["evidence"]["total"], 2)
        original = ref.read_bytes()
        later = freeze(prior, "추가", plan(prior, STREAM))
        alternate = self.root / "later.vrref"
        footprint.save(prior, later, alternate)
        ref.write_bytes(alternate.read_bytes())
        self.cli("dataset", "freeze", allowed, "--name", "재사용", "--apply", status=4)
        self.assertFalse(versions(self.p))
        ref.write_bytes(original)
        final = self.cli("dataset", "freeze", allowed, "--name", "고정", "--apply")["result"]["id"]
        self.assertEqual(snapshot(self.p, final)["exposure"], {a: "test"})
        self.assertFalse(self.p.rows("SELECT * FROM annotations"))
        self.cli("dataset", "freeze", allowed, "--name", "재사용", "--apply", status=4)
