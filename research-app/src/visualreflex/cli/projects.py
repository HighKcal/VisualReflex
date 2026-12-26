"""Project inventory, source inspection and safe repeatable ingestion."""
from __future__ import annotations

from collections import Counter
import json
from pathlib import Path

from .. import backup
from ..labels import LabelBook, identity
from ..media import Cancelled, check_files, file_hash, file_identity, scan, video_tracks
from ..project import Conflict, Project, managed_marker, new_folder, title
from ..releases import versions
from .common import Problem, classify, page, pagination, resolve_many

EXTENSIONS = {".mp4", ".mov", ".mkv", ".webm", ".avi", ".m4v", ".mts", ".m2ts", ".ogv",
              ".mpg", ".mpeg", ".ts", ".3gp", ".mxf", ".wmv", ".flv", ".nut"}
FIELDS = {
    "session": (None, "같은 촬영 세션의 그룹 이름"),
    "origin": (("recording", "simulation", "unspecified"), "자료 출처. 실사·모의·미확인"),
    "role": (("input", "reference"), "연구 입력·참조"),
    "rights": (("pending", "local", "allowed"), "사용권. 확인 전·로컬 전용·허용"),
}


def register(add):
    p = add("project create", "새 빈 프로젝트 생성", create, mode="create",
            example="-p work.vrstudio project create --name 관측 --apply")
    p.add_argument("--name", help="프로젝트 이름 (기본 폴더 이름)")
    add("project demo", "Studio의 모의 연습 프로젝트 생성 (모의 승인 예 포함)", demo, mode="create")
    add("project status", "영상·사건·미작업·검수·사용권·판본 요약", status, example="-p DIR project status")
    add("project rename", "폴더를 유지하고 표시 이름 바꾸기", rename, mode="write").add_argument("name")
    p = add("project backup", "초안과 모든 판본을 포함한 비공개 전체 백업", save_backup, mode="file")
    p.add_argument("--out", required=True, help="로컬 새 폴더 (권장 .vrbackup)")
    for name, summary, mode in (
        ("backup-check", "전체 백업의 목록·파일 지문 검사", "standalone"),
        ("restore", "전체 백업을 -p 새 경로에 복원하고 편집·이력 검증", "create"),
    ):
        p = add("project " + name, summary, load_backup, mode=mode)
        p.add_argument("folder", help="신뢰하는 로컬 전체 백업 폴더")
        p.add_argument("--sha256", help="백업 응답의 manifest_sha256")
    add("project remnants", "중단된 임시 파일과 미등록 보관 파일 조사", leftovers)
    p = add("project rescue", "비정상 종료된 프로젝트를 -p 새 사본에서 복구·검증", rescue, mode="create",
            description="모든 창과 작업을 먼저 닫으세요. 원장과 복구 로그를 사본으로 복사해 등록 영상과 함께 검증합니다.")
    p.add_argument("source", help="사용이 중지된 프로젝트 폴더")
    p = add("project quarantine", "확인한 미등록 파일만 새 폴더로 분리", separate, mode="write")
    p.add_argument("--out", required=True, help="같은 파일시스템의 새 폴더")
    p.add_argument("--confirm", required=True, help="project remnants의 confirmation")
    for name, summary, mode in (("inspect", "외부 파일·폴더의 영상 스트림 조사", "standalone"),
                                ("import", "영상 가져오기 · 원본을 관리 폴더에 복사하고 전 장 색인", "write")):
        p = add("video " + name, summary, ingest, mode=mode,
                description=summary + ". 일반 폴더는 영상 확장자만, 명시한 파일은 확장자 무관. "
                "관리 폴더·숨김·링크는 폴더 순회에서 제외. 제외한 관리 폴더는 excluded_managed에 최대 5개 표시. "
                "관리 폴더 안의 지정 파일은 조사해도 반입이 차단됩니다(import_blocked). 중복은 기존 정보 유지.",
                example=("video inspect samples --recursive --deep" if mode == "standalone" else
                         "-p DIR video import samples --recursive --session session-1 --apply"))
        p.set_defaults(ingest=name == "import")
        p.add_argument("paths", nargs="+", help="경로 하나 이상")
        p.add_argument("--recursive", action="store_true", help="하위 폴더도 순회")
        p.add_argument("--stream", type=int, help="영상 스트림 번호 (기본 첫 영상)")
        p.add_argument("--max-files", type=int, default=100, help="한 번에 허용할 최대 파일 수 (기본 100)")
        if mode == "standalone":
            p.add_argument("--deep", action="store_true", help="SHA-256과 디코딩 기준 장수·시각 정보 포함")
        else:
            p.add_argument("--tags", help="새 영상의 태그 (쉼표로 구분)")
            metadata(p)
    p = add("video list", "영상 찾기와 미작업 목록 조회", listing)
    p.add_argument("--query", help="이름·태그·세션·메모에서 찾을 문자열")
    p.add_argument("--tag", help="정확한 태그")
    p.add_argument("--include-archived", action="store_true", help="보관함도 포함")
    p.add_argument("--unworked", action="store_true", help="활성 라벨이 없는 영상만")
    p.add_argument("--kind", choices=("original", "view", "retimed", "composite"), help="원본·보기·시간 변경·합성")
    p.add_argument("--sort", choices=("created", "name", "frames", "size"), default="created", help="정렬 기준")
    p.add_argument("--reverse", action="store_true", help="내림차순")
    metadata(p)
    pagination(p)
    p = add("video info", "영상의 지문·메타데이터·시각 이상·계보와 작업 상태 조회", info)
    p.add_argument("video")
    p.add_argument("--verify", action="store_true", help="실제 보관 파일의 내용 지문 확인")
    p = add("video set", "지정 영상의 정보·보관 상태를 함께 적용. 파일 삭제 없음", organize, mode="write",
            example='-p DIR video set ID1 ID2 --add-tags "실내, 겨울" --apply')
    p.add_argument("videos", nargs="+", help="영상 ID 또는 이름 (여러 개 가능)")
    metadata(p)
    p.add_argument("--name", help="표시 이름 교체 (한 영상)")
    p.add_argument("--notes", help="메모 교체 (한 영상)")
    tags = p.add_mutually_exclusive_group()
    tags.add_argument("--tags", help="태그 전체 교체 (한 영상)")
    tags.add_argument("--add-tags", help="쉼표로 구분한 태그 추가")
    storage = p.add_mutually_exclusive_group()
    storage.add_argument("--archive", dest="archived", action="store_const", const=1, help="보관함으로 이동")
    storage.add_argument("--restore", dest="archived", action="store_const", const=0, help="보관함에서 복귀")
    p = add("video copy", "영상 한 편의 원래 바이트를 복사하고 지문 확인", copy_movie, mode="file")
    p.add_argument("video")
    p.add_argument("--out", required=True, help="원래 확장자로 끝나는 새 파일 경로")
    p = add("video relink", "누락된 보관본만 동일한 지문의 파일로 복구", relink, mode="write")
    p.add_argument("video")
    p.add_argument("file")


