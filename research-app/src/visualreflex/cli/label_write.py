"""Record attributed proposals through the same revision graph as Studio."""
from __future__ import annotations

from dataclasses import astuple
from pathlib import Path

from ..audit import require, same
from ..coco import import_coco
from ..exchange import import_events
from ..labels import Label, LabelBook
from ..project import Conflict
from .annotations import card
from .common import Problem, read_json
from .edit_motion import observation_keys


def register(add):
    commands = [
        ("draft", "기본 판단 불가 상태의 사건 초안 작성", draft,
         '-p DIR label draft VIDEO --event E1 --subject 공 --target 보호면 --start 2 --stop 7 --basis "접촉부 가림" --apply'),
        ("revise", "지정한 초안·파생 제안·수정 요청의 필드 변경", draft,
         """-p DIR label revise LABEL --rev 1 --reason "구간 재확인" --data '{"first_seen":2}' --apply"""),
        ("submit", "근거를 검사하고 초안을 검수 대기로 전환", transition, ""),
        ("return", "검수 대기 기록에 수정 요청 남기기", transition, ""),
        ("refresh", "상위 승인 기록을 기준으로 파생 제안 갱신", transition, ""),
        ("import", "사건표 CSV·JSONL 또는 COCO 박스를 초안으로 대조해 가져오기", load, ""),
    ]
    for name, text, handler, example in commands:
        p = add("label " + name, text, handler, mode="write", example=example,
                description=text + ". 승인·철회와 승인본 변경은 Studio에서 검토하세요.")
        p.set_defaults(action=name)
        p.add_argument("--actor", default="agent", help="Studio와 동일한 작성자·에이전트 이름 (기본 agent)")
        if name == "import":
            p.add_argument("file", help="Studio events.csv 또는 events.jsonl. COCO는 --video 필수")
            p.add_argument("--video", help="COCO 대상 영상 ID 또는 이름")
            p.add_argument("--frames", help="일반 COCO의 근거가 된 추출 폴더 또는 frames.json")
            p.add_argument("--event", help="일반 COCO에 부여할 동일 사건 ID")
            p.add_argument("--target", help="일반 COCO의 보호 대상·판본")
            continue
        if name == "draft":
            p.add_argument("video", help="대상 영상")
        else:
            p.add_argument("label", help="수정할 주석 ID")
            p.add_argument("--rev", type=int, required=True, help="현재 확인한 수정본 번호")
        if name != "refresh":
            p.add_argument("--reason", default="", required=name in ("revise", "return"), help="수정·검수 근거")
        if name in ("draft", "revise"):
            p.add_argument("--data", help="변경할 필드의 JSON·경로·표준 입력(-). label options 참조. track은 전체 교체")
            p.add_argument("--event", help="같은 사건·파생본을 묶는 공통 ID")
            p.add_argument("--subject", help="영상 속 물체 식별자")
            p.add_argument("--target", help="보호 대상과 판정 기준 판본")
            p.add_argument("--start", type=int, help="첫 순번 (0 시작, 포함). 새 초안은 구간 필수")
            p.add_argument("--stop", type=int, help="끝 순번 (제외). 새 초안은 --mark 또는 양쪽 경계 필수")
            p.add_argument("--mark", help="저장한 구간")
            p.add_argument("--basis", help="확인한 사실 또는 판단이 어려운 사유")
            p.add_argument("--track", help="동일 장 구간의 frame track 출력 JSON을 박스 제안으로 사용")


def actor(args):
    require(bool(args.actor.strip()) and args.actor.isprintable(), "--actor에 실제 작업자 또는 에이전트 이름을 입력하세요.")
    # Studio uses the exact identity to require a reason for self-review.
    return args.actor.strip()


def editable(ctx, args):
    book = LabelBook(ctx.project)
    row = book.get(ctx.label(args.label))
    if row.rev != args.rev:
        raise Conflict(f"현재 수정본은 {row.rev}입니다. label show와 label history로 확인하세요.")
    if row.state in ("approved", "withdrawn"):
        raise Problem("protected_label", "승인본과 철회본은 CLI에서 수정하지 않습니다.",
                      hint="검토 자료와 변경 근거를 정리해 Studio 검수자에게 전달하세요.", exit=4)
    return row


def fields(ctx, args, asset):
    changed = read_json(args.data) if args.data is not None else {}
    require(isinstance(changed, dict), "--data는 label options의 example처럼 JSON 객체여야 합니다.")
    for key in ("start", "stop", "event", "subject", "target", "basis"):
        if vars(args)[key] is not None:
            require(key not in changed, f"{key} 필드를 한 번만 입력하세요.")
            changed[key] = vars(args)[key]
    if args.mark is not None:
        require(not {"start", "stop"}.intersection(changed), "--mark와 직접 입력한 구간 중 하나를 지정하세요.")
        mark = ctx.mark(asset, args.mark)
        changed.update(start=mark["start"], stop=mark["stop"])
    if changed.get("reference") is not None:
        require(isinstance(changed["reference"], str), "참조 영상의 ID나 이름을 입력하세요.")
        changed["reference"] = ctx.asset(changed["reference"])
    if "track" in changed:
        require(isinstance(changed["track"], dict) and args.track is None, "track 객체와 --track 중 하나를 지정하세요.")
        for obs in changed["track"].values():
            require(isinstance(obs, dict), "관측값은 JSON 객체로 입력하세요.")
            obs.setdefault("method", "imported")
    return changed


