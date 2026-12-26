"""Collect and inspect evidence. Only the human GUI offers independent readings."""
from collections import Counter
from pathlib import Path

from .. import study, study_log
from ..media import check_files, file_hash, file_identity
from ..project import dumps, new_output
from .common import Problem, page, pagination, read_json, resolve


def register(add):
    add("study demo", "분할별 위험·비위험과 미판독 의뢰가 있는 추가 모의 프로젝트 생성", demo,
        mode="create", example="-p NEW study demo --apply")
    p = add("study template", "촬영·판정 규약·근거·제안의 빈 JSON 양식", template,
            mode="standalone", example="study template case --out case.json")
    p.add_argument("kind", choices=("source", "case", "answer"))
    p.add_argument("--out", help="응답과 같은 양식을 새 JSON 파일에도 저장")
    p = add("study source", "촬영 구간·카메라·배경과 당시 이용 가능성 등록 또는 개정", source,
            mode="write", example="-p DIR study source VIDEO --data source.json --actor operator --apply")
    p.add_argument("video")
    p.add_argument("--previous", help="갱신할 때 직전 촬영 정보 ID")
    _data(p)
    p = add("study prepare", "승인 주석 또는 사건 없는 일반 구간의 독립 판독 의뢰", prepare,
            mode="write", description="study template case의 선택 규약을 확인하세요. 규약 내용이 바뀌면 새 판본을 지정합니다.",
            example="-p DIR study prepare VIDEO --label ID --rev 3 --data case.json --actor operator --apply")
    p.add_argument("video")
    group = p.add_mutually_exclusive_group(required=True)
    group.add_argument("--label", help="승인된 사건 주석")
    group.add_argument("--ordinary", action="store_true", help="사건과 겹치지 않는 구간을 별도 판독")
    p.add_argument("--rev", type=int, help="승인 주석 수정본 번호")
    p.add_argument("--start", type=int, help="일반 구간 원본 순번 (포함)")
    p.add_argument("--stop", type=int, help="일반 구간 원본 끝 (제외)")
    p.add_argument("--evidence-file", help="외부 계측 등 근거 원본. 내용 지문만 원장에 기록")
    _data(p)
    p = add("study cases", "판독 진행 상황과 불일치·촬영 시각·근거 변경 확인", cases,
            example="-p DIR study cases --status disputed")
    p.add_argument("--video")
    p.add_argument("--status", choices=tuple(study_log.STATUS))
    p.add_argument("--details", action="store_true", help="독립 판독자와 각 답, 대응 장별 촬영 시차의 요약과 예시 · 비공개")
    pagination(p)
    p = add("study history", "촬영·의뢰·제안·독립 판독·사용 기록을 최신순으로 조회", history,
            example="-p DIR study history --kind use")
    p.add_argument("--video")
    p.add_argument("--case", help="한 의뢰와 판독·제안·철회 이력")
    p.add_argument("--kind", choices=("source", "case", "reading", "suggestion", "withdraw", "use"))
    pagination(p)
    p = add("study evidence", "의뢰 시 기록한 외부 자료 SHA-256과 대조", evidence,
            example="-p DIR study evidence CASE measurements.csv")
    p.add_argument("case")
    p.add_argument("file")
    p = add("study suggest", "에이전트 판독 제안 추가 · 독립 검수 수에 미포함", suggest,
            mode="write", example="-p DIR study suggest CASE --data answer.json --actor agent --apply")
    p.add_argument("case")
    _data(p)
    p = add("study withdraw", "의뢰를 종료하고 사유·기존 판독 이력 보존", withdraw,
            mode="write", example="-p DIR study withdraw CASE --reason 근거변경 --actor operator --apply")
    p.add_argument("case")
    p.add_argument("--reason", required=True)
    _actor(p)
    p = add("study use", "판본 분할의 실제 실험 사용 이력 기록 · 실수도 기록 가능", use,
            mode="write", example="-p DIR study use VERSION --split train --purpose training --experiment exp-01 --actor operator --apply")
    p.add_argument("version")
    p.add_argument("--split", choices=("train", "val", "test"), required=True)
    p.add_argument("--purpose", choices=("training", "tuning", "evaluation", "inspection"), required=True)
    p.add_argument("--experiment", required=True)
    _actor(p)


def _actor(parser):
    parser.add_argument("--actor", required=True, help="로컬 담당자 또는 에이전트 식별자")


def _data(parser):
    parser.add_argument("--data", required=True, help="study template을 채운 JSON 파일·객체 또는 -")
    _actor(parser)


def demo(ctx, args):
    from ..study_demo import create_study_demo
    from .projects import status
    ctx.project = create_study_demo(ctx.root, ctx.progress)
    return status(ctx, args)


def template(ctx, args):
    form = dict(source=study_log.SOURCE, case=dict(protocol=study_log.PROTOCOL, evidence=study_log.EVIDENCE),
                answer=study_log.ANSWER)[args.kind]
    if args.out:
        with new_output(ctx.output(args.out)) as handle:
            handle.write(dumps(form) + "\n")
    result = dict(kind=args.kind, template=form, out=args.out,
                  scope="판정 기준은 연구자가 정의합니다. 순번은 0 시작, 끝 제외, 시간은 같은 촬영 시계의 정수 ns입니다.")
    if args.kind == "case":
        result["optional_protocol"] = dict(
            direction_codes="실공간 방향 코드 문자열 배열. 미상은 목록에서 빼고 판독할 때 빈 문자열로 남깁니다.",
            max_pair_skew_ns="두 카메라의 대응 장에 허용할 최대 시차(0 이상 정수 ns). 생략하면 측정 범위 중첩만 검사합니다.")
        result["default_direction_codes"] = study_log.BASE_DIRECTIONS
    return result