def save_backup(ctx, args):
    return backup.backup(ctx.project, ctx.output(args.out), ctx.progress)


def load_backup(ctx, args):
    from .dataset_release import verification
    target = ctx.root if args._command == "project restore" else None
    with verification("backup_invalid", "원래 백업 폴더·지문을 대조하세요. 판본 보관본은 release restore를 씁니다."):
        result = backup.restore(Path(args.folder), target, ctx.progress, expected=args.sha256)
    if target:
        ctx.project = Project(target)
    return result


def leftovers(ctx, args):
    return backup.remnants(ctx.project, ctx.progress)


def separate(ctx, args):
    return backup.quarantine(ctx.project, ctx.output(args.out), args.confirm, ctx.progress)


def rescue(ctx, args):
    result = backup.rescue(Path(args.source), ctx.root, ctx.progress)
    ctx.project = Project(ctx.root)
    return result


def metadata(p):
    for field, (values, help_text) in FIELDS.items():
        p.add_argument("--" + field, choices=values, help=help_text)


def create(ctx, args):
    with new_folder(ctx.root) as stage:
        Project.create(stage, title(args.name if args.name is not None else ctx.root.stem))
        ctx.progress("프로젝트 생성", 1, 1)
    ctx.project = Project(ctx.root)
    return dict(name=ctx.project.name, path=ctx.root, id=ctx.project.id)


