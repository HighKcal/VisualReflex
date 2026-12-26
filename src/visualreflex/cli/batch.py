"""Local sequential jobs. Only parsed Studio commands run. Receipts are append-only."""
from __future__ import annotations

from argparse import Namespace
from collections import Counter
from hashlib import sha256
from pathlib import Path
import re

from ..dataset import digest
from ..media import file_hash, quiet
from ..project import Project, new_output, now
from .common import Help, Problem, classify, encode, new_path, read_json, state

FORMAT = "visualreflex.batch/1"
MAX_JOBS = 256
IDENTIFIER = r"[a-zA-Z][a-zA-Z0-9_-]{0,47}"
REFERENCE = re.compile(rf"@({IDENTIFIER})\.(id|asset|source|manifest|manifest_sha256|out|queue|items\.[0-9]+\.id)")
EXAMPLE = """-p DIR batch check '[{"id":"v","args":["video","info","VIDEO"]}]'"""


def register(add, root):
    for name, summary, fn, mode in (
        ("check", "작업 목록의 문법·순서·출력과 변경 권한 검사", check, "read"),
        ("run", "한 프로젝트에서 순차 실행하고 단계별 응답과 지문 보관", run, "batch"),
        ("verify", "작업 기록·응답·출력 파일 지문 재검사", verify, "read"),
    ):
        p = add("batch " + name, summary, fn, mode=mode,
                description=summary + ". 자세한 형식과 실패 복구는 docs/CLI.md를 참고하세요.",
                example=EXAMPLE if name == "check" else "")
        p.set_defaults(_root_parser=root)
        view = p.add_mutually_exclusive_group() if name == "check" else p
        view.add_argument("--summary", action="store_true", help="단계별 전체 목록 대신 집계와 실패 예시만 반환")
        if name == "verify":
            p.add_argument("folder", help="batch run의 결과 폴더")
            p.add_argument("--sha256", help="마지막으로 보관한 회차 지문 latest_sha256과 대조")
            continue
        p.add_argument("jobs", help='[{"id":"a","args":["video","list"]},…] JSON·경로·표준 입력(-), 1~256건')
        if name == "check":
            view.add_argument("--details", action="store_true", help="대상과 설정을 검토하기 위해 각 단계의 인수도 표시")
        if name == "run":
            p.add_argument("--out", required=True, help="새 작업 폴더. --resume일 때만 기존 작업 폴더")
            p.add_argument("--confirm", help="변경 작업은 batch check 결과의 confirmation과 --apply 필요")
            p.add_argument("--resume", action="store_true", help="검증한 성공 단계는 재사용하고 나머지만 새 회차로 실행")
            p.add_argument("--keep-going", action="store_true", help="조회·출력만 있는 목록에서 오류 후에도 독립 단계 계속")


def parse_jobs(args):
    raw = read_json(args.jobs)
    if not isinstance(raw, list) or not 1 <= len(raw) <= MAX_JOBS:
        raise ValueError(f"1~{MAX_JOBS}개의 작업이 있는 JSON 배열을 지정하세요.")
    jobs = {}
    for i, item in enumerate(raw):
        if not isinstance(item, dict) or item.keys() != {"id", "args"}:
            raise ValueError(f"순번 {i}에 id와 args가 있는 객체가 필요합니다.")
        key, argv = item["id"], item["args"]
        if not isinstance(key, str) or not re.fullmatch(IDENTIFIER, key) or key in jobs:
            raise ValueError(f"순번 {i}의 작업 ID는 영문자로 시작하는 1~48자의 고유 영문·숫자·밑줄·하이픈입니다.")
        if (not isinstance(argv, list) or len(argv) < 2 or
                not all(isinstance(v, str) and "\x00" not in v for v in argv)):
            raise ValueError(f"{key} · args에는 명령부터 시작하는 문자열 배열이 필요합니다.")
        group = args._root_parser.commands.get(argv[0])
        p = group.commands.get(argv[1]) if group else None
        if not p or p.mode == "create" or argv[0] in {"batch", "system"}:
            raise ValueError(f"{key} · 같은 프로젝트의 단일 명령만 허용합니다. {argv[:2]}")
        try:
            parsed = p.parse_args(argv[2:])
        except (Problem, Help) as exc:
            raise Problem("job_usage", f"{key} · {exc if isinstance(exc, Problem) else '도움말은 별도로 조회하세요.'}",
                          hint=f"{p.prog} --help") from exc
        if vars(parsed).keys() & {"project", "json", "apply", "progress", "expect"}:
            raise ValueError(f"{key} · 공통 옵션은 개별 작업에서 지정할 수 없습니다.")
        out = getattr(parsed, "out", None)
        if out is not None and (not out.strip() or Path(out).name != out or out in {"..", "-"} or out.startswith("@")):
            raise ValueError(f"{key} · --out에는 경로 구분자 없는 새 파일 또는 폴더 이름을 지정하세요.")
        refs = []
        for token in argv[2:]:
            value = token.partition("=")[2] if token.startswith("--") and "=" in token else token
            if value == "-":
                raise ValueError(f"{key} · 개별 명령의 표준 입력은 파일이나 JSON으로 바꾸세요.")
            if value.startswith("@"):
                m = REFERENCE.fullmatch(value)
                if not m or m[1] not in jobs:
                    raise ValueError(f"{key} · 이전 단계 참조를 확인하세요. {value}")
                refs.append(m[1])
        jobs[key] = dict(args=parsed, refs=sorted(set(refs)), command=parsed._command, mode=p.mode)
    args._spec = raw
    args._jobs = jobs
    modifies = any(j["mode"] == "write" for j in jobs.values())
    if modifies and getattr(args, "keep_going", False):
        raise ValueError("프로젝트 변경이 있는 목록은 순서를 지키기 위해 처음 실패한 단계에서 중단합니다. --keep-going을 빼세요.")
    return "write" if modifies else "file"


