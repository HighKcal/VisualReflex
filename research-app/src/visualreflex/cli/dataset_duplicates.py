"""Suggest possible duplicates without changing links until a user decides."""
from collections import Counter
from dataclasses import asdict

from ..dataset import digest, snapshot_inputs
from ..duplicates import compare_pair, find_duplicates, known_pairs, sample_pairs, save_decision
from ..releases import snapshot
from ..split import SPLITS
from .common import Problem, page, pagination
from .dataset_release import INTEGRITY_HINT, verification


WARNINGS = [
    "표본 순번은 시간 보정값이 아닙니다. 원본과 촬영 기록을 확인한 뒤 같은 묶음인지 결정하세요.",
    "유사 후보만으로 동일 사건을 확정할 수 없습니다. relative는 상대 위치로 고른 참고용 표본입니다.",
]


def _details(ctx, pairs):
    """Fetch names and direct source/plate edges once for the requested page."""
    ids = sorted({key for pair in pairs for key in (pair.a, pair.b)})
    if not ids:
        return []
    videos = {}
    for row in ctx.project.rows(f"""
            SELECT a.id,a.name,a.kind,a.session,p.role,p.parent,p.start,p.stop
            FROM assets a LEFT JOIN parents p ON a.id=p.child
            WHERE a.id IN ({','.join('?' for _ in ids)}) ORDER BY a.id,p.role
            """, ids):
        key = row["id"]
        if key not in videos:
            videos[key] = dict(id=key, name=row["name"], kind=row["kind"], session=row["session"], parents=[])
        if row["parent"]:
            videos[key]["parents"].append({k: row[k] for k in ("parent", "role", "start", "stop")})
    result = []
    for pair in pairs:
        ctx.checkpoint()
        basis = pair.kind if pair.kind in ("frames", "visual") else "relative"
        result.append(dict(asdict(pair), locked=pair.locked, a_info=videos[pair.a], b_info=videos[pair.b],
                           samples=sample_pairs(ctx.project, pair), sample_basis=basis))
    return result


def _scope(ctx, version):
    """Use frozen membership and live suggestions. Exposed reference cameras are not inputs."""
    key = ctx.version(version)
    with verification("invalid_release", INTEGRITY_HINT):
        value = snapshot(ctx.project, key)
        stored = {a["id"]: a["sha256"] for a in value["tables"]["assets"]}
        active = {a["id"]: a["sha256"] for a in ctx.project.rows("SELECT id,sha256 FROM assets")}
        splits = {a: value["assignment"][a] for a in snapshot_inputs(value)}
        if not splits or any(s not in SPLITS or active.get(a) != stored[a] for a, s in splits.items()):
            raise ValueError("고정한 영상과 현재 등록 지문 또는 분할을 확인하세요.")
        counts = Counter(splits.values())
        return splits, dict(version=key, snapshot_sha256=digest(value), inputs={s: counts[s] for s in SPLITS},
                            scope="고정 판본의 서로 다른 분할에 입력된 영상 전체를 현재 색인·검토 기록으로 "
                                  "대조합니다. 후보는 구간 중복이나 누수를 확정하지 않습니다. "
                                  "원본 무결성은 project verify, 현재 자격은 release check로 확인하세요.")


def _list(ctx, args):
    splits, scope = _scope(ctx, args.cross_split) if args.cross_split is not None else (None, {})
    pairs = (find_duplicates(ctx.project, ctx.progress, cross_split=splits) if args.scan
             else known_pairs(ctx.project, cross_split=splits))
    if args.pending:
        pairs = [p for p in pairs if not p.decision]
    result = page(pairs, args)
    if args.details:
        result.update(items=_details(ctx, result["items"]), warnings=WARNINGS)
    else:
        result["items"] = [dict(a=p.a, b=p.b, kind=p.kind, locked=p.locked, decision=p.decision,
                                mirrored=p.mirrored, score=p.score, updated=p.updated) for p in result["items"]]
    if splits is not None:
        result.update(**scope, pending_count=sum(not p.decision for p in pairs),
                      by_kind=dict(Counter(p.kind for p in pairs)))
        for item in result["items"]:
            item.update(a_split=splits[item["a"]], b_split=splits[item["b"]])
    return dict(scanned=args.scan, **result)


def _compare(ctx, args):
    pair = compare_pair(ctx.project, ctx.asset(args.video), ctx.asset(args.other), ctx.progress)
    return dict(_details(ctx, [pair])[0], warnings=WARNINGS)


def _decide(ctx, args):
    a, b = ctx.asset(args.video), ctx.asset(args.other)
    decision = None if args.decision == "clear" else args.decision
    try:
        pair = save_decision(ctx.project, a, b, decision, args.note, expected_updated=args.expected_updated)
    except ValueError as exc:
        if "다른 화면" in str(exc):
            raise Problem("decision_changed", str(exc), exit=4,
                          hint="duplicates compare에서 기존 결정을 읽고 updated 값을 --expected-updated에 넣으세요.") from exc
        raise
    return dict(a=pair.a, b=pair.b, locked=pair.locked, decision=pair.decision,
                note=pair.note, updated=pair.updated)


def register(add):
    p = add("duplicates list", "같은 파일·저장한 중복 결정과 판본 분할 간 유사 후보 탐색", _list,
            example="-p DIR duplicates list --cross-split VERSION --scan --pending --details")
    p.add_argument("--cross-split", metavar="VERSION", help="고정 판본의 실제 입력에서 서로 다른 분할끼리만 비교")
    p.add_argument("--scan", action="store_true", help="대상 영상의 연속 지문과 저장한 화면 표본도 대조")
    p.add_argument("--details", action="store_true", help="표시명·종류·세션·직접 부모와 대조 표본도 표시")
    p.add_argument("--pending", action="store_true", help="미결 후보만 표시")
    pagination(p)
    p = add("duplicates compare", "지정한 두 영상의 지문·화면 표본과 검수 기록 비교", _compare)
    q = add("duplicates decide", "같은 묶음·별개 결정 저장 또는 미결로 복귀", _decide, mode="write")
    for parser in (p, q):
        parser.add_argument("video", help="첫 영상 ID 또는 이름")
        parser.add_argument("other", help="두 번째 영상 ID 또는 이름")
    q.add_argument("decision", choices=("together", "separate", "clear"), help="같은 묶음 / 별개 / 결정과 메모 삭제")
    q.add_argument("--note", default="", help="확인 근거")
    q.add_argument("--expected-updated", help="기존 결정을 변경하거나 지울 때 필요한 updated 값")