def demo(ctx, args):
    from ..demo import create_demo
    ctx.project = create_demo(ctx.root, ctx.progress)
    return status(ctx, args)


def rename(ctx, args):
    old = ctx.project.name
    ctx.project.rename(args.name, expected=old)
    return dict(before=old, name=ctx.project.name)


def status(ctx, args):
    p = ctx.project
    rows = p.rows("SELECT id,kind,role,origin,rights,frames,archived,size FROM assets")
    active = [a for a in rows if not a["archived"]]
    revisions = LabelBook(p).latest()
    current = [r for r in revisions if r.state != "withdrawn"]
    labeled = {r.asset for r in current}
    approved = [r for r in current if r.state == "approved" and not r.stale]
    releases = versions(p)
    return dict(id=p.id, name=p.name, path=p.root,
                videos=dict(total=len(rows), archived=len(rows) - len(active), active=len(active),
                            active_frames=sum(row["frames"] for row in active),
                            unworked=sum(row["id"] not in labeled for row in active),
                            stored_bytes=sum(row["size"] for row in rows),
                            **{field: Counter(row[field] for row in active) for field in ("kind", "origin", "role", "rights")}),
                labels=dict(total=len(revisions), states=Counter(r.state for r in revisions),
                            revisions=p.rows("SELECT count(*) AS n FROM revisions")[0]["n"],
                            events=len({identity(r.label.event) for r in current}), pending=len(current) - len(approved),
                            stale=sum(r.stale for r in current), approved_current=len(approved),
                            approved_risk=Counter(r.label.risk for r in approved),
                            approved_outcome=Counter(r.label.outcome for r in approved)),
                marks=p.rows("SELECT count(*) AS n FROM marks")[0]["n"],
                releases=dict(total=len(releases), latest=releases[0] if releases else None),
                scope="활성 영상별 집계와 전체 프로젝트의 라벨 이력입니다. 출력 자격은 dataset selection에서 확인하세요.")


def check_file_count(count, maximum):
    if maximum < 1:
        raise ValueError("--max-files는 양수입니다.")
    if count > maximum:
        raise Problem("too_many_files", f"대상 파일이 {maximum}개를 초과했습니다.",
                      hint="입력 폴더를 좁히거나 처리할 개수를 확인한 뒤 --max-files를 올리세요.")


def exclusion_report(excluded):
    if not excluded:
        return {}
    return dict(excluded_managed_count=len(excluded),
                exclusion_note="관리 폴더를 입력에서 제외했습니다. 누락된 원본 경로가 있는지 확인하세요.",
                excluded_managed=[dict(path=p, marker=excluded[p]) for p in sorted(excluded)[:5]])


def inputs(args, excluded=None):
    """Map each candidate to its import restriction, preserving first encounter order."""
    check_file_count(0, args.max_files)
    if excluded is None:
        excluded = {}
    found = {}

    def collect(item, blocked):
        found[item.resolve(strict=True)] = blocked
        check_file_count(len(found), args.max_files)

    for value in args.paths:
        path = Path(value).expanduser().resolve(strict=True)
        blocked = None
        for parent in path.parents:
            if marker := managed_marker(parent):
                if args.ingest:
                    raise ValueError(f"관리 자료 안의 영상은 그 프로젝트에서 여세요. {path} · {parent / marker}")
                blocked = dict(path=parent, marker=marker)
                break
        if path.is_file():
            collect(path, blocked)
            continue
        if not path.is_dir():
            raise ValueError(f"일반 영상 파일 또는 원본 폴더를 선택하세요. {path}")
        if marker := managed_marker(path):
            raise ValueError(f"{marker} 파일이 있어 관리 폴더로 보호합니다. 별도 원본 폴더를 선택하세요. {path}")
        pending = [path]
        while pending:
            for item in sorted(pending.pop().iterdir()):
                if item.name.startswith(".") or item.is_symlink():
                    continue
                if item.is_file() and item.suffix.lower() in EXTENSIONS:
                    collect(item, blocked)
                elif args.recursive and item.is_dir():
                    if marker := managed_marker(item):
                        excluded[item] = marker
                    else:
                        pending.append(item)
    if not found:
        raise Problem("no_videos", "폴더에서 영상 후보를 찾지 못했습니다.",
                      hint=("제외된 관리 폴더와 별도 원본 경로를 확인하세요." if excluded else
                            "--recursive 또는 영상 파일 경로를 직접 사용하세요."),
                      details=exclusion_report(excluded) or None, exit=3)
    return found


