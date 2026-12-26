"""Deterministic whole-video partitions. No media access, database or GUI dependencies."""
from __future__ import annotations

from collections import Counter, defaultdict, deque
from graphlib import CycleError, TopologicalSorter
import hashlib
from itertools import combinations
import json
from math import isqrt
import re
import unicodedata


SPLITS = ("train", "val", "test")


def _key(value):
    # Match the event ID convention in labels.py without importing the media stack.
    if not isinstance(value, str):
        raise ValueError("사건·촬영 세션 ID는 문자열이어야 합니다.")
    return unicodedata.normalize("NFC", value.strip()).casefold()


def _known(asset, catalog):
    if not isinstance(asset, str) or asset not in catalog:
        raise ValueError(f"등록되지 않은 영상 ID입니다. {asset!r}")
    return asset


def _items(items, kind):
    if isinstance(items, (str, bytes, dict)):
        raise ValueError(f"{kind} 기록은 목록으로 지정하세요.")
    try:
        return iter(items)
    except TypeError as exc:
        raise ValueError(f"{kind} 기록은 목록으로 지정하세요.") from exc


def _pairs(items, kind):
    for item in _items(items, kind):
        if not isinstance(item, (tuple, list)) or len(item) != 2:
            raise ValueError(f"{kind} 기록에 두 항목이 필요합니다.")
        yield item


def group_id(digests):
    """Identity of a set of files, stable under renaming and local ID changes."""
    return hashlib.sha256("".join(sorted(set(digests))).encode("ascii")).hexdigest()


def cited_groups(components, claims):
    """Retain connections carried by a record before sibling records are combined.

    If B and D both cite A, linking B to A can establish a source AB named
    by C. The final component ABD no longer has that name. Propagate only
    memberships established by files in a documented unit and a direct
    citation. An unknown identifier supplies no files.
    """
    waiting = defaultdict(set)
    units = set()
    for files, aliases in claims:
        unit = frozenset(files)
        units.add(unit)
        for key in aliases:
            waiting[key].add(unit)
    known = set()
    pending = deque()

    def record(files):
        key = group_id(files)
        if key in waiting and key not in known:
            known.add(key)
            pending.append((key, files))

    for files in components:
        record(frozenset(files))
    for files in units:
        record(files)
    while pending:
        key, files = pending.popleft()
        yield key, files
        for added in waiting[key]:
            if not added <= files:
                record(files | added)
                # A group-level reference may cover an imported member and
                # its siblings. Also recover a cited name formed before the
                # siblings were added. Only expand aliases actually resolved.
                if len(added) > 1:
                    for sha in added - files:
                        record(files | {sha})


def connected_components(nodes, neighbors):
    """Walk linked identities without recursing down long chains of edits."""
    seen = set()
    for seed in sorted(nodes):
        if seed in seen:
            continue
        stack, members = [seed], {seed}
        while stack:
            for other in neighbors.get(stack.pop(), ()):
                if other not in members:
                    members.add(other)
                    stack.append(other)
        seen.update(members)
        yield members


def _components(digests, neighbors):
    for members in connected_components(digests, neighbors):
        yield group_id(digests[a] for a in members), members


def _check_recipe(asset, recipe, parents, digests):
    """A missing plate edge must not hide the source of a composite."""
    if isinstance(recipe, str):
        try:
            recipe = json.loads(recipe)
        except ValueError as exc:
            raise ValueError(f"{asset}의 편집 기록이 올바른 JSON이 아닙니다.") from exc
    if not isinstance(recipe, dict) or not isinstance(recipe.get("edit"), dict):
        raise ValueError(f"{asset}의 편집 기록 형식이 잘못되었습니다.")
    checks = recipe.get("parents")
    if (not isinstance(checks, dict) or checks.keys() != parents.keys()
            or any(not isinstance(checks[r], str) or checks[r].lower() != digests[p["parent"]]
                   for r, p in parents.items())):
        raise ValueError(f"{asset}의 편집 기록과 부모 역할·지문이 다릅니다.")
    motion = recipe["edit"].get("motion")
    if motion is not None and not isinstance(motion, dict):
        raise ValueError(f"{asset}의 물체 편집 기록 형식이 잘못되었습니다.")
    plate = motion.get("plate") if motion else None
    edge = parents.get("plate")
    if plate is not None or edge:
        if (not edge or not isinstance(plate, (list, tuple)) or len(plate) != 2
                or type(plate[1]) is not int or plate[0] != edge["parent"]
                or plate[1] != edge["start"] or edge["stop"] != plate[1] + 1):
            raise ValueError(f"{asset}의 빈 배경 출처 또는 사용 구간이 다릅니다.")


