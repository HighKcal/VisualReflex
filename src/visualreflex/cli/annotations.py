"""Event search and visual evidence for a human reviewer. No automatic verdicts."""
from __future__ import annotations

from collections import Counter, defaultdict

from .. import labels
from ..dataset import _conflicts, _observation_issues, _reference_warnings
from ..labels import LabelBook, _Context, _current, identity
from ..trace import Trace, coordinates
from .common import Problem, page, pagination, review_matches

CHOICES = {
    "risk": labels.RISKS, "outcome": labels.OUTCOMES, "approach": labels.APPROACHES,
    "direction": labels.DIRECTIONS, "movement": labels.MOVEMENT, "intervention": labels.INTERVENTIONS,
    "coverage": labels.COVERAGE, "evidence": labels.EVIDENCE,
}


def register(add):
    add("label options", "라벨 JSON 예시와 상태·분류·좌표 출처 목록", options, mode="standalone")
    for name, text, handler in (
        ("list", "라벨과 검수 대상을 검색", listing),
        ("events", "사건별 영상·물체·대상·검수 상태 집계", events),
        ("audit", "근거 변경·판정 상충·화면 관측 불일치 등 검토 후보 찾기", audit),
    ):
        p = add("label " + name, text, handler, example=f"-p DIR label {name} --filter pending --limit 5")
        p.add_argument("--video", help="영상 이름 또는 ID")
        p.add_argument("--event", action="append", help="사건 ID (반복 가능)")
        p.add_argument("--query", help="사건·대상·작업자·메모·근거에서 검색")
        p.add_argument("--filter", choices=("all", "pending", "unknown", "stale"), default="all",
                       help="전체·검수 필요·접촉 또는 위험 판단 불가·재검수 필요. 기본 철회 제외")
        p.add_argument("--state", choices=labels.STATES, help="검수 단계. 철회 기록은 withdrawn으로만 조회")
        for field, values in CHOICES.items():
            p.add_argument("--" + field, choices=values, help=f"{field} 분류")
        pagination(p)
    for name, text, handler in (
        ("show", "라벨 원문·근거·계보와 검수 기록", show),
        ("history", "수정 사유와 변경 필드. 과거부터 순서대로", history),
        ("trace", "화면의 점·박스 변화와 표시 초당 변화량", trace),
    ):
        p = add("label " + name, text, handler, mode="file" if name == "trace" else "read")
        p.add_argument("label", help="라벨 ID")
        if name != "history":
            p.add_argument("--rev", type=int, help="특정 수정본 번호 (기본 최신)")
        if name == "show":
            p.add_argument("--track", action="store_true", help="장별 점·박스와 관측 방법까지 출력")
        else:
            pagination(p, default=10)
        if name == "trace":
            p.add_argument("--kind", choices=("point", "box"), default="box", help="박스 중심·크기 또는 관측점")
            p.add_argument("--out", help="표시된 페이지와 별도로 전체 구간을 새 CSV로 저장")


def options(ctx, args):
    example = labels.Label("E-01", "공", "전방 보호면", 0, 8, basis="가림 뒤 접촉 여부를 확인할 수 없음",
                           track={0: labels.Observation(box=(4, 2, 16, 10), method="imported"),
                                  5: labels.Observation(visibility="occluded", method="imported")})
    return dict(example=example.to_dict(), states=labels.STATES, choices=CHOICES, visibility=labels.VISIBILITY,
                method=labels.METHODS, units="0 시작 [start, stop), 표시 px. 점은 픽셀 중심, 박스는 왼쪽 위 경계와 폭·높이.",
                review="초안·검수 대기·수정 요청과 근거 확인을 지원합니다. 최종 승인은 Studio에서 검수자가 합니다.")


def selected(ctx, args, revisions):
    key = ctx.asset(args.video) if args.video is not None else None
    wanted = {identity(e) for e in args.event or []}
    for r in revisions:
        v = r.label
        if args.state != "withdrawn" and r.state == "withdrawn":
            continue
        if (args.state and r.state != args.state) or (key and r.asset != key):
            continue
        if wanted and identity(v.event) not in wanted or not review_matches(r, args.filter):
            continue
        if any(vars(args)[k] and vars(args)[k] != getattr(v, k) for k in CHOICES):
            continue
        if args.query and not any(identity(args.query) in identity(value) for value in
                                  (v.event, v.subject, v.target, v.notes, v.basis, v.criterion, r.actor, r.reason)):
            continue
        yield r


def identity_fields(r):
    return dict(id=r.id, asset=r.asset, rev=r.rev, state=r.state, actor=r.actor, created=r.created,
                parent=r.parent, parent_rev=r.parent_rev)


def card(r):
    v = r.label
    return dict(**identity_fields(r), stale=r.stale, event=v.event, subject=v.subject, target=v.target,
                start=v.start, stop=v.stop, outcome=v.outcome, risk=v.risk, direction=v.direction,
                movement=v.movement, evidence=v.evidence, observations=len(v.track),
                basis=v.basis[:180], basis_truncated=len(v.basis) > 180)


def listing(ctx, args):
    rows = selected(ctx, args, LabelBook(ctx.project).latest())
    result = page(rows, args)
    result["items"] = [card(r) for r in result["items"]]
    return result