def check(ctx, args):
    access = parse_jobs(args)
    plan = dict(format=FORMAT, project=ctx.project.id, cwd=str(Path.cwd()), jobs=args._spec)
    result = dict(count=len(args._jobs), changes_project=access == "write", jobs_sha256=digest(plan),
                  confirmation=digest([plan, state(ctx.project)]),
                  scope="명령 구조와 실행 순서만 확인합니다. 파일 내용·대상 ID·편집 조건은 실행 때 각각 검증합니다.")
    if args.summary:
        return dict(result, commands=Counter(j["command"] for j in args._jobs.values()),
                    modes=Counter(j["mode"] for j in args._jobs.values()))
    return dict(result, items=[dict(id=k, command=j["command"], mode=j["mode"], depends=j["refs"],
                                    **({"args": item["args"]} if args.details else {}))
                               for (k, j), item in zip(args._jobs.items(), args._spec, strict=True)])


def _save(path, body):
    encoded = (encode(body) + "\n").encode("utf-8")
    with new_output(path, encoding=None) as file:
        file.write(encoded)
    return sha256(encoded).hexdigest()


def _tree(folder, progress):
    if folder.is_symlink() or not folder.is_dir():
        raise ValueError(f"결과 폴더가 없거나 링크입니다. {folder}")
    files = {}
    for path in sorted(folder.rglob("*")):
        if path.is_symlink() or not (path.is_file() or path.is_dir()):
            raise ValueError(f"출력 파일 종류를 확인하세요. {path}")
        files[str(path.relative_to(folder))] = file_hash(path, progress) if path.is_file() else None
    return digest(files)


def _read(path):
    if path.is_symlink() or not path.is_file():
        raise ValueError(f"완료 기록이 없거나 링크입니다. {path}")
    data = read_json(path)
    if not isinstance(data, dict):
        raise ValueError(f"작업 기록이 JSON 객체가 아닙니다. {path}")
    return data


