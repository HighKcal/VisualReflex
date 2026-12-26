"""Whole-video leakage checks on small counterexamples and larger synthetic projects."""
from collections import Counter
import hashlib
from itertools import permutations, product
import json
from random import Random
import unittest
import unicodedata

from visualreflex.split import SPLITS, SplitGraph


def asset(name, kind="original", **other):
    row = dict(id=name, sha256=hashlib.sha256(name.encode()).hexdigest(),
               kind=kind, frames=30, session="")
    return row | other


def edge(child, parent, role="source", start=0, stop=1):
    return dict(child=child, parent=parent, role=role, start=start, stop=stop)


class SplitGraphTests(unittest.TestCase):
    def test_imported_sibling_cannot_erase_a_previous_group_or_its_descendants(self):
        items = [asset(x) for x in "abcdef"]
        a = SplitGraph(items, [], [], []).groups["a"]
        ab = SplitGraph(items, [], [], [("a", "b")]).groups["b"]
        abc = SplitGraph(items, [], [], [("a", "b"), ("a", "c")]).groups["c"]
        for order in permutations([("b", a), ("c", ab), ("d", a), ("e", abc)]):
            g = SplitGraph(items, [], [], [], imported=order)
            self.assertEqual(len({g.groups[k] for k in "abcde"}), 1)
            self.assertNotEqual(g.groups["a"], g.groups["f"])
            self.assertTrue(g.audit(dict.fromkeys("abcdef", "train"), locked={"a": "train", "c": "test"}))
        # An opaque source identifier with no link to a or b is not evidence for ab.
        g = SplitGraph(items, [], [], [], imported=[("b", "1"*64), ("d", a), ("c", ab)])
        self.assertEqual(len(set(g.groups.values())), 5)

    def test_partial_imports_bind_local_components_to_a_fixed_point(self):
        items = [asset(x) for x in "abcd"]
        a = SplitGraph(items, [], [], []).groups["a"]
        ab = SplitGraph(items, [], [], [("a", "b")]).groups["b"]
        abc = SplitGraph(items, [], [], [("a", "b"), ("a", "c")]).groups["b"]
        edges = [("d", abc), ("c", ab), ("b", a)]
        for imported in (edges, reversed(edges)):
            graph = SplitGraph(items, [], [], [], imported=imported)
            self.assertEqual(len(set(graph.groups.values())), 1)
            self.assertEqual(set(graph.assign(locked={"b": "test"}).values()), {"test"})
            self.assertTrue(graph.audit(dict(a="train", b="train", c="train", d="val")))
            self.assertIn(("c", abc), graph.resolved)
        # An unrelated video stays independent even with a similar-looking alias.
        single = SplitGraph(items, [], [], [("a", "c")], imported=[("b", a), ("d", "1"*64)])
        self.assertEqual(single.groups["c"], single.groups["b"])
        self.assertNotEqual(single.groups["c"], single.groups["d"])

    def test_distinct_local_group_can_be_an_imported_anchor_before_merges(self):
        items = [asset(x) for x in "abcde"]
        graph = SplitGraph(items, [], [], [("a", "b")])
        incoming = [("c", graph.groups["a"]), ("d", graph.groups["c"])]
        result = SplitGraph(items, [], [], [("a", "b")], imported=incoming)
        self.assertEqual({result.groups[a] for a in "abcd"}, {result.groups["a"]})
        self.assertNotEqual(result.groups["a"], result.groups["e"])

    def test_multiple_parents_bridge_fixed_training_and_evaluation(self):
        assets = [asset("front"), asset("side", role="reference", archived=1),
                  asset("mirror", "view"), asset("background")]
        parents = [edge("mirror", "front", stop=30)]
        events = [("front", "E17"), ("side", "E17")]
        frozen = {"side": "test", "background": "train"}
        before = SplitGraph(assets, parents, events, [])
        saved = before.assign(locked=frozen)
        self.assertEqual(saved["mirror"], "test")
        assets += [asset("mix", "composite", archived=1), asset("slow", "retimed")]
        parents += [edge("mix", "mirror"), edge("mix", "background", "plate"), edge("slow", "mix")]
        after = SplitGraph(assets, parents, events, [])
        self.assertEqual(len(set(after.groups.values())), 1)
        self.assertIn("빈 배경", " ".join(after.reasons("side")))
        with self.assertRaisesRegex(ValueError, "고정 분할.*충돌"):
            after.assign(locked=saved, included={"front", "slow"})
        self.assertTrue(after.audit(after.assign(), locked=frozen))
        self.assertEqual(set(after.assign(locked={"background": "test"}).values()), {"test"})

    def test_same_bytes_events_sessions_and_links_are_transitive(self):
        nfd = unicodedata.normalize("NFD", "던지기")
        items = [asset("a"), asset("b", sha256=asset("a")["sha256"].upper()),
                 asset("c", session="오전-A"), asset("d", session=" 오전-a "),
                 asset("e", session="  "), asset("f")]
        events = [("b", f" {nfd}1B "), ("c", "던지기1b"), ("b", "던지기1b")]
        links = [("d", "e"), ("e", "d")]
        graph = SplitGraph(items, [], iter(events), iter(links))
        self.assertEqual(len({graph.groups[a] for a in "abcde"}), 1)
        self.assertNotEqual(graph.groups["a"], graph.groups["f"])
        reasons = " ".join(graph.reasons("e"))
        for term in ("지문", "사건", "세션", "명시 연결"):
            self.assertIn(term, reasons)
        separate = SplitGraph(items, [], events, links, group_sessions=False)
        self.assertNotEqual(separate.groups["c"], separate.groups["d"])
        self.assertEqual(separate.groups["a"], separate.groups["c"])
        self.assertEqual(separate.groups["d"], separate.groups["e"])
        self.assertEqual(len(set(separate.groups.values())), 3)

    def test_disjoint_ranges_of_one_file_still_stay_together(self):
        items = [asset("a"), asset("head", "view"), asset("tail", "view")]
        parents = [edge("head", "a", start=0, stop=3), edge("tail", "a", start=27, stop=30)]
        graph = SplitGraph(items, parents, [], [])
        self.assertEqual(len(set(graph.groups.values())), 1)
        self.assertEqual(graph.assign(locked={"tail": "val"})["head"], "val")

    def test_different_roles_can_use_the_same_file_and_recipe_must_agree(self):
        a, b, clip = asset("a"), asset("b"), asset("clip", "composite")
        role = edge("clip", "a", "plate", 29, 30)
        recipe = {"parents": {"source": a["sha256"], "plate": a["sha256"]},
                  "edit": {"motion": {"plate": ["a", 29]}}}
        for raw in (recipe, json.dumps(recipe)):
            items = [a, b, dict(clip, recipe=raw)]
            graph = SplitGraph(items, [edge("clip", "a"), role], [], [])
            self.assertEqual(graph.groups["a"], graph.groups["clip"])
            for extra in ([], [dict(role, parent="b")], [dict(role, start=28)]):
                with self.subTest(extra=extra), self.assertRaises(ValueError):
                    SplitGraph(items, [edge("clip", "a"), *extra], [], [])
        # Removing the plate digest as well must not hide the declared motion source.
        del recipe["parents"]["plate"]
        with self.assertRaisesRegex(ValueError, "배경"):
            SplitGraph([a, dict(clip, recipe=recipe)], [edge("clip", "a")], [], [])

    def test_invalid_provenance_is_rejected(self):
        a, b, c = asset("a"), asset("b", "view"), asset("c", "composite")
        valid = edge("b", "a")
        for parents in ([], [edge("b", "unknown")], [edge("unknown", "a")],
                        [valid, edge("a", "b")], [valid, valid], [dict(valid, role="mask")],
                        [dict(valid, role="plate")], [dict(valid, start=True)],
                        [dict(valid, stop=30.0)], [dict(valid, start=-1)],
                        [dict(valid, stop=0)], [dict(valid, stop=31)], [{}]):
            with self.subTest(parents=parents), self.assertRaises(ValueError):
                SplitGraph([a, b], parents, [], [])
        for parents in ([edge("b", "b"), edge("c", "a")],
                        [edge("b", "c"), edge("c", "a"), edge("c", "b", "plate")]):
            with self.assertRaisesRegex(ValueError, "순환"):
                SplitGraph([a, b, c], parents, [], [])
        for items in ([a, a], [asset("")], [dict(a, sha256="invalid")], [dict(a, frames=True)],
                      [dict(a, kind="other")], [dict(a, frames=0)], [dict(a, recipe={})]):
            with self.subTest(items=items), self.assertRaises(ValueError):
                SplitGraph(items, [], [], [])
        for events, links in (([("missing", "e")], []), ([("a", "  ")], []), ([("a",)], []),
                              ([], [("a", "missing")]), ([], ["ab"]), (None, [])):
            with self.subTest(events=events, links=links), self.assertRaises(ValueError):
                SplitGraph([a], [], events, links)

    def test_no_recursive_depth_limit(self):
        items = [asset("0")] + [asset(str(i), "view") for i in range(1, 3001)]
        edges = [edge(str(i), str(i-1)) for i in range(1, 3001)]
        graph = SplitGraph(items, edges, [], [])
        self.assertEqual(len(set(graph.groups.values())), 1)
        self.assertEqual(graph.assign(locked={"0": "val"})["3000"], "val")