def _greedy(sizes, targets, initial, tight):
    """Pick the largest deficit or the smallest deficit that fits the next group."""
    gaps = initial.copy()
    picks = []
    for i, weight in enumerate(sizes):
        empty = [s for s in gaps if gaps[s] == targets[s]]
        options = empty if len(sizes) - i <= len(empty) else gaps
        fits = [s for s in options if gaps[s] >= weight] if tight else []
        split = min(fits, key=gaps.get) if fits else max(options, key=gaps.get)
        picks.append(split)
        gaps[split] -= weight
    return picks


def _exact_candidates(sizes, limits):
    """Keep the first path to each attainable count tuple, up to 10,500 transitions."""
    states = {(0,) * len(limits): ()}
    budget = 3500  # 1 + 3 + ... + 3**7 = 3280, so eight groups always fit.
    for weight in sizes:
        budget -= len(states)
        if budget < 0:
            return None
        following = {}
        for counts, picks in states.items():
            for i, split in enumerate(limits):
                if counts[i] + weight > limits[split]:
                    continue
                updated = list(counts)
                updated[i] += weight
                following.setdefault(tuple(updated), picks + (split,))
        states = following
    return states.values()


def _rebalance(picks, sizes, targets, initial):
    """Improve a large assignment by moving or exchanging unlocked whole groups."""
    gaps = initial.copy()
    for split, weight in zip(picks, sizes):
        gaps[split] -= weight
    # One representative per size and split suffices. Zero represents a
    # one-way move. Pairing distinct sizes avoids pairing every video.
    for _ in range(len(targets) - 1):
        slots = {(s, 0): None for s in targets}
        for i, pair in enumerate(zip(picks, sizes)):
            slots.setdefault(pair, i)
        best, change = 0, None
        for ((a, x), i), ((b, y), j) in combinations(slots.items(), 2):
            shift = x - y
            if a == b or not shift:
                continue
            left, right = gaps[a] + shift, gaps[b] - shift
            if left == targets[a] or right == targets[b]:
                continue  # Do not empty a split to improve the ratio.
            gain = gaps[a]**2 + gaps[b]**2 - left**2 - right**2
            if gain > best:
                best, change = gain, (i, j, a, b, left, right)
        if change is None:
            break
        i, j, a, b, left, right = change
        gaps[a], gaps[b] = left, right
        if i is not None:
            picks[i] = b
        if j is not None:
            picks[j] = a
    return picks


def _allocate(order, weights, fixed, ratios):
    if not order:
        return {}
    total, scale = sum(weights.values()), sum(ratios)
    targets = {s: total * r for s, r in zip(SPLITS, ratios) if r}
    if len(targets) == 1:
        return dict.fromkeys(order, next(iter(targets)))
    initial = targets.copy()
    for group, split in fixed.items():
        if split in initial:
            initial[split] -= scale * weights[group]
    sizes = [scale * weights[group] for group in order]

    def score(picks):
        gaps = initial.copy()
        for split, weight in zip(picks, sizes):
            gaps[split] -= weight
        # Cover as many positive splits as possible before optimizing ratios.
        return sum(gaps[s] == targets[s] for s in gaps), sum(v * v for v in gaps.values())

    modes = (False, True) if sizes[0] != sizes[-1] else (False,)
    best = min((_greedy(sizes, targets, initial, tight) for tight in modes), key=score)
    if len(order) <= 32:
        # Greedy reserves enough groups to maximize nonempty splits. To match or
        # beat it, no single split may overshoot by more than sqrt(total error).
        # Adding more positive groups can never correct such an overshoot.
        margin = isqrt(score(best)[1])
        candidates = _exact_candidates(sizes, {s: gap + margin for s, gap in initial.items()})
        if candidates is not None:
            return dict(zip(order, min(candidates, key=score), strict=True))
    if sizes[0] != sizes[-1]:
        best = _rebalance(best, sizes, targets, initial)
    return dict(zip(order, best, strict=True))