def _history(ctx, folder, expected=None):
    """Use only complete runs. An interrupted, unreceipted write must be inspected separately."""
    try:
        if folder.is_symlink() or not folder.is_dir():
            raise ValueError("작업 폴더가 없거나 링크입니다.")
        plan = _read(folder / "jobs.json")
        stamp = digest(plan)
        if (plan["format"] != FORMAT or plan["project"] != ctx.project.id
                or (expected is not None and stamp != expected)):
            raise ValueError("프로젝트나 작업 목록, 실행 위치가 다릅니다.")
        runs = sorted(p for p in folder.iterdir() if p.name != "jobs.json")
        if not runs:
            raise ValueError("완료 기록이 없습니다.")
        previous = None
        completed = {}
        ids = [j["id"] for j in plan["jobs"]]
        for n, run_dir in enumerate(runs, 1):
            if run_dir.name != f"{n:06}" or run_dir.is_symlink():
                raise ValueError(f"회차 폴더 이름을 확인하세요. {run_dir}")
            report = _read(run_dir / "report.json")
            body = {k: v for k, v in report.items() if k != "sha256"}
            if (digest(body) != report["sha256"] or report["previous"] != previous
                    or report["jobs_sha256"] != stamp or report["attempt"] != n):
                raise ValueError(f"{n}회차의 작업 기록이 바뀌었습니다.")
            previous = report["sha256"]
            if {p.name for p in run_dir.iterdir()} != {"report.json", *(r["id"] for r in report["steps"])}:
                raise ValueError(f"{n}회차에 누락되거나 등록되지 않은 작업이 있습니다.")
            for row in report["steps"]:
                key = row["id"]
                if not re.fullmatch(IDENTIFIER, key) or key not in ids:
                    raise ValueError("알 수 없는 작업 ID입니다.")
                if row["status"] in ("success", "failed"):
                    work = run_dir / key
                    if row["response"] != str(work / "response.json"):
                        raise ValueError("작업 폴더가 이동했습니다. 원래 위치에서만 대조하거나 이어서 실행하세요.")
                    if _tree(work, ctx.progress) != row["tree_sha256"]:
                        raise ValueError(f"{n}회차의 {key} 응답이나 출력이 바뀌었습니다.")
                    if row["status"] == "success":
                        completed[key] = work
        return report, completed
    except (OSError, KeyError, IndexError, TypeError, ValueError, Problem) as exc:
        raise Problem("invalid_run", str(exc), exit=5,
                      hint="미완료·변경된 기록은 재사용하지 않습니다. 프로젝트와 완료 단계를 확인하고 새 폴더에서 진행하세요.") from exc


def _folder(path):
    path = Path(path).expanduser()
    return path.parent.resolve() / path.name


def verify(ctx, args):
    folder = _folder(args.folder)
    report, completed = _history(ctx, folder)
    if args.sha256 is not None and args.sha256 != report["sha256"]:
        raise Problem("run_changed", "작업의 마지막 회차 지문이 다릅니다.", exit=5,
                      hint="완료 회차가 추가되거나 사라졌는지, 보관한 latest_sha256과 경로를 확인하세요.")
    counts = {"succeeded_count": len(completed)} if args.summary else {"succeeded": list(completed)}
    return dict(out=folder, valid=True, attempts=report["attempt"], pinned=args.sha256 is not None, **counts,
                scope="저장된 응답과 출력 지문을 확인했습니다. same_state는 카탈로그 기준입니다. 현재 영상은 project verify로 검사하세요.",
                complete=report["complete"], same_state=state(ctx.project) == report["after"],
                jobs_sha256=report["jobs_sha256"], latest_sha256=report["sha256"])


def _bind(value, completed, cache):
    if isinstance(value, list):
        return [_bind(v, completed, cache) for v in value]
    if not isinstance(value, str) or not (match := REFERENCE.fullmatch(value)):
        return value
    key, field = match.groups()
    if key not in completed:
        raise Problem("dependency", f"앞 단계가 완료되지 않았습니다. {key}", exit=4)
    if key not in cache:
        cache[key] = _read(completed[key] / "response.json")["result"]
    result = cache[key]
    try:
        for part in field.split("."):
            result = result[int(part) if part.isdigit() else part]
        if not isinstance(result, str) or not result or result == "-":
            raise ValueError
        return result
    except (KeyError, IndexError, ValueError, TypeError) as exc:
        raise ValueError(f"사용 가능한 ID 또는 경로가 아닙니다. {value}") from exc


def _step(ctx, parsed, work, completed, expected):
    cache = {}
    values = {key: _bind(value, completed, cache) for key, value in vars(parsed).items()}
    if values.get("out") is not None:
        values["out"] = str(work / "files" / values["out"])
        (work / "files").mkdir()
    if expected:
        values["expect"] = expected
    args = Namespace(**values)
    original = ctx.project
    ctx.active_run = work.parent.parent
    try:
        if args._parser.mode != "write" and not original.read_only:
            ctx.project = Project(ctx.root, read_only=True)
        ctx.checkpoint()
        return args._fn(ctx, args)
    finally:
        ctx.project = original
        ctx.active_run = None