class AssignmentTests(unittest.TestCase):
    def test_count_included_videos_and_keep_every_id(self):
        inputs = [asset(f"in{i}") for i in range(100)]
        refs = [asset(f"ref{i}", role="reference", archived=1) for i in range(35)]
        selected = {r["id"] for r in inputs}
        graph = SplitGraph(inputs + refs, [], [], [("ref0", "ref1")])
        result = graph.assign(included=selected, locked={"ref0": "test"})
        self.assertEqual(len(result), 135)
        self.assertEqual(result["ref1"], "test")
        self.assertEqual(Counter(result[a] for a in selected), {"train": 70, "val": 15, "test": 15})
        self.assertEqual({a: result[a] for a in selected}, SplitGraph(inputs, [], [], []).assign())
        self.assertEqual(graph.audit(result, locked={"ref0": "test"}), [])
        self.assertEqual(len(graph.assign(included=set())), 135)
        self.assertEqual(SplitGraph([], [], [], []).assign(), {})

    def test_zero_ratio_locks_and_exhausted_input_groups(self):
        graph = SplitGraph([asset(str(i)) for i in range(13)], [], [], [])
        for n in range(1, 14):
            selected = {str(i) for i in range(n)}
            result = graph.assign(ratios=(100, 1, 1), included=selected)
            self.assertEqual(len({result[a] for a in selected}), min(n, 3))
        result = graph.assign(ratios=(1, 0, 0), locked={"2": "test"})
        self.assertEqual(Counter(result.values()), {"train": 12, "test": 1})
        locked = {str(i): "train" for i in range(12)}
        self.assertEqual(len(set(graph.assign(locked=locked).values())), 2)

    def test_reproducible_and_independent_of_row_order_and_local_ids(self):
        rng = Random(721)
        items = [asset(str(i)) for i in range(64)] + [asset("cut", "view")]
        parents = [edge("cut", "0")]
        events = [(str(i), f"event-{i//3}") for i in range(30)]
        links = [("11", "52"), ("13", "23"), ("23", "40")]
        baseline = SplitGraph(items, parents, events, links)
        assignment = baseline.assign(seed=812)
        self.assertNotEqual(assignment, baseline.assign(seed=813))
        for _ in range(12):
            for rows in [items, parents, events, links]:
                rng.shuffle(rows)
            graph = SplitGraph(iter(items), iter(parents), iter(events), iter(links))
            self.assertEqual(graph.groups, baseline.groups)
            self.assertEqual(graph.assign(seed=812), assignment)
            self.assertEqual(graph.reasons("11"), baseline.reasons("11"))
        new_items = [dict(row, id="new" + row["id"]) for row in items]
        new_graph = SplitGraph(new_items, [edge("newcut", "new0")],
                               [("new"+a, e) for a, e in events],
                               [("new"+a, "new"+b) for a, b in links])
        self.assertEqual(new_graph.groups, {"new"+k: v for k, v in baseline.groups.items()})
        self.assertEqual(new_graph.assign(seed=812), {"new"+k: v for k, v in assignment.items()})

    def test_small_projects_against_independent_enumeration(self):
        sizes = (2, 2, 2, 3, 3)
        assets = [asset(f"{i}-{j}", session=str(i)) for i, n in enumerate(sizes) for j in range(n)]
        graph = SplitGraph(assets, [], [], [])
        for ratios in [(50, 25, 25), (70, 15, 15), (1, 1, 1), (3, 0, 2)]:
            for fixed in [None, "val", "test"]:
                with self.subTest(ratios=ratios, fixed=fixed):
                    allowed = [s for s, r in zip(SPLITS, ratios) if r]
                    choices = [allowed] * len(sizes)
                    if fixed:
                        choices[0] = [fixed]
                    lock = {"0-0": fixed} if fixed else None

                    def score(parts):
                        counts = [sum(w for w, p in zip(sizes, parts) if p == s) for s in SPLITS]
                        empty = sum(1 for r, n in zip(ratios, counts) if r and not n)
                        error = sum((n*sum(ratios)-r*sum(sizes))**2 for n, r in zip(counts, ratios))
                        return empty, error

                    result = graph.assign(ratios=ratios, locked=lock)
                    self.assertEqual(graph.audit(result, locked=lock), [])
                    got = [result[f"{i}-0"] for i in range(len(sizes))]
                    self.assertEqual(score(got), min(score(parts) for parts in product(*choices)))

    def test_repeated_weights_allow_exact_counts_beyond_eight_groups(self):
        # Either greedy rule alone misses the feasible (18, 9, 9) distribution.
        sizes = (1, 1, 1, 3, 5, 5, 6, 7, 7)
        assets = [asset(f"{i}-{j}", session=str(i)) for i, n in enumerate(sizes) for j in range(n)]
        graph = SplitGraph(assets, [], [], [])
        result = graph.assign(ratios=(50, 25, 25))
        self.assertEqual(Counter(result.values()), {"train": 18, "val": 9, "test": 9})
        self.assertEqual(graph.audit(result), [])

    def test_irreversible_overshoots_do_not_exhaust_the_search_budget(self):
        sizes = (5, 5, 5, 6, 9, 10, 11, 12, 13)
        rows = [asset(f"{i}-{j}", session=str(i)) for i, n in enumerate(sizes) for j in range(n)]
        graph = SplitGraph(rows, [], [], [])
        for locks in ({}, {"3-1": "val", "4-0": "test"}):
            assigned = graph.assign(ratios=(50, 25, 25), locked=locks)
            self.assertEqual(Counter(assigned.values()), {"train": 38, "val": 19, "test": 19})
            self.assertEqual(graph.audit(assigned, locked=locks), [])
            for i, size in enumerate(sizes):
                self.assertEqual(len({assigned[f"{i}-{j}"] for j in range(size)}), 1)

    def test_large_group_exchanges_and_one_way_moves_preserve_coverage(self):
        for sizes, target in (
                ([1] + [2]*9 + [3]*23, (44, 22, 22)),
                ([1] + [5]*17 + [6]*15, (88, 44, 44)),
                ([1]*4 + [6]*14 + [8]*15, (104, 52, 52))):
            rows = [asset(f"{i}-{j}", session=str(i)) for i, n in enumerate(sizes) for j in range(n)]
            graph = SplitGraph(rows, [], [], [])
            assigned = graph.assign(ratios=(2, 1, 1))
            self.assertEqual(Counter(assigned.values()), dict(zip(SPLITS, target)))
            self.assertEqual(graph.audit(assigned), [])
            self.assertEqual(assigned, SplitGraph(rows[::-1], [], [], []).assign(ratios=(2, 1, 1)))

    def test_large_groups_against_known_components_and_coverage_bound(self):
        rng = Random(91)
        for seed in range(25):
            rows, links, locked, include = [], [], {}, set()
            groups = []
            ratios = rng.choice([(70, 15, 15), (1, 0, 2), (500, 1, 1)])
            positive = {s for s, r in zip(SPLITS, ratios) if r}
            filled, free = set(), 0
            for k in range(80):
                ids = [f"{k}-{i}" for i in range(rng.randint(1, 7))]
                groups.append(ids)
                rows.extend(asset(a) for a in ids)
                links.extend(zip(ids, ids[1:]))
                selected = rng.sample(ids, rng.randrange(len(ids)+1))
                include.update(selected)
                if rng.random() < .25:
                    locked[ids[-1]] = rng.choice(SPLITS)
                    if selected:
                        filled.add(locked[ids[-1]])
                elif selected:
                    free += 1
            graph = SplitGraph(rows, [], [], links)
            result = graph.assign(ratios=ratios, seed=seed, included=include, locked=locked)
            self.assertEqual(len(set(graph.groups.values())), len(groups))
            for ids in groups:
                self.assertEqual(len({result[a] for a in ids}), 1)
            self.assertTrue(locked.items() <= result.items())
            actual = {result[a] for a in include} & positive
            self.assertEqual(len(actual), min(len(positive), free + len(positive & filled)))
            self.assertEqual(graph.audit(result, locked=locked), [])

    def test_malformed_parameters_and_audit_failures(self):
        graph = SplitGraph([asset(k) for k in "abcd"], [], [], [("a", "b")])
        for kwargs in [dict(ratios=ratio) for ratio in
                       [(1, 2), (1, -1, 1), (0, 0, 0), (True, 1, 1), (1, .5, .5)]] + [
                           dict(seed=1.2), dict(included={"absent"}), dict(included=[]),
                           dict(locked={"absent": "val"}), dict(locked={"a": "wrong"}),
                           dict(locked={"a": "train", "b": "test"})]:
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                graph.assign(**kwargs)
        with self.assertRaises(ValueError):
            graph.reasons("missing")
        bad = {"a": "train", "b": "val", "c": None, "absent": "test"}
        text = " ".join(graph.audit(bad, locked={"b": "train"}))
        for term in ("누락", "등록되지 않은", "잘못", "충돌", "고정 분할"):
            self.assertIn(term, text)
        self.assertTrue(graph.audit(None))
        self.assertTrue(graph.audit(graph.assign(), locked={"absent": "test"}))
