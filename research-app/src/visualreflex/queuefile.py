"""Portable edit settings. An edit list never carries rights or approvals."""
from __future__ import annotations

from dataclasses import replace
from hashlib import sha256
import json
from pathlib import Path

from .audit import identifier, require, same
from .edit import Recipe
from .exchange import _ledger_hash, _live_proofs
from .labels import _Context
from .media import EDIT_TAG, Index
from .project import Project, dumps, new_output, title, unpack
from .releases import parse_json

FORMAT = "visualreflex.queue/1"
DISPLAY = ("stream", "width", "height", "turns", "mirror", "sar")


def decode_entries(items, index: Index):
    """Shared with the per-asset workspace. Validate before appending anything."""
    require(isinstance(items, list), "생성 목록 형식을 확인하세요.")
    entries = []
    for name, data in items:
        recipe = Recipe.from_dict(data)
        recipe.plan(index.timeline)
        recipe.look.resolve(index.meta["width"], index.meta["height"])
        entries.append((title(name), recipe))
    return entries


def _plates(entries):
    return {identifier(r.motion.plate[0]) for _, r in entries if r.motion and r.motion.plate}


def _display(meta, samples):
    return {**{k: meta[k] for k in DISPLAY}, "time_base": meta["base"],
            "timeline_sha256": _ledger_hash(samples, meta)}


class _Inputs:
    """Use a single DB snapshot and memoized ancestors for the entire queue."""

    def __init__(self, db, source):
        self.source = source
        self.ctx = _Context(db)
        self.asset = self.ctx.assets[source]
        # Changes of role, case notes and sensor clocks require label review
        # but leave the pixels and their transformation history intact.
        self.proof = _live_proofs(self.ctx, edits_only=True)

    def plate(self, key):
        item = self.ctx.assets[key]
        meta = json.loads(item["meta"])
        samples, = self.ctx.db.execute("SELECT samples FROM frame_index WHERE asset=?", (key,)).fetchone()
        return {"sha256": item["sha256"], "self": key == self.source, "lineage": self.proof(key, None),
                **_display(meta, unpack(samples))}

    def describe(self, entries):
        return {"source": self.proof(self.source, None),
                "plates": {p: self.plate(p) for p in sorted(_plates(entries))}}

    def resolve(self, old, expected):
        """Never pick between two matching assets, even when both have the same pixels."""
        assets = self.ctx.assets
        require(isinstance(expected, dict), "빈 배경의 편집 계보를 확인하세요.")
        if old in assets:
            candidates = [old]
        elif expected.get("self") is True:
            candidates = [self.source]
        else:
            candidates = [a for a, row in assets.items()
                          if a != self.source and row["sha256"] == expected.get("sha256")]
        matches = [a for a in candidates if same(self.plate(a), expected)]
        require(matches, "빈 배경의 내용·표시 시각·편집 계보가 일치하지 않습니다. "
                         "원래 배경과 같은 영상을 프로젝트에 등록하세요.")
        require(len(matches) == 1, "같은 계보의 배경 후보가 여럿입니다. 원래 프로젝트나 보관본에서 목록을 여세요.")
        return matches[0]

    def bind(self, obj, entries, index):
        plates = _plates(entries)
        if "format" not in obj and "inputs" not in obj:
            require(self.asset["kind"] == "original" and index.meta.get("studio_tag") != EDIT_TAG
                    and not plates - {self.source},
                    "구형 목록으로는 입력 영상이나 별도 배경의 편집 계보를 확인할 수 없습니다. "
                    "원래 프로젝트에서 목록을 다시 저장하세요.")
            mapping = {p: p for p in plates}
        else:
            require(obj.get("format") == FORMAT, "지원하지 않는 편집 조건 목록 형식입니다.")
            inputs = obj.get("inputs")
            require(isinstance(inputs, dict) and inputs.get("source") == self.proof(self.source, None),
                    "입력 영상의 편집 계보가 저장된 목록과 다릅니다.")
            records = inputs.get("plates")
            require(isinstance(records, dict) and set(records) == plates, "빈 배경의 편집 계보 목록이 다릅니다.")
            mapping = {p: self.resolve(p, records[p]) for p in sorted(plates)}
            require(len(set(mapping.values())) == len(mapping), "서로 다른 빈 배경이 한 영상에 대응합니다.")
        result = []
        for name, recipe in entries:
            m = recipe.motion
            if m and m.plate:
                old, frame = m.plate
                local = mapping[old]
                require(frame < self.ctx.assets[local]["frames"], "빈 배경의 장 번호가 범위를 벗어납니다.")
                recipe = replace(recipe, motion=replace(m, plate=(local, frame)))
            result.append((name, recipe))
        return result, sum(p != a for p, a in mapping.items())


def write_queue(path: Path, project: Project, source: str, index: Index, entries, draft=None):
    require(entries or draft, "저장할 조건이 없습니다.")
    obj = {"format": FORMAT, **_display(index.meta, index.records()),
           "items": [[name, recipe.to_dict()] for name, recipe in entries]}
    if draft:
        name, recipe = draft
        obj.update(title=name, draft=recipe.to_dict())
    with project.db() as db:
        refs = _Inputs(db, source)
        obj.update(source_sha256=refs.asset["sha256"], inputs=refs.describe(entries or [draft]))
    payload = dumps(obj) + "\n"
    with new_output(path) as out:
        out.write(payload)
    return sha256(payload.encode("utf-8")).hexdigest()


def read_queue(path: Path, project: Project, source: str, index: Index):
    obj = parse_json(path.read_text(encoding="utf-8"))
    with project.db() as db:
        refs = _Inputs(db, source)
        require(isinstance(obj, dict) and obj.get("source_sha256") == refs.asset["sha256"],
                "현재 영상과 설정에 기록된 원본의 내용 지문이 다릅니다.")
        if obj.keys() <= {"source_sha256", "items", "title", "draft"}:
            require(index.meta["video_streams"] == [index.meta["stream"]],
                    "여러 영상 스트림이 있는 원본에는 스트림 정보가 없는 구형 목록을 쓸 수 없습니다.")
            require(not (index.timeline.issues or index.timeline.estimated_tail),
                    "표시 시각을 추정한 영상은 시간표가 없는 구형 목록을 쓸 수 없습니다. "
                    "원래 프로젝트에서 목록을 다시 저장하세요.")
        else:
            for key, expected in _display(index.meta, index.records()).items():
                require(same(obj.get(key), expected),
                        f"원본 스트림·표시 좌표·프레임 시각 지문이 다르거나 빠졌습니다. ({key})")
        items = obj["items"]
        if items == [] and obj.get("draft"):
            items = [[obj["title"], obj["draft"]]]
        return refs.bind(obj, decode_entries(items, index), index)