def run(ctx, args):
    plan = dict(format=FORMAT, project=ctx.project.id, cwd=str(Path.cwd()), jobs=args._spec)
    before = state(ctx.project)
    if not ctx.project.read_only and args.confirm != digest([plan, before]):
        raise Problem("confirmation_required", "목록이나 프로젝트가 변경되었거나 확인 지문이 없습니다.",
                      hint="batch check JOBS --json으로 목록을 확인한 뒤 --confirm 값과 --apply를 함께 지정하세요.", exit=4)
    completed, previous, number = {}, None, 1
    if args.resume:
        folder = _folder(args.out)
        last, completed = _history(ctx, folder, digest(plan))
        if last["after"] != before or state(ctx.project) != before or not last.get("resumable"):
            raise Problem("state_changed", "작업 도중이나 마지막 실행 이후 프로젝트가 바뀌었습니다.",
                          hint="완료된 응답을 확인하고 남은 작업만 새 목록·새 폴더로 실행하세요.", exit=4)
        if last["complete"]:
            data = dict(out=folder, complete=True, attempt=last["attempt"], latest_sha256=last["sha256"],
                        succeeded=len(completed))
            if args.summary:
                return dict(data, reused_count=len(completed), pending_count=0, failed_count=0, failures=[])
            return dict(data, reused=list(completed), steps=[])
        previous, number = last["sha256"], last["attempt"] + 1
    else:
        folder = ctx.output(args.out)
        folder.mkdir(mode=0o700)
        _save(folder / "jobs.json", plan)
    run_dir = new_path(folder / f"{number:06}", active_run=folder)
    run_dir.mkdir()
    reused = len(completed)
    steps = []
    code = 0
    resumable = True
    observed = before
    for key, job in args._jobs.items():
        if key in completed:
            continue
        work = run_dir / key
        work.mkdir()
        row = dict(id=key, command=job["command"], before=state(ctx.project))
        try:
            if row["before"] != observed:
                raise Problem("state_changed", "단계 사이에 프로젝트가 변경되었습니다.", exit=4)
            ctx.expected_state = observed
            result = _step(ctx, job["args"], work, completed, getattr(args, "expect", None))
            observed = state(ctx.project)
            if observed != ctx.expected_state:
                raise Problem("state_changed", "작업 중 프로젝트가 변경되었습니다.",
                              details={"unverified_result": result}, exit=4)
            response = dict(ok=True, command=row["command"], result=result)
            row.update(status="success", exit=0)
        except (Exception, KeyboardInterrupt) as exc:
            observed = state(ctx.project)
            issue = classify(exc)
            response = dict(ok=False, command=row["command"], error=issue.error())
            row.update(status="failed", exit=issue.exit, error=issue.code, message=str(issue))
            code = issue.exit
        if row.get("error") == "state_changed" or observed != ctx.expected_state:
            resumable = False
        _save(work / "response.json", response)
        row.update(after=observed, response=str(work / "response.json"), tree_sha256=_tree(work, quiet))
        steps.append(row)
        if response["ok"]:
            completed[key] = work
        elif code == 130 or not resumable or not args.keep_going:
            break
    complete = len(completed) == len(args._jobs)
    pending = [k for k in args._jobs if k not in completed]
    body = dict(format=FORMAT, jobs_sha256=digest(plan), previous=previous, attempt=number, steps=steps,
                saved=now(), complete=complete, before=before, after=observed, pending=pending, resumable=resumable)
    report = run_dir / "report.json"
    stamp = digest(body)
    _save(report, dict(body, sha256=stamp))
    result = dict(out=folder, complete=complete, attempt=number, report=report, latest_sha256=stamp,
                  succeeded=len(completed), resumable=resumable)
    if args.summary:
        failed = [r for r in steps if r["status"] == "failed"]
        result.update(reused_count=reused, pending_count=len(pending), failed_count=len(failed),
                      failures=[{k: r[k] for k in ("id", "command", "exit", "error", "response")}
                                for r in failed[:5]])
    else:
        result.update(steps=steps, pending=pending)
    if not complete:
        hint = ("단계별 response.json을 확인하세요. 같은 목록과 --out에 --resume을 붙이면 성공 단계는 건너뜁니다."
                if resumable else "동시 변경으로 재개할 수 없습니다. 대상을 확인하고 남은 작업만 새 폴더에서 실행하세요.")
        raise Problem("batch_interrupted" if code == 130 else "batch_incomplete", "완료되지 않은 작업이 있습니다.",
                      hint=hint, details=result, exit=130 if code == 130 else 7 if completed else code)
    return result