def events(ctx, args):
    groups = defaultdict(list)
    for r in selected(ctx, args, LabelBook(ctx.project).latest()):
        groups[identity(r.label.event)].append(r)
    rows = []
    for _, group in sorted(groups.items()):
        rows.append(dict(event=group[0].label.event, assets=sorted({r.asset for r in group}),
                         subjects=sorted({r.label.subject for r in group}), targets=sorted({r.label.target for r in group}),
                         labels=len(group), states=Counter(r.state for r in group),
                         pending=sum(review_matches(r, "pending") and r.state != "withdrawn" for r in group),
                         stale=sum(r.stale for r in group), risk=Counter(r.label.risk for r in group),
                         outcome=Counter(r.label.outcome for r in group)))
    return dict(**page(rows, args), scope="현재 검색에 일치하는 라벨의 분포이며 승인 여부를 함께 확인하세요.")


def revision(ctx, args):
    book = LabelBook(ctx.project)
    key = ctx.label(args.label)
    if args.rev is None:
        return book.get(key), True
    records = book.history(key)
    for row in records:
        if row.rev == args.rev:
            return row, row.rev == records[-1].rev
    raise Problem("revision_not_found", "해당 수정본이 없습니다.", hint="label history ID로 확인하세요.", exit=3)


def show(ctx, args):
    r, current = revision(ctx, args)
    data = r.label.to_dict()
    if not args.track:
        del data["track"]
    return dict(**identity_fields(r), current=current, stale=r.stale if current else None,
                warnings=r.warnings, reason=r.reason, observations=len(r.label.track), data=data)


def history(ctx, args):
    rows, old = [], None
    for r in LabelBook(ctx.project).history(ctx.label(args.label)):
        data = r.label.to_dict()
        changed = [k for k in data if old is not None and data[k] != old[k]]
        rows.append(dict(**identity_fields(r), changed=changed, reason=r.reason, warnings=r.warnings))
        old = data
    return page(rows, args)


def trace(ctx, args):
    r, current = revision(ctx, args)
    v = r.label
    project = ctx.project
    data = Trace(project.index(r.asset), project.asset(r.asset), v.track, v.start, v.stop)
    if args.kind not in data.kinds:
        raise ValueError(f"해당 구간에 {args.kind} 관측이 없습니다. 기록된 종류는 {list(data.kinds)}입니다.")
    result = page(range(v.start, v.stop), args)
    items = []
    for n in result["items"]:
        row = data.record(n, args.kind)
        for k in data.identity:
            del row[k]
        items.append(row)
    result.update(items=items, **data.identity)
    if args.out is not None:
        result["out"] = data.save(ctx.output(args.out), args.kind, ctx.progress)
    return dict(**result, id=r.id, rev=r.rev, state=r.state, current=current, stale=r.stale if current else None,
                units="표시 픽셀과 표시 초. 인접한 보임 관측과 표시 시각이 유효할 때만 변화량을 계산합니다.")


def movement_check(label):
    """A conservative review cue. Entry side, apparent size and risk are separate fields."""
    axis = {"left": (0, -1), "right": (0, 1), "up": (1, -1), "down": (1, 1)}.get(label.movement)
    if not axis:
        return []
    k, sign = axis
    warnings = []
    for kind in ("box", "point"):
        samples = [(n, coordinates(obs, kind)) for n, obs in sorted(label.track.items()) if obs.visibility == "visible"]
        deltas = [(a, b, (y[k] - x[k]) * sign) for (a, x), (b, y) in zip(samples, samples[1:])
                  if b == a + 1 and x and y and y[k] != x[k]]
        if len(deltas) >= 2 and all(d < 0 for _, _, d in deltas):
            warnings.append(dict(code="opposite_movement", kind=kind, first_pair=deltas[0][:2],
                                 pairs=len(deltas), movement=label.movement))
    return warnings


def audit(ctx, args):
    with ctx.project.db() as db:
        model = _Context(db)
        current = _current(db, model)
        selected_rows = list(selected(ctx, args, current.values()))
        conflicts = _conflicts(current, model)
        groups = defaultdict(list)
        for r in current.values():
            if r.state != "withdrawn":
                groups[(r.asset, identity(r.label.event), identity(r.label.subject))].append(r.id)
        names = {row["id"]: dict(row) for row in db.execute("SELECT id,name FROM assets")}
        flags, tested = {}, {}
        for n, r in enumerate(selected_rows):
            ctx.progress("라벨 근거 대조", n + 1, len(selected_rows))
            v = r.label
            reasons = []
            if r.stale:
                reasons.append({"code": "stale"})
            if r.id in conflicts:
                reasons.append({"code": "approved_conflict"})
            try:
                model.validate(r.asset, v, strict=True)
            except ValueError as exc:
                reasons.append(dict(code="submission_check", message=str(exc)))
            reasons.extend(dict(code="reference", message=message)
                           for message in _reference_warnings(current, [r.id], model))
            group = (r.asset, identity(v.event), identity(v.subject))
            if group not in tested:
                notes = []
                notes.extend(list(_observation_issues(current, groups[group], names, notes)))
                tested[group] = [dict(code="observations_differ", message=message) for message in notes]
            reasons.extend(tested[group])
            reasons.extend(movement_check(v))
            if reasons:
                flags[r.id] = dict(**card(r), reasons=reasons)
    return dict(**page(list(flags.values()), args), checked=len(selected_rows),
                counts=Counter(reason["code"] for r in flags.values() for reason in r["reasons"]),
                scope="저장 기록에 대한 검토 후보입니다. 상충 대조는 필터 밖 관련 라벨도 사용합니다. 원본 화면 검토와 판정은 별도입니다.")