def timeline(index):
    t = index.timeline
    return dict(frames=len(t), duration_s=t.end, time_base=t.base, first_s=t.origin, nominal_fps=t.nominal,
                variable_step=t.variable, estimated_tail=t.estimated_tail, issues=Counter(t.issues.values()))


def inspect(ctx, args, path):
    stamp = file_identity(path)
    tracks = video_tracks(path)
    if args.stream is not None and args.stream not in tracks.values():
        raise ValueError("선택한 영상 스트림이 없습니다.")
    row = dict(bytes=stamp[2], tracks=[dict(stream=v, description=k) for k, v in tracks.items()])
    if args.deep:
        index = scan(path, ctx.progress, args.stream)
        row.update(sha256=file_hash(path, ctx.progress), timeline=timeline(index),
                   stream=index.meta["stream"], warnings=index.meta["warnings"])
    check_files({path: stamp})
    return row


def ingest(ctx, args):
    excluded = {}
    paths = inputs(args, excluded)
    exclusions = exclusion_report(excluded)
    results = []
    if args.ingest:
        known = {row["id"] for row in ctx.project.rows("SELECT id FROM assets")}
        fields = {k: vars(args)[k] for k in (*FIELDS, "tags") if vars(args)[k] is not None}
    failures = []
    first = {}
    for path, blocked in paths.items():
        try:
            ctx.progress("영상 수집" if args.ingest else "영상 조사", len(results) + 1, len(paths))
            if args.ingest:
                key = ctx.project.import_video(path, ctx.progress, stream=args.stream,
                                               initial=fields, preserve_existing=True)
                row = ctx.project.asset(key)
                result = dict(status="existing" if key in known else "created", id=key, name=row["name"],
                              sha256=row["sha256"], stream=json.loads(row["meta"])["stream"],
                              frames=row["frames"], archived=bool(row["archived"]))
                known.add(key)
            else:
                result = dict(status="inspected", **inspect(ctx, args, path))
        except Problem as issue:
            issue.details = dict(items=results, remaining=len(paths)-len(results), **exclusions)
            raise
        except Conflict as error:
            issue = classify(error)
            issue.details = dict(items=results, remaining=len(paths)-len(results), **exclusions)
            raise issue from error
        except Cancelled as error:
            raise Problem("cancelled", "영상 처리를 중단했습니다.", hint="완료 항목을 확인하세요. 같은 파일을 다시 가져와도 중복 등록하지 않습니다.",
                          details=dict(items=results, remaining=len(paths)-len(results), **exclusions), exit=130) from error
        except (OSError, ValueError, RuntimeError) as error:
            issue = classify(error)
            failures.append(issue)
            result = dict(status="failed", error=issue.error())
        if blocked:
            result["import_blocked"] = blocked
        if "sha256" in result:
            index = first.setdefault((result["sha256"], result["stream"]), len(results))
            if index < len(results):
                result["duplicate_of"] = index
        results.append(dict(path=path, **result))
    report = dict(total=len(paths), counts=Counter(row["status"] for row in results), items=results, **exclusions)
    if args.ingest or args.deep:
        report["unique_streams"] = len(first)
    if failures:
        if len(failures) == len(paths):
            issue = failures[0]
            issue.details = report
            raise issue
        raise Problem("partial", f"{len(paths)}개 중 {len(failures)}개에 실패했습니다.",
                      hint="items에서 failed인 파일의 손상과 스트림 번호를 확인하세요.", details=report, exit=7)
    return report


