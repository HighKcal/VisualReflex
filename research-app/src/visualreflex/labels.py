"""Event observations, field validation and immutable local review history.

Frame intervals are half-open. Screen positions describe the display grid,
never a distance, action recommendation or estimated world coordinate.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field, replace
from math import isfinite
import json
import unicodedata

from .edit import Recipe
from .media import EDIT_TAG, check_files, quiet
from .project import Conflict, Project, dumps, now, uid, unpack

STATES = {"draft": "작성 중", "proposed": "파생 제안", "submitted": "검수 대기",
          "approved": "승인", "returned": "수정 요청", "withdrawn": "철회"}
OUTCOMES = {"unknown": "판단 불가", "hit": "접촉", "clear": "비접촉"}
RISKS = {"unknown": "판단 불가", "danger": "위험", "safe": "비위험"}
DIRECTIONS = {"unknown": "판단 불가", "left": "왼쪽", "center": "정면·중앙", "right": "오른쪽",
              "top": "위", "bottom": "아래", "other": "기타"}
APPROACHES = {"unknown": "판단 불가", "approach": "접근", "crossing": "횡단",
              "away": "후퇴", "still": "정지", "other": "기타"}
MOVEMENT = {"unknown": "판단 불가", "left": "왼쪽으로", "right": "오른쪽으로",
            "up": "위로", "down": "아래로", "still": "정지", "other": "기타"}
INTERVENTIONS = {"unknown": "미상", "none": "개입 없음", "intervened": "회피·개입 있음"}
COVERAGE = {"unknown": "확인 전", "full": "전 구간 확인", "partial": "일부만 확인"}
EVIDENCE = {"none": "근거 부족", "direct": "직접 관찰", "reference": "별도 영상",
            "sensor": "외부 계측", "calibrated": "보정된 기하", "simulation": "모의 조건"}
VISIBILITY = {"visible": "보임", "partial": "일부 가림", "occluded": "완전 가림",
              "outside": "화면 밖", "unknown": "관측 불가"}
METHODS = {"manual": "수동", "template": "모양 추적", "color": "색 추적", "linear": "시간 보간",
           "mapped": "파생 변환", "imported": "외부 주석"}


@dataclass(frozen=True)
class Observation:
    visibility: str = "visible"
    point: tuple[float, float] | None = None
    box: tuple[float, float, float, float] | None = None
    method: str = "manual"


@dataclass(frozen=True)
class Label:
    event: str
    subject: str
    target: str
    start: int
    stop: int
    outcome: str = "unknown"
    risk: str = "unknown"
    direction: str = "unknown"
    movement: str = "unknown"
    approach: str = "unknown"
    intervention: str = "unknown"
    coverage: str = "unknown"
    evidence: str = "none"
    reference: str | None = None
    first_seen: int | None = None
    contact: tuple[int, int] | None = None
    contact_region: str = ""
    basis: str = ""
    criterion: str = ""
    notes: str = ""
    track: dict[int, Observation] = field(default_factory=dict)

    def to_dict(self) -> dict:
        data = asdict(self)
        data["track"] = {str(i): asdict(obs) for i, obs in sorted(self.track.items())}
        return data

    @classmethod
    def from_dict(cls, data) -> Label:
        raw = dict(data)
        track = {}
        for i, value in raw.pop("track", {}).items():
            if not isinstance(i, str) or str(int(i)) != i:
                raise ValueError("관측 순번은 0 시작 정수여야 합니다.")
            obs = dict(value)
            for key in ("point", "box"):
                if obs.get(key) is not None:
                    obs[key] = tuple(obs[key])
            track[int(i)] = Observation(**obs)
        if raw.get("contact") is not None:
            raw["contact"] = tuple(raw["contact"])
        return cls(**raw, track=track)


@dataclass(frozen=True)
class Revision:
    id: str                 # Stable observation ID
    asset: str
    rev: int
    state: str
    label: Label
    actor: str
    reason: str
    created: str
    parent: str | None = None
    parent_rev: int | None = None
    warnings: tuple[str, ...] = ()
    stale: bool = False


def identity(value: str) -> str:
    return unicodedata.normalize("NFC", value.strip()).casefold()


def _text(value, name, required=False, length=4096):
    if (type(value) is not str or len(value) > length or "\x00" in value
            or (required and not value.strip())):
        raise ValueError(f"{name} 내용을 확인하세요. {'필수 입력, ' if required else ''}최대 {length:,}자입니다.")


def validate_label(label: Label, info: dict, *, strict=False, composite=False) -> None:
    """Validate the display fields independently of the review workflow."""
    for name, value in [("사건 ID", label.event), ("물체", label.subject), ("보호 대상·판본", label.target)]:
        _text(value, name, True, 300)
        if not value.isprintable() or value != value.strip():
            raise ValueError(f"{name}에서 양끝 공백과 제어 문자를 제거하세요.")
    for name, value, choices in [
        ("접촉", label.outcome, OUTCOMES), ("위험", label.risk, RISKS),
        ("진입 방향", label.direction, DIRECTIONS), ("화면 운동", label.movement, MOVEMENT),
        ("접근", label.approach, APPROACHES), ("개입", label.intervention, INTERVENTIONS),
        ("확인 범위", label.coverage, COVERAGE), ("근거 종류", label.evidence, EVIDENCE),
    ]:
        if not isinstance(value, str) or value not in choices:
            raise ValueError(f"알 수 없는 {name} 값입니다.")
    _text(label.notes, "메모", length=16384)
    _text(label.contact_region, "접촉 부위")
    _text(label.basis, "판단 근거 또는 판단할 수 없는 사유", strict)
    _text(label.criterion, "위험 판정 규칙", strict and label.risk != "unknown")
    a, b = label.start, label.stop
    if type(a) is not int or type(b) is not int or not 0 <= a < b <= info["frames"]:
        raise ValueError("사건 구간이 영상을 벗어났습니다.")
    if label.reference is not None:
        if type(label.reference) is not str or label.reference == info["id"] or label.evidence != "reference":
            raise ValueError("별도 영상 근거는 현재 영상 이외의 자료를 지정하세요.")
    if label.first_seen is not None and (type(label.first_seen) is not int or not a <= label.first_seen < b):
        raise ValueError("첫 가시 장은 사건 구간 안에 있어야 합니다.")
    if label.contact is not None:
        if (not isinstance(label.contact, tuple) or len(label.contact) != 2
                or any(type(n) is not int for n in label.contact)
                or not a <= label.contact[0] < label.contact[1] <= b):
            raise ValueError("접촉 시각 범위를 사건 구간 안으로 지정하세요.")
    if label.outcome != "hit" and (label.contact is not None or label.contact_region.strip()):
        raise ValueError("접촉으로 판정한 경우에만 접촉 구간·부위를 입력할 수 있습니다.")
    known = label.outcome != "unknown" or label.risk != "unknown"
    if known and (composite or info["kind"] == "composite"):
        raise ValueError("물체를 편집한 영상과 그 후손의 실제 접촉·위험은 판단 불가로 두세요.")
    if label.outcome == "hit" and label.risk == "safe":
        raise ValueError("접촉과 비위험이 동시에 기록되었습니다. 보호 대상과 구간을 확인하세요.")
    if strict:
        if known and label.evidence == "none":
            raise ValueError("접촉·위험을 판단하려면 근거 종류를 지정하세요.")
        if label.outcome == "clear" and label.coverage != "full":
            raise ValueError("비접촉 판정에는 구간 전체를 확인한 근거가 필요합니다.")
        if label.risk == "safe" and (label.outcome != "clear" or label.intervention != "none"):
            raise ValueError("비위험은 전 구간 비접촉·무개입과 위험 판정 규칙을 확인하세요.")
        if label.evidence == "reference" and not label.reference:
            raise ValueError("판단에 사용한 별도 근거 영상을 선택하세요.")
    meta = info["meta"]
    if isinstance(meta, str):
        meta = json.loads(meta)
    w, h = meta["width"], meta["height"]
    if type(label.track) is not dict:
        raise ValueError("관측값은 프레임별로 기록하세요.")
    for i, obs in label.track.items():
        if type(i) is not int or not a <= i < b or not isinstance(obs, Observation):
            raise ValueError("객체 관측이 사건 구간을 벗어났습니다.")
        if obs.visibility not in VISIBILITY or obs.method not in METHODS:
            raise ValueError("객체의 가시성 또는 관측 방법이 잘못되었습니다.")
        visible = obs.visibility in {"visible", "partial"}
        if visible != (obs.point is not None or obs.box is not None):
            raise ValueError(f"{i+1}번째 장은 보이는 지점·박스 또는 관측 불가 상태 중 하나를 기록하세요.")
        if label.first_seen is not None and ((visible and i < label.first_seen) or
                                             (not visible and i == label.first_seen)):
            raise ValueError(f"{i+1}번째 관측이 첫 가시 장과 맞지 않습니다.")
        for value, length in ((obs.point, 2), (obs.box, 4)):
            if value is not None and (not isinstance(value, tuple) or len(value) != length
                                      or any(type(n) not in (int, float) or not isfinite(n) for n in value)):
                raise ValueError(f"{i+1}번째 장의 좌표 형식이 잘못되었습니다.")
        if obs.point is not None:
            x, y = obs.point
            if not (0 <= x <= w - 1 and 0 <= y <= h - 1):
                raise ValueError(f"{i+1}번째 점이 화면 밖입니다. 픽셀 중심은 0부터 셉니다.")
        if obs.box is not None:
            x, y, dx, dy = obs.box
            if not (0 <= x < x + dx <= w + 1e-8 and 0 <= y < y + dy <= h + 1e-8):
                raise ValueError(f"{i+1}번째 박스가 화면을 벗어나거나 크기가 잘못되었습니다.")


class _Context:
    """Small working set for consistent reads of provenance in one transaction."""

    def __init__(self, db):
        self.db = db
        self.maps = {}
        self.assets = {r["id"]: dict(r) for r in db.execute(
            "SELECT id,kind,sha256,frames,meta,origin,role FROM assets")}
        self.detached = {key for key, r in self.assets.items() if r["kind"] == "original"
                         and json.loads(r["meta"]).get("studio_tag") == EDIT_TAG}
        self.source = dict(db.execute("SELECT child,parent FROM parents WHERE role='source'"))
        self.plates = dict(db.execute("SELECT child,parent FROM parents WHERE role='plate'"))
        self._backgrounds = {}
        self.clocks = dict(db.execute(
            "SELECT asset,json_extract(value,'$.sha256') FROM work WHERE key='capture'"))
        self.alignments = {(a, b): json.loads(pairs) for a, b, pairs in db.execute(
            "SELECT left_asset,right_asset,pairs FROM alignments")}

    def mapping(self, asset):
        if asset not in self.maps:
            row = self.db.execute("SELECT mapping FROM frame_index WHERE asset=?", (asset,)).fetchone()
            if not row or not row[0]:
                raise ValueError("라벨의 부모 대응표가 누락됐습니다.")
            self.maps[asset] = unpack(row[0])
        return self.maps[asset]

    def lineage(self, asset):
        seen = set()
        while True:
            if asset not in self.assets or asset in seen:
                raise ValueError("원본 계보가 없거나 순환합니다.")
            seen.add(asset)
            item = self.assets[asset]
            yield asset
            if item["kind"] == "original":
                return
            asset = self.source.get(asset)

    def root(self, asset):
        composite = False
        for key in self.lineage(asset):
            item = self.assets[key]
            composite |= item["kind"] == "composite"
        return item, composite

    def dependencies(self, asset):
        """Include the viewed file and both branches of every edit."""
        stack, visited = [asset], set()
        while stack:
            node = stack.pop()
            if node in visited:
                continue
            visited.add(node)
            if self.assets[node]["kind"] != "original":
                stack.append(self.source[node])
                if node in self.plates:
                    stack.append(self.plates[node])
        return visited

    def background_roots(self, asset):
        """Other original cameras used by plates, including nested composites."""
        if asset not in self._backgrounds:
            roots = {a for a in self.dependencies(asset) if self.assets[a]["kind"] == "original"}
            roots.discard(self.root(asset)[0]["id"])
            self._backgrounds[asset] = tuple(sorted(roots))
        return self._backgrounds[asset]

    def proof(self, asset, label, *, legacy_backgrounds=False):
        root, composite = self.root(asset)

        def evidence(info):
            return [info["id"], info["sha256"], info["origin"], info["role"], self.clocks.get(info["id"])]

        ref = self.assets.get(label.reference)
        values = {"root": evidence(root), "composite": composite,
                  "reference": evidence(ref) if ref else None}
        if composite and not legacy_backgrounds:
            backgrounds = self.background_roots(asset)
            if backgrounds:
                values["backgrounds"] = [evidence(self.assets[a]) for a in backgrounds]
        if ref:
            values["alignment"] = {key: sorted(self.alignments.get((key, ref["id"]), [])) or None
                                   for key in self.lineage(asset)}
        return dumps(values)

    def validate(self, asset, label, strict=False):
        root, composite = self.root(asset)
        validate_label(label, self.assets[asset], strict=strict, composite=composite)
        if (label.reference in self.detached or (root["id"] in self.detached
                and (label.outcome != "unknown" or label.risk != "unknown"))):
            raise ValueError("계보 없는 편집본으로 접촉·위험을 판정하거나 근거로 사용할 수 없습니다.")
        if label.reference is not None:
            ref = self.assets.get(label.reference)
            if not ref or ref["id"] == root["id"] or ref["kind"] != "original":
                raise ValueError("근거 영상은 현재 영상의 계보와 다른 원본이어야 합니다.")
            if strict and ref["role"] != "reference":
                raise ValueError("별도 근거 영상은 영상 정보에서 참조용으로 지정하세요.")
            if strict and ref["origin"] != root["origin"]:
                raise ValueError("근거 영상의 실사·모의 출처를 확인하세요.")
        if not strict:
            return
        known = label.outcome != "unknown" or label.risk != "unknown"
        if known:
            if root["origin"] == "unspecified":
                raise ValueError("접촉·위험을 확정하기 전에 영상 정보에서 원본 출처를 설정하세요.")
            if (label.evidence == "simulation") != (root["origin"] == "simulation"):
                raise ValueError("모의 조건과 실사 근거를 구분하세요.")


def _mapped_observation(observation, g, cover):
    point, box = observation.point, observation.box
    visibility = observation.visibility
    if visibility not in ("visible", "partial"):
        return Observation(visibility, method="mapped")
    if point:
        x, y = g.pixel(*point)
        # During downsampling a source pixel can project between an outer edge
        # and the last pixel centre. Snap only those in-frame points inwards.
        point = ((min(max(x, 0.), g.width-1.), min(max(y, 0.), g.height-1.))
                 if -.5 <= x < g.width-.5 and -.5 <= y < g.height-.5 else None)
    if box:
        x, y, w, h = box
        if x < g.x or y < g.y or x + w > g.x + g.w or y + h > g.y + g.h:
            visibility = "partial"
        box = g.box(*box)
    if point is None and box is None:
        return Observation("outside", method="mapped")
    if cover:
        x, y, w, h = cover
        if point and x <= point[0]+.5 < x+w and y <= point[1]+.5 < y+h:
            point = None
            visibility = "partial"
        if box:
            l, t, bw, bh = box
            if x <= l and l + bw <= x+w and y <= t and t + bh <= y+h:
                box = None
            elif x < l + bw and l < x+w and y < t + bh and t < y+h:
                visibility = "partial"
        if point is None and box is None:
            return Observation("occluded", method="mapped")
    return Observation(visibility, point, box, "mapped")


def project_label(label: Label, recipe: Recipe, mapping: list, source_meta: dict, *,
                  composite=False) -> tuple[Label, tuple[str, ...]] | None:
    """Project only evidence in the selected interval. Never auto-approve."""
    from bisect import bisect_left
    sources = [item[0] for item in mapping]
    a = bisect_left(sources, label.start)
    b = bisect_left(sources, label.stop)
    if a == b:
        return None
    edited = composite or recipe.motion is not None
    warnings = []
    if edited:
        warnings.append("물체 합성 계보입니다. 접촉·위험·시각과 객체 관측을 승계하지 않습니다.")
        return (Label(label.event, label.subject, label.target, a, b,
                      notes="원본과 연결된 가상 경로입니다. 화면에서 다시 관측하세요."), tuple(warnings))

    look = recipe.look
    g = look.resolve(source_meta["width"], source_meta["height"])
    track = {i: _mapped_observation(label.track[sources[i]], g, look.cover)
             for i in range(a, b) if sources[i] in label.track}
    direction, movement = label.direction, label.movement
    if look.mirror:
        flip = {"left": "right", "right": "left"}
        direction, movement = flip.get(direction, direction), flip.get(movement, movement)
        warnings.append("좌우를 반전했습니다. 화면 방향과 실측 접촉 부위는 별개입니다.")
    if (look.crop or look.cover or look.size or look.brightness or look.contrast != 1
            or look.gamma != 1 or look.saturation != 1 or look.hue or look.blur or look.noise):
        warnings.append("가시성·크기·위치와 첫 가시 장을 다시 확인하세요.")
    visible = None
    if label.first_seen is not None and not (look.crop or look.cover):
        slot = bisect_left(sources, label.first_seen, a, b)
        if slot < b and sources[slot] == label.first_seen:
            visible = slot
    if look.crop or look.cover:
        direction = "unknown"
    contact = None
    if label.contact:
        c, d = label.contact
        lo, hi = bisect_left(sources, c, a, b), bisect_left(sources, d, a, b)
        if lo < hi and len(set(sources[lo:hi])) == d - c:
            contact = (lo, hi)
        else:
            warnings.append("접촉 후보 장이 일부 또는 전부 없습니다. 접촉 시각을 비웠습니다.")
    if recipe.kind == "retimed":
        warnings.append("표시 시각이 바뀌었습니다. 노출·접촉의 물리 시간은 원본 근거로 확인하세요.")
    cropped = recipe.start > label.start or recipe.stop < label.stop
    if cropped:
        warnings.append("사건 구간이 잘렸습니다. 비접촉이나 비위험으로 추정할 수 없습니다.")
    if label.first_seen is not None and visible is None:
        warnings.append("첫 가시 장의 유지 여부를 확인할 수 없습니다.")
    warnings.append("제안은 검수 후에만 사용할 수 있습니다. 근거는 원본 사건을 가리킵니다.")
    invalidate = cropped or (label.contact is not None and not contact)
    mapped = replace(label, start=a, stop=b, first_seen=visible, track=track,
                     direction=direction, movement=movement, contact=None if invalidate else contact)
    if invalidate:
        mapped = replace(mapped, outcome="unknown", risk="unknown", contact_region="", coverage="partial",
                         evidence="none", reference=None, basis="", criterion="")
    elif recipe.kind == "retimed" and mapped.risk != "unknown":
        mapped = replace(mapped, risk="unknown", criterion="")
    return mapped, tuple(warnings)


_REV = """SELECT a.id, a.asset, a.parent, r.* FROM annotations a
          JOIN revisions r ON a.id=r.annotation """
_CURRENT = _REV + """WHERE r.rev=(SELECT MAX(x.rev) FROM revisions x WHERE x.annotation=a.id)"""


def _revision(row, stale=False) -> Revision:
    return Revision(row["id"], row["asset"], row["rev"], row["state"],
                    Label.from_dict(json.loads(row["data"])), row["actor"], row["reason"],
                    row["created"], row["parent"], row["parent_rev"],
                    tuple(json.loads(row["warnings"])), stale)


def _current(db, ctx: _Context, *, legacy_backgrounds=False, asset=None, annotation=None,
             reviewing=False) -> dict[str, Revision]:
    query, args = _CURRENT, ()
    if asset is not None or annotation is not None:
        # Keep siblings for uniqueness and any existing proposals for reapproval.
        # Follow annotation links, not just video parents. UNION terminates even
        # on a corrupt cycle, which read() below still rejects.
        if reviewing:
            seed = """SELECT id FROM annotations WHERE asset=(SELECT asset FROM annotations WHERE id=?)
                      UNION SELECT id FROM annotations WHERE parent=?"""
            args = (annotation, annotation)
        else:
            seed = "SELECT id FROM annotations WHERE asset=? OR id=?"
            args = (asset, annotation)
        query = f"""WITH RECURSIVE wanted(id) AS (
                      {seed}
                      UNION SELECT a.parent FROM annotations a JOIN wanted w ON a.id=w.id
                            WHERE a.parent IS NOT NULL
                    ) """ + _CURRENT + " AND a.id IN wanted"
    rows = {r["id"]: r for r in db.execute(query + " ORDER BY r.created,a.id", args)}
    found = {}
    visiting = set()

    def read(key):
        if key not in rows or key in visiting:
            raise ValueError("라벨의 상위 기록이 없거나 순환합니다.")
        if key not in found:
            visiting.add(key)
            r = rows[key]
            value = _revision(r)
            stale = r["evidence_context"] != ctx.proof(value.asset, value.label,
                                                        legacy_backgrounds=legacy_backgrounds)
            if value.parent:
                parent = read(value.parent)
                stale |= parent.stale or parent.state != "approved" or parent.rev != value.parent_rev
            found[key] = replace(value, stale=stale)
            visiting.remove(key)
        return found[key]

    return {k: read(k) for k in rows}


def _record(db, ctx, key, asset, label, state, actor, reason, *, old=None, parent=None, warnings=()):
    rev = 1 if old is None else old.rev + 1
    _text(actor, "작업자 이름", True, 128)
    _text(reason, "변경 사유")
    if old is None:
        db.execute("INSERT INTO annotations VALUES(?,?,?)", (key, asset, parent.id if parent else None))
    when = now()
    parent_rev = parent.rev if parent else None
    stale = False
    if old and state not in {"draft", "proposed"}:
        # Reviewing, returning and withdrawing annotate the existing evidence.
        # They must not retarget an old observation to a newer parent version.
        parent_rev = old.parent_rev
        stale = old.stale
        proof = db.execute("SELECT evidence_context FROM revisions WHERE annotation=? AND rev=?",
                           (old.id, old.rev)).fetchone()[0]
    else:
        proof = ctx.proof(asset, label)
    db.execute("INSERT INTO revisions VALUES(?,?,?,?,?,?,?,?,?,?)", (
        key, rev, state, actor.strip(), reason.strip(), when, dumps(label.to_dict()),
        parent_rev, dumps(warnings), proof))
    return Revision(key, asset, rev, state, label, actor.strip(), reason.strip(), when,
                    parent.id if parent else None, parent_rev, tuple(warnings), stale)


def _proposal(db, ctx, parent, child, *, old=None, actor="Studio", reason="원본에서 파생 제안"):
    if parent.stale or parent.state != "approved":
        raise ValueError("상위 라벨의 최신 검수를 먼저 마치세요.")
    child_row = db.execute("SELECT recipe FROM assets WHERE id=?", (child,)).fetchone()
    mapping = ctx.mapping(child)
    recipe = Recipe.from_dict(json.loads(child_row[0])["edit"])
    result = project_label(parent.label, recipe, mapping, json.loads(ctx.assets[parent.asset]["meta"]),
                           composite=ctx.root(child)[1])
    if result is None:
        return None
    label, warnings = result
    ctx.validate(child, label)
    return _record(db, ctx, old.id if old else uid(), child, label, "proposed", actor, reason,
                   old=old, parent=parent, warnings=warnings)


def propose_for_asset(db, child):
    """Called inside publication, after registering the complete edit and maps."""
    source = db.execute("SELECT parent FROM parents WHERE child=? AND role='source'", (child,)).fetchone()
    if not source or not db.execute("SELECT 1 FROM annotations WHERE asset=?", source).fetchone():
        return
    ctx = _Context(db)
    for parent in _current(db, ctx, asset=source[0]).values():
        if parent.asset == source[0] and parent.state == "approved" and not parent.stale:
            _proposal(db, ctx, parent, child)


def _linked(label, parent, asset, ctx, *, pending_import=False):
    if parent is None:
        return
    if pending_import and parent.state == "withdrawn":
        raise ValueError("철회된 상위 라벨을 가져온 초안의 근거로 사용할 수 없습니다.")
    if not pending_import and (parent.state != "approved" or parent.stale):
        raise ValueError("현재 상위 라벨이 검수되지 않았습니다. 원본의 검수를 먼저 마치세요.")
    source = parent.label
    if ctx.source.get(asset) != parent.asset:
        raise ValueError("상위 라벨이 직접 연결된 원본에 속하지 않습니다.")
    if any(identity(getattr(label, k)) != identity(getattr(source, k)) for k in ("event", "subject", "target")):
        raise ValueError("파생 제안은 상위 사건·물체·보호 대상을 따릅니다. 다른 대상은 별도로 만드세요.")
    mapping = ctx.mapping(asset)
    if not (0 <= label.start < label.stop <= len(mapping)
            and source.start <= mapping[label.start][0] <= mapping[label.stop-1][0] < source.stop):
        raise ValueError("파생 주석 구간이 원본 사건을 벗어납니다. 다시 제안받거나 철회하세요.")
    if label.outcome != "unknown" and label.outcome != source.outcome:
        raise ValueError("상위 접촉 판정이 바뀌었습니다. 다시 제안받거나 별도 근거로 새 주석을 만드세요.")
    if label.risk != "unknown" and label.risk != source.risk:
        raise ValueError("파생 위험과 상위 판정이 다릅니다. 원본부터 검토하세요.")
    if label.intervention != "unknown" and label.intervention != source.intervention:
        raise ValueError("같은 사건의 개입 여부를 원본과 다르게 확정할 수 없습니다.")
    if source.contact and label.outcome == "hit":
        lo, hi = label.contact or (label.start, label.stop)
        c, d = source.contact
        if not any(c <= mapping[i][0] < d for i in range(lo, hi)):
            raise ValueError("접촉 후보 장이 상위 접촉 근거와 겹치지 않습니다. 다시 제안받으세요.")


_ANY_REVISION = object()


def _load(current, key, expected=_ANY_REVISION):
    if key not in current:
        raise ValueError("해당 라벨을 찾지 못했습니다.")
    r = current[key]
    if expected is not _ANY_REVISION and (type(expected) is not int or expected != r.rev):
        raise Conflict("다른 작업에서 라벨을 바꿨습니다. 최신 기록을 다시 여세요.")
    return r


def _label_key(asset, value):
    return (asset, identity(value.event), identity(value.subject), identity(value.target),
            value.start, value.stop)


_DUPLICATE = "같은 영상·사건·물체·보호 대상·구간의 라벨이 이미 있습니다. 기존 기록을 수정하세요."


def _check_unique(current, asset, value, key=None):
    wanted = _label_key(asset, value)
    for other in current.values():
        if (other.id == key or other.asset != asset or other.state == "withdrawn"
                or other.state == "proposed"):
            continue
        if _label_key(asset, other.label) == wanted:
            raise ValueError(_DUPLICATE)


class _DraftBatch:
    """New imports only. Index the existing records once per write transaction."""

    def __init__(self, db, actor):
        _text(actor, "작업자 이름", True, 128)
        self.db, self.actor = db, actor
        self.ctx = _Context(db)
        self.current = _current(db, self.ctx)
        self.by_key = {_label_key(r.asset, r.label): r for r in self.current.values()
                       if r.state not in {"withdrawn", "proposed"}}
        self.links = {(r.asset, r.parent) for r in self.current.values() if r.parent}

    def matching(self, asset, label):
        return self.by_key.get(_label_key(asset, label))

    def bind_groups(self, asset, groups):
        self.db.executemany("INSERT OR IGNORE INTO import_groups VALUES(?,?)", ((asset, g) for g in groups))

    def add(self, asset, label, reason, warnings, *, key=None, parent_id=None):
        self.ctx.validate(asset, label)
        if self.matching(asset, label) or key in self.current:
            raise ValueError(_DUPLICATE)
        parent = self.current.get(parent_id)
        if parent_id:
            if not parent:
                raise ValueError("파생 주석의 상위 라벨이 없습니다. 원본 주석을 함께 가져오거나 보관본에서 복원하세요.")
            if (asset, parent_id) in self.links:
                raise ValueError("같은 상위 라벨에서 만든 파생 주석이 있습니다. 기존 제안을 확인하세요.")
            _linked(label, parent, asset, self.ctx, pending_import=True)
            self.links.add((asset, parent_id))
            if parent.state != "approved" or parent.stale:
                warnings = (*warnings, "상위 라벨부터 검수하고 그 결과를 대조한 뒤 이 초안을 다시 저장하세요.")
        r = _record(self.db, self.ctx, key or uid(), asset, label, "draft", self.actor,
                    reason, parent=parent, warnings=warnings)
        if parent and (parent.state != "approved" or parent.stale):
            r = replace(r, stale=True)
        self.current[r.id] = r
        self.by_key[_label_key(asset, label)] = r
        return r


class LabelBook:
    def __init__(self, project: Project):
        self.project = project

    def latest(self, asset=None) -> list[Revision]:
        with self.project.db() as db:
            rows = _current(db, _Context(db), asset=asset)
        return [r for r in rows.values() if asset is None or r.asset == asset]

    def box_tracks(self, asset: str, start: int, stop: int) -> list[Revision]:
        """Complete visible runs only. A hidden or missing sample must not become an edit key."""
        if not 0 <= start < stop <= self.project.asset(asset)["frames"]:
            raise ValueError("박스를 가져올 범위를 확인하세요.")
        return [r for r in self.latest(asset)
                if r.state == "approved" and not r.stale and r.label.start <= start and stop <= r.label.stop
                and all((obs := r.label.track.get(n)) is not None and obs.visibility == "visible"
                        and obs.box is not None for n in range(start, stop))]

    def get(self, id) -> Revision:
        with self.project.db() as db:
            return _load(_current(db, _Context(db), annotation=id), id)

    def events(self) -> list[str]:
        by_name = {identity(r.label.event): r.label.event for r in self.latest() if r.state != "withdrawn"}
        return [by_name[k] for k in sorted(by_name)]

    def history(self, id) -> list[Revision]:
        with self.project.db() as db:
            rows = [_revision(r) for r in db.execute(_REV + " WHERE a.id=? ORDER BY r.rev", (id,))]
            if rows:
                rows[-1] = _load(_current(db, _Context(db), annotation=id), id)
            return rows

    def save(self, asset, label: Label, actor, *, annotation=None, expected=0, reason="") -> Revision:
        with self.project.db(True) as db:
            return self._save(db, asset, label, actor, annotation=annotation, expected=expected, reason=reason)

    @staticmethod
    def _save(db, asset, label: Label, actor, *, annotation=None, expected=0, reason="", warnings=()):
        ctx = _Context(db)
        current = _current(db, ctx, asset=asset, annotation=annotation)
        parent = old = None
        if annotation is not None:
            old = _load(current, annotation, expected)
            if old.asset != asset or old.state == "withdrawn":
                raise ValueError("다른 영상 또는 철회된 기록은 수정할 수 없습니다.")
            _text(reason, "수정 사유", True)
            if old.parent:
                parent = _load(current, old.parent)
                warnings = old.warnings
        elif type(expected) is not int or expected != 0:
            raise ValueError("새 라벨은 이전 판본이 없어야 합니다.")
        ctx.validate(asset, label)
        _linked(label, parent, asset, ctx)
        _check_unique(current, asset, label, annotation)
        return _record(db, ctx, annotation or uid(), asset, label, "draft", actor, reason,
                       old=old, parent=parent, warnings=warnings)

    def transition(self, id, expected, state, actor, reason="", *, progress=quiet) -> Revision:
        with self.project.db(True) as db:
            ctx = _Context(db)
            current = _current(db, ctx, annotation=id, reviewing=True)
            old = _load(current, id, expected)
            transitions = {"submitted": {"draft", "proposed"}, "approved": {"submitted"},
                           "returned": {"submitted"}, "withdrawn": set(STATES) - {"withdrawn"}}
            if old.state not in transitions.get(state, set()):
                raise ValueError("현재 상태에서 진행할 수 없는 검수 단계입니다.")
            _text(actor, "검수자 이름", True, 128)
            _text(reason, "검수·철회 사유", state in {"returned", "withdrawn"})
            parent = current.get(old.parent)
            if state in {"submitted", "approved"}:
                if old.stale:
                    raise ValueError("원본 라벨 또는 판정 근거가 변경되었습니다. 다시 제안받거나 수정하세요.")
                _linked(old.label, parent, old.asset, ctx)
                ctx.validate(old.asset, old.label, strict=True)
                _check_unique(current, old.asset, old.label, id)
            if state == "approved":
                author = db.execute("""SELECT actor FROM revisions WHERE annotation=?
                    AND state IN ('draft','proposed') ORDER BY rev DESC LIMIT 1""", (id,)).fetchone()
                if any(identity(actor) == identity(value) for value in (old.actor, author[0])):
                    _text(reason, "자체 검수 사유", True)
            stamps = {}
            if state in {"submitted", "approved"}:
                media = ctx.dependencies(old.asset)
                revision = old
                while revision:
                    if revision.label.reference:
                        media.add(revision.label.reference)
                    revision = current.get(revision.parent)
                for key in sorted(media):
                    self.project.verify_file(key, progress, file_stamps=stamps)
            value = _record(db, ctx, id, old.asset, old.label, state, actor, reason,
                            old=old, parent=parent, warnings=old.warnings)
            if state == "approved":
                for row in db.execute("SELECT child FROM parents WHERE parent=? AND role='source'", (old.asset,)):
                    child = row["child"]
                    derived = next((r for r in current.values() if r.asset == child and r.parent == id), None)
                    if not derived or derived.state == "proposed":
                        _proposal(db, ctx, value, child, old=derived)
            if stamps:
                progress("검수 근거 확인", len(stamps), len(stamps))
                check_files(stamps)
            return value

    def refresh(self, id, expected, actor) -> Revision:
        with self.project.db(True) as db:
            ctx = _Context(db)
            current = _current(db, ctx, annotation=id)
            old = _load(current, id, expected)
            if not old.parent or old.state == "withdrawn":
                raise ValueError("상위 원본 라벨과 연결된 활성 기록에서만 다시 제안할 수 있습니다.")
            proposal = _proposal(db, ctx, current[old.parent], old.asset, old=old, actor=actor,
                                 reason="최신 원본 라벨에서 다시 제안")
            if proposal is None:
                raise ValueError("변경된 원본 사건이 파생본에 남아 있지 않습니다. 기존 라벨을 검토하고 철회하세요.")
            return proposal