def _log(ctx):
    with ctx.project.db() as db:
        return study_log.load(db)


def _case(log, value):
    return resolve([r for r in log.rows if r["kind"] == "case"], value, "판독 의뢰", "study history --kind case")


def source(ctx, args):
    key = ctx.asset(args.video)
    previous = args.previous
    if previous:
        previous = resolve([r for r in _log(ctx).rows if r["kind"] == "source" and r["asset"] == key],
                           previous, "촬영 정보", "study history --kind source")["id"]
    return study.register_source(ctx.project, key, args.actor, read_json(args.data), previous=previous)


def _hash(ctx, source):
    path = Path(source).expanduser()
    if path.is_symlink() or not path.is_file():
        raise ValueError("링크가 아닌 일반 근거 파일을 지정하세요.")
    stamp = file_identity(path)
    if not stamp[2]:
        raise ValueError("근거 파일이 비어 있습니다.")
    checksum = file_hash(path, ctx.progress)
    check_files({path: stamp})
    return checksum


def prepare(ctx, args):
    data = read_json(args.data)
    if not isinstance(data, dict) or data.keys() != {"protocol", "evidence"} or type(data["evidence"]) is not dict:
        raise ValueError("study template case에서 protocol과 evidence를 채우세요.")
    label = ctx.label(args.label) if args.label else None
    if args.ordinary and (args.rev is not None or args.start is None or args.stop is None):
        raise ValueError("일반 구간은 --start와 --stop만 지정하세요.")
    if not args.ordinary and (not label or args.rev is None):
        raise ValueError("승인 주석 --label과 --rev를 함께 지정하세요.")
    proof = data["evidence"]
    if proof.get("reference"):
        proof["reference"] = ctx.asset(proof["reference"])
    if args.evidence_file:
        checksum = _hash(ctx, args.evidence_file)
        if proof.get("sha256") not in (None, checksum):
            raise Problem("evidence_changed", "근거 파일의 SHA-256이 양식과 다릅니다.", exit=5)
        proof["sha256"] = checksum
    elif proof.get("sha256") or proof.get("kind") == "measurement":
        raise ValueError("근거 파일을 대조하기 위해 --evidence-file을 지정하세요.")
    return study.prepare_case(ctx.project, ctx.asset(args.video), args.actor, **data, label=label,
                              revision=args.rev, start=args.start, stop=args.stop, progress=ctx.progress)


def evidence(ctx, args):
    row = _case(_log(ctx), args.case)
    pin = row["data"]["evidence"]["sha256"]
    if not pin:
        raise ValueError("이 의뢰에는 외부 파일 지문이 없습니다.")
    if _hash(ctx, args.file) != pin:
        raise Problem("evidence_changed", "외부 계측·근거 파일이 의뢰 시점과 다릅니다.",
                      hint="원래 파일을 찾거나 변경된 근거로 새 의뢰를 등록하세요.", exit=5)
    return dict(id=row["id"], sha256=pin, match=True, scope="파일 내용 일치. 판독이나 측정 정확도는 별도 확인")


def cases(ctx, args):
    rows = study.cases(ctx.project, asset=ctx.asset(args.video) if args.video else None)
    counts = Counter(r["status"] for r in rows)
    if args.status:
        rows = [r for r in rows if r["status"] == args.status]
    result = page(rows, args)
    for r in result["items"]:
        r["direction_recognized"] = (study_log.known_direction(r["decision"]["physical_direction"], r["protocol"])
                                     if r["decision"] is not None else None)
        r["reference_time_status"] = r.get("reference_time", {}).get("status")
    if not args.details:
        result["items"] = [dict((k, r[k]) for k in ("id", "asset", "kind", "label", "revision", "start", "stop",
                                                     "status", "reasons", "protocol_sha256", "direction_recognized",
                                                     "reference_time_status"))
                           for r in result["items"]]
    return dict(result, counts_before_status=counts,
                scope="판독·조정은 Studio의 Shift+A에서 사람만 진행합니다. 기존 승인과 별도입니다. "
                      "decision은 의뢰의 판독값입니다. 판본별 입력과 평가 보류는 "
                      "dataset fitness --version ID --details에서 confirmed와 사유를 확인하세요.")


def history(ctx, args):
    log = _log(ctx)
    case = _case(log, args.case)["id"] if args.case else None
    asset = ctx.asset(args.video) if args.video else None
    items = [r for r in reversed(log.rows)
             if (not case or case == r["id"] or case == r["data"].get("case"))
             and (not asset or r["asset"] == asset or asset in r["data"].get("inputs", []))
             and (not args.kind or r["kind"] == args.kind)]
    return dict(page(items, args), head=log.head)


def suggest(ctx, args):
    key = _case(_log(ctx), args.case)["id"]
    row = study.suggest(ctx.project, key, args.actor, read_json(args.data), progress=ctx.progress)
    return dict(row, independent=False)


def withdraw(ctx, args):
    return study.withdraw(ctx.project, _case(_log(ctx), args.case)["id"], args.actor, args.reason)


def use(ctx, args):
    return study.register_use(ctx.project, ctx.version(args.version), args.actor, args.split, args.purpose, args.experiment)