def draft(ctx, args):
    old = editable(ctx, args) if args.action == "revise" else None
    require(not old or old.state != "submitted", "검수 중인 기록입니다. 먼저 수정 요청 사유를 남기세요.")
    key = old.asset if old else ctx.asset(args.video)
    data = old.label.to_dict() if old else {}
    changes = fields(ctx, args, key)
    require(not old or changes or args.track, "변경할 필드가 없습니다.")
    data.update(changes)
    required = {"start", "stop", "event", "subject", "target"}
    require(not required - data.keys(), "필수 라벨 항목을 입력하세요. " + ", ".join(sorted(required - data.keys())))
    require(type(data["start"]) is int and type(data["stop"]) is int, "구간은 정수 순번으로 입력하세요.")
    if args.track is not None:
        spec = read_json(args.track)
        require(isinstance(spec, dict) and set(spec) == {"source", "observed", "method"},
                "--track은 frame track이 만든 원본 정보·박스·방식을 포함해야 합니다.")
        method = spec["method"]
        boxes, _ = observation_keys(ctx, key, ctx.project.index(key), data["start"], data["stop"], spec)
        require(len(boxes) == data["stop"] - data["start"], "추적 제안 중간에 누락된 장이 있습니다.")
        data["track"] = {str(i): dict(box=astuple(box), method=method if i != data["start"] else "imported")
                         for i, box in boxes.items()}
    try:
        label = Label.from_dict(data)
        if old and same(label.to_dict(), old.label.to_dict()) and not old.stale and old.state == "draft":
            return dict(status="unchanged", **card(editable(ctx, args)))
        ctx.validate_lineage(key)
        ctx.verify_media(key)
        if label.reference:
            ctx.verify_media(label.reference)
        saved = LabelBook(ctx.project).save(key, label, actor(args), annotation=old.id if old else None,
                                            expected=old.rev if old else 0, reason=args.reason if old else args.reason or "CLI 초안")
    except (AttributeError, TypeError) as exc:
        raise ValueError(f"라벨 필드 이름과 자료형을 확인하세요. {exc}") from exc
    return dict(status="revised" if old else "created", **card(saved))


def transition(ctx, args):
    current = editable(ctx, args)
    book = LabelBook(ctx.project)
    if args.action in ("submit", "refresh"):
        ctx.validate_lineage(current.asset)
        ctx.verify_media(current.asset)
    if args.action == "refresh":
        require(current.state == "proposed", "직접 작성하거나 검수한 기록은 덮어쓸 수 없습니다. 파생 제안만 갱신하세요.")
        if current.parent:
            ctx.verify_media(book.get(current.parent).asset)
        saved = book.refresh(current.id, current.rev, actor(args))
    else:
        if args.action == "submit" and current.label.reference:
            ctx.verify_media(current.label.reference)
        saved = book.transition(current.id, current.rev, "submitted" if args.action == "submit" else "returned",
                                actor(args), args.reason)
    return card(saved)


def load(ctx, args):
    path = Path(args.file).expanduser()
    if not path.is_file():
        raise FileNotFoundError(path)
    who = actor(args)
    def group_count():
        return ctx.project.rows("SELECT count(*) AS n FROM import_groups")[0]["n"]

    before = group_count()
    if path.suffix.lower() in (".csv", ".jsonl"):
        require(all(x is None for x in (args.event, args.video, args.target, args.frames)),
                "사건표는 자체 영상 식별자와 근거를 사용합니다.")
        results = import_events(ctx.project, path, who, ctx.progress)
        return dict(**results, source=path, approved=0, group_links_before=before, group_links_after=group_count(),
                    warning="unchanged는 라벨 기준입니다. 출처 묶음 연결이 늘면 dataset check와 기존 release check를 다시 실행하세요.")
    require(args.video is not None, "COCO 박스에는 --video로 대상 영상을 지정하세요.")
    key = ctx.asset(args.video)
    require(args.frames is None or args.frames.strip(), "--frames에 추출 폴더 또는 frames.json 경로를 지정하세요.")
    manifest = Path(args.frames).expanduser() if args.frames is not None else None
    ctx.validate_lineage(key)
    if manifest and manifest.is_dir():
        manifest /= "frames.json"
    rows = import_coco(ctx.project, key, path, who, event=args.event or "", target=args.target or "",
                       frames_manifest=manifest, progress=ctx.progress)
    return dict(drafts=len(rows), ids=[r.id for r in rows], asset=key, source=path, approved=0,
                group_links_before=before, group_links_after=group_count(), extraction_verified=manifest is not None,
                warnings=sorted({msg for r in rows for msg in r.warnings}))