class SplitGraph:
    """Validate directed provenance first. Then connect all shared sources undirectionally."""

    def __init__(self, assets, parents, events, links, *, group_sessions=True, imported=(),
                 historical=(), legacy_imports=False):
        if type(group_sessions) is not bool:
            raise ValueError("촬영 세션 묶음 여부를 확인하세요.")
        catalog, digests = {}, {}
        for item in _items(assets, "영상"):
            if not isinstance(item, dict):
                raise ValueError("영상 목록의 형식이 잘못되었습니다.")
            asset, sha = item.get("id"), item.get("sha256")
            if not isinstance(asset, str) or not asset.strip() or asset in catalog:
                raise ValueError(f"영상 ID가 비었거나 중복됩니다. {asset!r}")
            if not isinstance(sha, str) or not re.fullmatch("[a-fA-F0-9]{64}", sha):
                raise ValueError(f"{asset}의 SHA-256 지문이 잘못되었습니다.")
            if type(item.get("frames")) is not int or item["frames"] <= 0:
                raise ValueError(f"{asset}의 장수가 잘못되었습니다.")
            if item.get("kind") not in ("original", "view", "retimed", "composite"):
                raise ValueError(f"{asset}의 영상 종류를 확인하세요.")
            catalog[asset] = item
            digests[asset] = sha.lower()

        lineage = defaultdict(dict)
        for p in _items(parents, "부모"):
            if not isinstance(p, dict):
                raise ValueError("부모 영상 기록의 형식이 잘못되었습니다.")
            child, parent = _known(p.get("child"), catalog), _known(p.get("parent"), catalog)
            role, start, stop = p.get("role"), p.get("start"), p.get("stop")
            if role not in ("source", "plate") or role in lineage[child]:
                raise ValueError(f"{child}의 부모 역할이 중복되거나 잘못되었습니다. {role!r}")
            if (type(start) is not int or type(stop) is not int
                    or not 0 <= start < stop <= catalog[parent]["frames"]):
                raise ValueError(f"{child}가 사용한 부모 영상 {parent}의 구간이 잘못되었습니다.")
            lineage[child][role] = p

        ancestry = TopologicalSorter()
        for asset, item in catalog.items():
            edges = lineage.get(asset, {})
            if item["kind"] == "original":
                if edges or item.get("recipe") is not None:
                    raise ValueError(f"원본 {asset}에 파생본의 부모 또는 편집 기록이 있습니다.")
            elif "source" not in edges:
                raise ValueError(f"파생 영상 {asset}의 기준 영상 출처가 없습니다.")
            elif item.get("recipe") is not None:
                _check_recipe(asset, item["recipe"], edges, digests)
            ancestry.add(asset, *(p["parent"] for p in edges.values()))
        try:
            ancestry.prepare()
        except CycleError as exc:
            raise ValueError("영상 부모 관계가 순환합니다. " + " → ".join(exc.args[1])) from exc

        neighbors = defaultdict(set)
        self._notes = defaultdict(set)

        def connect(a, b, note):
            neighbors[a].add(b)
            neighbors[b].add(a)
            self._notes[a].add(note)
            self._notes[b].add(note)

        # Each shared key only needs one representative, even for a long session.
        first = {}

        def share(asset, kind, key):
            other = first.setdefault((kind, key), asset)
            if other != asset:
                connect(asset, other, f"{kind} · {key}")

        for asset, item in catalog.items():
            share(asset, "동일 파일 지문", digests[asset])
            session = _key(item.get("session", ""))
            if group_sessions and session:
                share(asset, "같은 촬영 세션", session)
        for child, edges in lineage.items():
            for role, p in edges.items():
                kind = "기준 영상" if role == "source" else "빈 배경"
                connect(child, p["parent"], f"{kind} · {p['parent']} → {child}")
        for asset, event in _pairs(events, "사건"):
            _known(asset, catalog)
            key = _key(event)
            if not key:
                raise ValueError(f"{asset}의 사건 ID가 비어 있습니다.")
            share(asset, "같은 사건", key)
        for a, b in _pairs(links, "명시 연결"):
            _known(a, catalog)
            _known(b, catalog)
            if a != b:
                connect(a, b, f"명시 연결 · {min(a, b)} ↔ {max(a, b)}")
        incoming = set()
        for asset, key in _pairs(imported, "가져온 묶음"):
            _known(asset, catalog)
            if not isinstance(key, str) or not re.fullmatch("[0-9a-f]{64}", key):
                raise ValueError("가져온 분할 묶음의 지문이 잘못되었습니다.")
            incoming.add((asset, key))

        # A partial table can be the only imported row. Its group may refer
        # to a file already in the project, a local component, or an earlier
        # release of that component. Do not require a second imported row.
        wanted = {key for _, key in incoming} if not legacy_imports else set()
        self.resolved = set()
        if wanted:
            by_file, sources = defaultdict(set), defaultdict(set)
            for a, sha in digests.items():
                by_file[sha].add(a)
            for a, key in incoming:
                sources[a].add(key)
            components = [{sha} for sha in by_file]
            components.extend({digests[a] for a in group} for group in connected_components(digests, neighbors))
            claims = (({digests[a]}, keys) for a, keys in sources.items())
            for key, files in cited_groups(components, claims):
                self.resolved.update((a, key) for sha in files for a in by_file[sha])
            for a, key in historical:
                if key in wanted:
                    self.resolved.add((_known(a, catalog), key))
        for a, key in sorted(incoming | self.resolved):
            share(a, "가져온 묶음", key)

        # Joining A and B can expose a fingerprint for {A,B} cited by C.
        # Recompute only while at least one previously separate group joins.
        while True:
            components = list(_components(digests, neighbors))
            joined = False
            for key, members in components:
                if key not in wanted or first["가져온 묶음", key] in members:
                    continue
                for a in sorted(members):
                    self.resolved.add((a, key))
                    share(a, "가져온 묶음", key)
                joined = True
            if not joined:
                break
        self.resolved.difference_update(incoming)

        self.groups: dict[str, str] = {}
        self._summaries = {}
        for group, members in components:
            kinds = {s.split(" · ", 1)[0] for a in members for s in self._notes.get(a, ())}
            self._summaries[group] = (f"영상 {len(members):,}개 · " + ", ".join(sorted(kinds))
                                      if kinds else "독립 영상 1개")
            for asset in sorted(members):
                self.groups[asset] = group

    def reasons(self, asset) -> list[str]:
        """Show transitive relation types and this asset's immediate links."""
        group = self.groups[_known(asset, self.groups)]
        return [self._summaries[group], *sorted(self._notes.get(asset, ()))]

    def _choices(self, rows, *, partial):
        label = "고정 분할" if partial else "분할"
        if not isinstance(rows, dict):
            return {}, [f"{label} 배정은 영상 ID별 사전이어야 합니다."]
        choices, first = {}, {}
        issues = []
        for asset in rows:
            if asset not in self.groups:
                issues.append(f"{label}에 등록되지 않은 영상이 있습니다. {asset!r}")
        for asset, group in self.groups.items():
            if asset not in rows:
                if not partial:
                    issues.append(f"{asset}의 분할 배정이 누락됐습니다.")
                continue
            split = rows[asset]
            if split not in SPLITS:
                issues.append(f"{asset}의 {label} 값이 잘못되었습니다. {split!r}")
            elif group not in choices:
                choices[group], first[group] = split, asset
            elif split != choices[group]:
                issues.append(f"같은 묶음의 {label}이 충돌합니다. "
                              f"{first[group]} ({choices[group]}) ↔ {asset} ({split})")
        return choices, issues

    def assign(self, *, ratios=(70, 15, 15), seed=42, locked=None, included=None) -> dict[str, str]:
        """Keep all locks. Balance included video counts without separating a group."""
        if (not isinstance(ratios, (tuple, list)) or len(ratios) != 3
                or any(type(r) is not int or r < 0 for r in ratios) or not sum(ratios)):
            raise ValueError("학습·검증·시험 비중은 합이 양수인 0 이상의 정수 세 개여야 합니다.")
        if type(seed) is not int:
            raise ValueError("분할 시드는 정수여야 합니다.")
        if included is not None and not isinstance(included, (set, frozenset)):
            raise ValueError("사용할 입력은 영상 ID 집합으로 지정하세요.")
        selected = self.groups.keys() if included is None else included
        weights = Counter(self.groups[_known(a, self.groups)] for a in selected)
        choices, issues = self._choices({} if locked is None else locked, partial=True)
        if issues:
            raise ValueError("\n".join(issues))

        def order(group):
            tie = hashlib.sha256(f"{seed}:{group}".encode("ascii")).digest()
            return -weights[group], tie, group

        available = sorted(self._summaries.keys() - choices.keys(), key=order)
        # Allocate input-bearing groups first. Extra groups receive a split too,
        # but must never stand in for an independent evaluation input.
        inputs = [g for g in available if weights[g]]
        choices.update(_allocate(inputs, weights, choices, ratios))
        extras = [g for g in available if not weights[g]]
        if extras:
            choices.update(_allocate(extras, Counter(self._summaries.keys()), choices, ratios))
        return {asset: choices[group] for asset, group in self.groups.items()}

    def audit(self, assignment, *, locked=None) -> list[str]:
        """Report omissions, unknown IDs, invalid splits, leaks and moved locked groups."""
        _, issues = self._choices(assignment, partial=False)
        if locked is not None:
            _, errors = self._choices(locked, partial=True)
            issues.extend(errors)
            if isinstance(locked, dict) and isinstance(assignment, dict):
                for asset, split in locked.items():
                    if (asset in self.groups and split in SPLITS and asset in assignment
                            and assignment[asset] != split):
                        issues.append(f"{asset}의 고정 분할이 {split}에서 {assignment[asset]}로 바뀌었습니다.")
        return issues