def summary(row, labels):
    meta = json.loads(row["meta"])
    return dict(**{k: row[k] for k in ("id", "name", "frames", "kind", "tags", "session", "role", "origin", "rights")},
                stream=meta["stream"], archived=bool(row["archived"]), labels=labels[row["id"]])


def listing(ctx, args):
    labels = Counter(r.asset for r in LabelBook(ctx.project).latest() if r.state != "withdrawn")
    rows = ctx.project.assets(archived=args.include_archived)
    items = []
    for row in sorted(rows, key=lambda r: r[args.sort], reverse=args.reverse):
        if args.unworked and labels[row["id"]]:
            continue
        if any(vars(args)[k] is not None and row[k] != vars(args)[k] for k in ("kind", *FIELDS)):
            continue
        if args.query and not any(identity(args.query) in identity(row[k]) for k in ("name", "session", "tags", "notes")):
            continue
        if args.tag and identity(args.tag) not in {identity(tag) for tag in row["tags"].split(",")}:
            continue
        items.append(summary(row, labels))
    return page(items, args)


def info(ctx, args):
    key = ctx.asset(args.video)
    p = ctx.project
    row = p.asset(key)
    index = p.index(key)
    row["meta"] = index.meta
    recipe = json.loads(row.pop("recipe") or "{}")
    if args.verify:
        ctx.verify_media(key)
        ctx.validate_lineage(key, index)
    labels = LabelBook(p).latest(key)
    return dict(**row, timeline=timeline(index), parents=p.parents(key),
                children=p.rows("SELECT child,role,start,stop FROM parents WHERE parent=? ORDER BY child", (key,)),
                edit={k: recipe[k] for k in ("physical_truth", "future_dependency", "estimated_time") if k in recipe},
                marks=len(p.marks(key)), labels=Counter(r.state for r in labels),
                approved_current=sum(r.state == "approved" and not r.stale for r in labels),
                stale=sum(r.state != "withdrawn" and r.stale for r in labels),
                verified=args.verify)


def organize(ctx, args):
    candidates = ctx.project.rows("SELECT id,name,origin,role,session,tags,notes,rights,archived FROM assets")
    rows = resolve_many(candidates, args.videos, "영상", "video list --include-archived")
    keys = [row["id"] for row in rows]
    changes = {k: vars(args)[k] for k in (*FIELDS, "archived", "name", "notes", "tags") if vars(args)[k] is not None}
    if changes.keys() & {"name", "notes", "tags"}:
        if len(keys) != 1 or args.add_tags is not None:
            raise ValueError("이름·메모·태그 교체는 한 영상에서 --add-tags 없이 사용하세요.")
        ctx.project.update(keys[0], expected=rows[0], **changes)
    else:
        ctx.project.organize(rows, add_tags=args.add_tags or "", **changes)
    return dict(ids=keys, changed=changes, added_tags=args.add_tags,
                warning="출처·역할·보관·사용권 변경 뒤에는 라벨과 판본 자격을 다시 확인하세요.")


def copy_movie(ctx, args):
    key, path = ctx.asset(args.video), ctx.output(args.out)
    row = ctx.project.asset(key)
    if path.suffix.lower() != row["suffix"]:
        raise ValueError(f"저장 확장자는 {row['suffix']}입니다.")
    ctx.project.export_movie(key, path, ctx.progress)
    return dict(id=key, out=path, sha256=row["sha256"], rights=row["rights"], usage="local_copy")


def relink(ctx, args):
    key = ctx.asset(args.video)
    ctx.project.relink(key, Path(args.file).expanduser(), ctx.progress)
    ctx.project.verify_file(key, ctx.progress)
    return dict(id=key, verified=True)
