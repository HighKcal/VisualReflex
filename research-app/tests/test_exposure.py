"""Local cross-project checks never permit moving a previously exposed group."""
from dataclasses import replace
from itertools import permutations
import json

from test_releases import Workspace
from visualreflex.dataset import plan
from visualreflex.duplicates import save_decision
from visualreflex.exchange import event_rows, export_research, write_events
from visualreflex.exposure import inspect_references, read_reference
from visualreflex.media import Cancelled
from visualreflex.releases import _inputs, _selection, freeze, snapshot, versions
from visualreflex.split import group_id


class ExposureTests(Workspace):
    def table(self, row, name="사건표.csv"):
        path = self.root / name
        write_events(path, [row])
        return read_reference(path)

    def rows(self, preview):
        with self.p.db() as db:
            data = dict(format="visualreflex.local/2", id="1"*32, **_inputs(db), **_selection(preview))
        return {row["asset"]: row for row in event_rows(data)}

    def test_two_partial_tables_require_a_second_join_before_freeze(self):
        a, b, c, d = [self.original(i) for i in range(4)]
        for i, asset in enumerate((a, b, c, d)):
            self.approved(asset, f"촬영{i}")
        preview = plan(self.p, assignment={a: "train", b: "train", c: "test", d: "train"})
        rows = self.rows(preview)
        group_a = preview.graph.groups[a]
        group_ab = group_id([rows[a]["sha256"], rows[b]["sha256"]])
        first = self.table(dict(rows[b], group="a"*64, source_groups=[group_a]))
        second = self.table(dict(rows[c], group="b"*64, source_groups=[group_ab]), "후속.jsonl")
        independent = self.table(rows[d], "다른.csv")
        for refs in ([first, second, independent], [independent, second, first]):
            report = inspect_references(self.p, preview, refs)
            self.assertEqual(report.matched, 4)
            self.assertEqual(len(report.conflicts), 1)
            self.assertTrue(report.blocked)
            self.assertNotIn("촬영3", report.conflicts[0])
            with self.assertRaisesRegex(ValueError, "충돌"):
                freeze(self.p, "연쇄 누수", preview, references=refs)
        self.assertFalse(versions(self.p))
        self.assertFalse(self.p.rows("SELECT * FROM import_groups"))
        self.assertFalse(inspect_references(self.p, preview, [first, independent]).blocked)
        self.assertEqual(len(set(plan(self.p).graph.groups.values())), 4)
        sibling = self.table(dict(rows[d], group="d"*64, source_groups=[group_a]), "다른 분기.csv")
        for refs in permutations([first, second, sibling]):
            report = inspect_references(self.p, preview, refs)
            self.assertEqual(report.matched, 4)
            self.assertEqual(len(report.conflicts), 1)
            self.assertTrue(report.blocked)
            with self.assertRaisesRegex(ValueError, "충돌"):
                freeze(self.p, "분기 누수", preview, references=refs)
        self.assertFalse(versions(self.p))
        self.assertFalse(self.p.rows("SELECT * FROM import_groups"))

    def test_descriptor_and_table_crosscheck_before_and_during_freeze(self):
        a = self.original(0)
        self.approved(a, "1")
        v = freeze(self.p, "로컬", plan(self.p))
        folder = self.root / "입력"
        export_research(self.p, v, folder)
        path = folder / "events.jsonl"
        refs = [read_reference(folder / name) for name in ("dataset.json", "events.jsonl", "events.csv")]
        self.assertEqual(refs[0].sha256, refs[1].sha256)
        view = plan(self.p)
        cmp = inspect_references(self.p, view, refs)
        self.assertEqual((cmp.matched, cmp.conflicts, cmp.changes), (1, (), {}))
        self.assertEqual(cmp.align(view), view.assignment)
        original = path.read_bytes()
        path.write_bytes(original + b"\n")
        stale = inspect_references(self.p, view, refs)
        self.assertTrue(stale.blocked and stale.stale)
        with self.assertRaisesRegex(ValueError, "변경"):
            stale.align(view)
        with self.assertRaisesRegex(ValueError, "지문"):
            read_reference(folder / "dataset.json")
        with self.assertRaisesRegex(ValueError, "사건표"):
            freeze(self.p, "변경", view, references=refs[1:])
        path.write_bytes(original)

        def alter(phase, i, n):
            if phase == "판본 고정" and i == n:
                path.write_bytes(original + b"\n")

        with self.assertRaisesRegex(ValueError, "바뀌"):
            freeze(self.p, "검증 중 변경", view, alter, references=refs)
        self.assertEqual(len(versions(self.p)), 1)
        path.write_bytes(original)
        release = freeze(self.p, "일치", view, references=refs)
        self.assertNotIn(str(folder), json.dumps(snapshot(self.p, release), ensure_ascii=False))

    def test_imported_rows_bridge_a_partial_group_before_an_external_branch(self):
        b, c = self.original(1), self.original(2)
        self.approved(b, "B")
        self.approved(c, "C")
        rows = self.rows(plan(self.p))
        a, d = "a"*64, "d"*64
        with self.p.db(True) as db:
            db.executemany("INSERT INTO import_groups VALUES(?,?)",
                           [(b, group_id([a])), (c, group_id([a, rows[b]["sha256"]]))])
        preview = plan(self.p, assignment={b: "test", c: "train"})
        self.assertNotEqual(preview.graph.groups[b], preview.graph.groups[c])
        # The only outside assertion is that A and D were used in test.
        items = []
        for sha in (a, d):
            row = dict(rows[b], id=sha[:32], asset=sha[-32:], sha256=sha, group=group_id([a, d]), split="test")
            row["data"] = dict(row["data"], event=sha[0])
            items.append(row)
        path = self.root / "external.csv"
        write_events(path, items)
        reference = read_reference(path)
        report = inspect_references(self.p, preview, [reference])
        self.assertEqual((report.matched, report.blocked), (2, True))
        self.assertEqual(report.align(preview), {b: "test", c: "test"})
        with self.assertRaisesRegex(ValueError, "배정 차이"):
            freeze(self.p, "누수", preview, references=[reference])
        self.assertFalse(versions(self.p))

    def test_event_history_distinct_ids_and_whole_group_alignment(self):
        a, b, c = (self.original(i) for i in range(3))
        initial = self.approved(a, "사건Aa")
        self.approved(b, "다른 이름")
        self.approved(c, "독립")
        save_decision(self.p, a, b, "together")
        replacement = self.book.save(a, replace(initial.label, event="수정됨"), "수정",
                                     annotation=initial.id, expected=initial.rev, reason="ID 변경")
        self.accept(replacement)
        preview = plan(self.p, assignment={a: "train", b: "train", c: "val"})
        # Construct another project's event row with no common file or UUID.
        row = self.rows(preview)[a]
        row.update(id="2"*32, asset="3"*32, group="a"*64, sha256="b"*64, split="test")
        row["data"]["event"] = "사건aA"
        other = self.table(row)
        check = inspect_references(self.p, preview, [other])
        self.assertEqual(check.matched, 1)
        self.assertEqual(len(check.changes), 1)
        with self.assertRaisesRegex(ValueError, "배정 차이"):
            freeze(self.p, "미해결", preview, references=[other])
        aligned = check.align(preview)
        self.assertEqual(aligned, {a: "test", b: "test", c: "val"})
        self.assertEqual(preview.assignment[a], "train")
        v = freeze(self.p, "맞춤", plan(self.p, assignment=aligned), references=[other])
        self.assertEqual(snapshot(self.p, v)["exposure"], aligned)
        self.assertEqual(len(self.book.latest()), 3)
        conflict = self.table(dict(row, split="val"), "다른.jsonl")
        after = plan(self.p)
        review = inspect_references(self.p, after, [conflict])
        self.assertTrue(review.conflicts)
        with self.assertRaisesRegex(ValueError, "충돌"):
            review.align(after)
        with self.assertRaisesRegex(ValueError, "충돌"):
            freeze(self.p, "잠금", after, references=[conflict])

    def test_inactive_assignment_is_advisory_until_used(self):
        a, b = self.original(0), self.original(1)
        self.approved(a, "선택")
        self.approved(b, "보류")
        row = self.rows(plan(self.p))[b]
        ref = self.table(dict(row, split="test"))
        self.p.update(b, rights="pending")
        assignment = {a: "train", b: "val"}
        preview = plan(self.p, assignment=assignment)
        cmp = inspect_references(self.p, preview, [ref])
        self.assertTrue(cmp.changes)
        self.assertEqual(cmp.inactive_changes, 1)
        self.assertFalse(cmp.blocked)
        release = freeze(self.p, "A만", preview, references=[ref])
        self.assertEqual(snapshot(self.p, release)["exposure"], {a: "train"})
        self.p.update(b, rights="allowed")
        self.assertTrue(inspect_references(self.p, plan(self.p, assignment=assignment), [ref]).blocked)

    def test_earlier_versions_of_different_projects_can_clash_even_without_a_local_match(self):
        a = self.original(0)
        self.approved(a, "로컬 사건")
        v = freeze(self.p, "1", plan(self.p))
        row = event_rows(snapshot(self.p, v))[0]
        row.update(id="3"*32, asset="4"*32, sha256="b"*64, group="c"*64)
        row["data"]["event"] = "외부-A"
        first = self.table(row)
        row.update(id="5"*32, asset="6"*32, sha256="d"*64, group="e"*64, split="test",
                   source_groups=["c"*64])
        row["data"]["event"] = "외부-B"
        second = self.table(row, "두번째.jsonl")
        report = inspect_references(self.p, plan(self.p), [first, second])
        self.assertEqual(report.matched, 0)
        self.assertIn("묶음", report.conflicts[0])
        def cancel(*_):
            raise Cancelled()

        with self.assertRaises(Cancelled):
            read_reference(first.path, cancel)
