"""Local sequential jobs. Only parsed Studio commands run. Receipts are append-only."""
from __future__ import annotations

from argparse import Namespace
from collections import Counter
from hashlib import sha256
from pathlib import Path
import re
import stat

from ..dataset import digest
from ..media import check_files, file_hash, file_identity, quiet, stat_identity
from ..project import Project, batch_destination, new_output, now
from . import batch_inputs as inputs
from .common import Help, Problem, classify, encode, new_path, read_json, state

FORMAT = "visualreflex.batch/2"
LEGACY = "visualreflex.batch/1"
MAX_JOBS = 256
IDENTIFIER = r"[a-zA-Z][a-zA-Z0-9_-]{0,47}"
REFERENCE = re.compile(rf"@({IDENTIFIER})\.(id|asset|source|manifest|manifest_sha256|out|queue|version|items\.[0-9]+\.id)")
EXAMPLES = {
    "check": """-p DIR batch check '[{"id":"v","args":["video","info","VIDEO"]}]'""",
    "run": "-p DIR batch run JOBS.json --out NEW --confirm SHA256",
    "verify": "-p DIR batch verify RUN --sha256 LATEST_SHA256",
}


def register(add, root):
    for name, summary, fn, mode in (
        ("check", "작업 순서·변경 권한 검사와 외부 입력 SHA-256 확인", check, "read"),
        ("run", "한 프로젝트에서 순차 실행하고 단계별 응답과 지문 보관", run, "batch"),
        ("verify", "작업 기록·응답·출력 파일 지문 재검사", verify, "read"),
    ):
        detail = ("회차 지문은 batch run의 latest_sha256입니다." if name == "verify" else
                  "단계 인수에서 앞 단계 결과를 @ID.필드로 참조합니다. "
                  "예를 들어 @clip.items.0.id는 clip 단계의 첫 영상 ID입니다.\n"
                  "변경 전 batch check JOBS.json --details로 대상과 입력을 확인하세요.")
        p = add("batch " + name, summary, fn, mode=mode,
                description=f"{summary}.\n{detail}\n목록 예제와 복구는 research-app/docs/BATCH.md를 참고하세요.",
                example=EXAMPLES[name])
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
            p.add_argument("--confirm", help="batch check의 confirmation 대조. 변경 작업은 --apply와 함께 필수")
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
        if not p or p.mode == "create" or " ".join(argv[:2]) not in inputs.ALLOWED:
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


def _plan(ctx, args):
    plan = dict(format=FORMAT, project=ctx.project.id, cwd=str(Path.cwd()), jobs=args._spec)
    records = inputs.capture(args, ctx.progress)
    return plan, records, inputs.describe(records)


def check(ctx, args):
    access = parse_jobs(args)
    plan, records, info = _plan(ctx, args)
    result = dict(count=len(args._jobs), changes_project=access == "write", jobs_sha256=digest(plan),
                  confirmation=digest([plan, state(ctx.project), info["inputs_sha256"]]), **info,
                  scope="외부 입력 지문과 작업 순서를 확인합니다. 누락된 경로·빈 목록은 unavailable을 확인하세요. "
                        "대상 ID·편집 조건·파일 형식은 단계 실행 때 검증합니다.")
    if args.summary:
        return dict(result, commands=Counter(j["command"] for j in args._jobs.values()),
                    modes=Counter(j["mode"] for j in args._jobs.values()))
    if args.details:
        result["inputs"] = records
    return dict(result, items=[dict(id=k, command=j["command"], mode=j["mode"], depends=j["refs"],
                                    **({"args": item["args"]} if args.details else {}))
                               for (k, j), item in zip(args._jobs.items(), args._spec, strict=True)])


def _save(path, body):
    encoded = (encode(body) + "\n").encode("utf-8")
    with new_output(path, encoding=None) as file:
        file.write(encoded)
    return sha256(encoded).hexdigest()


def _tree(folder, progress, stamps=None, expected=None):
    files = {}
    if stamps is not None:
        stamps[folder] = file_identity(folder)
    for path in inputs.tree_members(folder):
        info = path.lstat()
        if not (stat.S_ISREG(info.st_mode) or stat.S_ISDIR(info.st_mode)):
            raise ValueError(f"출력 파일 종류를 확인하세요. {path}")
        if stamps is not None:
            stamps[path] = stat_identity(info)
        files[str(path.relative_to(folder))] = file_hash(path, progress) if stat.S_ISREG(info.st_mode) else None
    if expected and any(files.get(k) != v for k, v in expected.items()):
        raise Problem("invalid_run", f"응답 또는 생성 파일이 저장 중 변경되거나 사라졌습니다. {folder}", exit=5,
                      hint="실제 저장한 결과를 확인하고 남은 작업만 새 폴더에 실행하세요.")
    return digest(files)


def _unchanged(stamps):
    try:
        check_files(stamps)
    except (ValueError, OSError) as exc:
        raise Problem("invalid_run", f"검사 도중 작업 기록이 변경되었습니다. {exc}", exit=5,
                      hint="완료한 단계와 출력을 따로 대조한 뒤 남은 작업을 재검사하세요.") from exc


def _read(path):
    if path.is_symlink() or not path.is_file():
        raise ValueError(f"완료 기록이 없거나 링크입니다. {path}")
    data = read_json(path)
    if not isinstance(data, dict):
        raise ValueError(f"작업 기록이 JSON 객체가 아닙니다. {path}")
    return data


def _report(run_dir, ids):
    path = run_dir / "report.json"
    if path.is_file():
        return _read(path)
    started = [key for key in ids if (run_dir / key).is_dir()]
    missing = [key for key in started if not (run_dir / key / "response.json").is_file()]
    raise Problem("invalid_run", f"{run_dir.name}회차의 완료 기록이 없습니다. {path}", exit=5,
                  details=dict(resumable=False, unverified_steps=started, missing_responses=missing),
                  hint="응답을 남기기 전에 등록이 끝났을 수 있습니다. project verify와 각 작업의 실제 이력을 "
                       "대조한 뒤 미처리 단계만 batch check하고 새 폴더에서 실행하세요.")


def _history(ctx, folder, expected=None):
    """Use only complete runs. An interrupted, unreceipted write must be inspected separately."""
    try:
        if folder.is_symlink() or not folder.is_dir():
            raise ValueError("작업 폴더가 없거나 링크입니다.")
        stamps = {p: file_identity(p) for p in (folder, folder / "jobs.json")}
        plan = _read(folder / "jobs.json")
        stamp = digest(plan)
        version = plan["format"]
        if version not in (FORMAT, LEGACY):
            raise ValueError(f"지원하지 않는 작업 기록 형식입니다. {version}")
        if expected is not None and version == LEGACY:
            raise ValueError("구판 기록에는 외부 입력 지문이 없습니다. batch check 후 새 폴더에서 실행하세요.")
        if plan["project"] != ctx.project.id or (expected is not None and stamp != expected):
            raise ValueError("프로젝트나 작업 목록, 실행 위치가 다릅니다.")
        runs = sorted(p for p in folder.iterdir() if p.name != "jobs.json")
        if not runs:
            raise ValueError("완료 기록이 없습니다.")
        report = None
        frozen = {"$jobs"}
        completed = {}
        ids = [j["id"] for j in plan["jobs"]]
        if not ids or len(ids) != len(set(ids)) or not all(re.fullmatch(IDENTIFIER, key) for key in ids):
            raise ValueError("유효한 작업 ID가 필요합니다.")
        for n, run_dir in enumerate(runs, 1):
            if run_dir.name != f"{n:06}" or run_dir.is_symlink():
                raise ValueError(f"회차 폴더 이름을 확인하세요. {run_dir}")
            prior = report
            previous = prior["sha256"] if prior else None
            stamps[run_dir] = file_identity(run_dir)
            report_file = run_dir / "report.json"
            if report_file.is_file():
                stamps[report_file] = file_identity(report_file)
            report = _report(run_dir, ids)
            if report_file not in stamps:
                raise ValueError("실행 중인 회차입니다. 완료 후 확인하세요.")
            body = {k: v for k, v in report.items() if k != "sha256"}
            if (digest(body) != report["sha256"] or report["previous"] != previous
                    or report["format"] != version or report["jobs_sha256"] != stamp or report["attempt"] != n):
                raise ValueError(f"{n}회차의 작업 기록이 바뀌었습니다.")
            if version == FORMAT:
                records = report["inputs"]
                if (not isinstance(records, dict) or records.keys() - {"$jobs", *ids}
                        or digest(records) != report["inputs_sha256"]):
                    raise ValueError(f"{n}회차의 입력 지문이 다릅니다.")
                changes = inputs.changes(prior["inputs"], records) if prior else []
                if report["changed_inputs"] != changes or frozen.intersection(changes):
                    raise ValueError(f"{n}회차의 재사용 입력이나 변경 목록이 다릅니다.")
                if prior and (not prior["resumable"] or prior["complete"] or report["before"] != prior["after"]):
                    raise ValueError(f"{n}회차의 재개 조건이 이전 기록과 다릅니다.")
            if {p.name for p in run_dir.iterdir()} != {"report.json", *(r["id"] for r in report["steps"])}:
                raise ValueError(f"{n}회차에 누락되거나 등록되지 않은 작업이 있습니다.")
            pending = [key for key in ids if key not in completed]
            if not report["steps"] or [r["id"] for r in report["steps"]] != pending[:len(report["steps"])]:
                raise ValueError(f"{n}회차의 실행 순서를 확인하세요.")
            for row in report["steps"]:
                key = row["id"]
                if row["status"] not in ("success", "failed"):
                    raise ValueError("알 수 없는 작업 상태입니다.")
                work = run_dir / key
                if row["response"] != str(work / "response.json"):
                    raise ValueError("작업 폴더가 이동했습니다. 원래 위치에서만 대조하거나 이어서 실행하세요.")
                if _tree(work, ctx.progress, stamps) != row["tree_sha256"]:
                    raise ValueError(f"{n}회차의 {key} 응답이나 출력이 바뀌었습니다.")
                if row["status"] == "success":
                    completed[key] = (work, row["tree_sha256"])
                if key in completed or row["before"] != row["after"]:
                    frozen.add(key)
            pending = [key for key in ids if key not in completed]
            if report["pending"] != pending or report["complete"] is not (not pending):
                raise ValueError(f"{n}회차의 미완료 작업 목록이 다릅니다.")
        _unchanged(stamps)
        return report, completed, frozen, stamps
    except (OSError, KeyError, IndexError, TypeError, ValueError, Problem) as exc:
        if isinstance(exc, Problem) and exc.code == "invalid_run":
            raise
        raise Problem("invalid_run", str(exc), exit=5,
                      hint="미완료·변경된 기록은 재사용하지 않습니다. 프로젝트와 완료 단계를 확인하고 새 폴더에서 진행하세요.") from exc


def _folder(path):
    path = Path(path).expanduser()
    return path.parent.resolve() / path.name


def verify(ctx, args):
    folder = _folder(args.folder)
    report, completed, frozen, stamps = _history(ctx, folder)
    if args.sha256 is not None and args.sha256 != report["sha256"]:
        raise Problem("run_changed", "작업의 마지막 회차 지문이 다릅니다.", exit=5,
                      hint="완료 회차가 추가되거나 사라졌는지, 보관한 latest_sha256과 경로를 확인하세요.")
    counts = {"succeeded_count": len(completed)} if args.summary else {"succeeded": list(completed)}
    same_state = state(ctx.project) == report["after"]
    comparison = dict(same_inputs=None, inputs_sha256=None, resumable=False)
    if report["format"] == FORMAT:
        comparison["inputs_sha256"] = report["inputs_sha256"]
        try:
            inputs.require_layout(report["inputs"], frozen)
            comparison.update(inputs.compare(report["inputs"], ctx.progress))
            changed = comparison["changed_inputs"]
            comparison["resumable"] = bool(report["resumable"] and same_state and not frozen.intersection(changed))
            if args.summary:
                comparison["changed_inputs"] = changed[:5]
        except (OSError, Problem, ValueError) as exc:
            comparison.update(same_inputs=False, input_error=str(exc))
            if isinstance(exc, Problem) and exc.hint:
                comparison["hint"] = exc.hint
        except (KeyError, TypeError, AttributeError) as exc:
            raise Problem("invalid_run", "회차의 외부 입력 기록 형식이 잘못됐습니다.", exit=5) from exc
        if not comparison["same_inputs"] and "hint" not in comparison:
            comparison["hint"] = "외부 입력이 바뀌었거나 읽을 수 없습니다. 사용 전 batch check --details로 대조하세요."
    _unchanged(stamps)
    return dict(out=folder, valid=True, attempts=report["attempt"], pinned=args.sha256 is not None, **counts,
                format=report["format"], **comparison,
                scope="valid는 응답과 출력, same_inputs는 외부 입력(구판은 null), same_state는 카탈로그 기준입니다. "
                      "현재 영상은 project verify로 검사하세요.",
                complete=report["complete"], same_state=same_state,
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
        cache[key] = _read(completed[key][0] / "response.json")["result"]
    result = cache[key]
    try:
        for part in field.split("."):
            result = result[int(part) if part.isdigit() else part]
        if not isinstance(result, str) or not result or result == "-":
            raise ValueError
        return result
    except (KeyError, IndexError, ValueError, TypeError) as exc:
        raise ValueError(f"사용 가능한 ID 또는 경로가 아닙니다. {value}") from exc


def _step(ctx, job, work, completed, expected, records, outputs):
    parsed = job["args"]
    stamps = {}

    def check_receipt(key):
        folder, receipt = completed[key]
        if _tree(folder, ctx.progress, stamps) != receipt:
            raise Problem("inputs_changed", f"앞 단계의 응답이나 출력이 바뀌었습니다. {key}", exit=4)

    for key in job["refs"]:
        if key in completed:
            check_receipt(key)

    def guard():
        inputs.guard(records)
        try:
            check_files(stamps)
        except (OSError, ValueError) as exc:
            raise Problem("inputs_changed", f"앞 단계의 응답이나 출력이 바뀌었습니다. {exc}", exit=4) from exc

    cache = {}
    values = {key: _bind(value, completed, cache) for key, value in vars(parsed).items()}
    for value, path in inputs.bound_paths(parsed, values):
        # A verification step may forward the path made by an earlier producer.
        for key, (folder, _) in completed.items():
            if path.is_relative_to(folder / "files"):
                if path not in stamps:
                    check_receipt(key)
                break
        else:
            raise Problem("unverified_path", f"입력 경로 참조에는 앞 단계가 만든 파일을 지정하세요. {value}", exit=4)
        if path not in stamps:
            raise Problem("unverified_path", f"생성 기록에 없는 경로입니다. {value}", exit=4)
    if values.get("out") is not None:
        values["out"] = str(work / "files" / values["out"])
        (work / "files").mkdir()
    if expected:
        values["expect"] = expected
    args = Namespace(**values)
    original = ctx.project
    ctx.active_run = work.parent.parent
    ctx.check_inputs = guard
    try:
        if args._parser.mode != "write" and not original.read_only:
            ctx.project = Project(ctx.root, read_only=True)
        ctx.checkpoint()
        guard()
        try:
            result = args._fn(ctx, args)
            if values.get("out") is not None:
                folder = work / "files"
                outputs[folder] = file_identity(folder)
                outputs.update((path, file_identity(path)) for path in inputs.tree_members(folder))
        except Exception as exc:
            if isinstance(exc, Problem) and exc.code == "inputs_changed":
                raise
            try:
                guard()
            except Problem as changed:
                changed.details = dict(step_error=classify(exc).error())
                raise changed from exc
            raise
        try:
            guard()
        except Problem as changed:
            changed.details = dict(unverified_result=result)
            raise
        return result
    finally:
        ctx.check_inputs = None
        ctx.project = original
        ctx.active_run = None


def run(ctx, args):
    with batch_destination(_folder(args.out)):
        return _run(ctx, args)


def _run(ctx, args):
    before = state(ctx.project)
    plan, records, info = _plan(ctx, args)
    if ((not ctx.project.read_only or args.confirm is not None)
            and args.confirm != digest([plan, before, info["inputs_sha256"]])):
        raise Problem("confirmation_required", "작업 목록·외부 입력·프로젝트가 변경되었거나 확인 지문이 없습니다.",
                      hint="batch check JOBS --details --json으로 입력을 다시 확인하고 새 --confirm을 지정하세요. "
                           "변경 작업에는 --apply도 필요합니다.", details=info, exit=4)
    completed, previous, number = {}, None, 1
    changes = []
    if args.resume:
        folder = _folder(args.out)
        last, completed, frozen, stamps = _history(ctx, folder, digest(plan))
        inputs.require_layout(last["inputs"], frozen)
        inputs.guard(records)
        _unchanged(stamps)
        changes = inputs.changes(last["inputs"], records)
        blocked = frozen.intersection(changes)
        failed = {row["id"] for row in last["steps"] if row.get("error") == "not_found"}
        if not args.confirm:
            blocked.update(k for k in changes if k not in failed or not inputs.restored(
                last["inputs"].get(k, []), records.get(k, [])))
        if blocked:
            raise Problem("inputs_changed", "재사용하려는 단계 또는 확인하지 않은 외부 입력이 변경되었습니다.",
                          hint="batch check JOBS --details로 다시 검사하세요. 이미 성공하거나 저장한 단계의 "
                               "입력이 바뀌었다면 결과를 대조하고 남은 작업만 새 폴더에서 실행하세요.",
                          details=dict(input_changes=len(changes), changed_inputs=changes[:5] if args.summary else changes,
                                       blocked=sorted(blocked)[:5] if args.summary else sorted(blocked), **info), exit=4)
        if last["after"] != before or state(ctx.project) != before or not last.get("resumable"):
            raise Problem("state_changed", "실행 중 변경을 감지했거나 마지막 실행 이후 프로젝트가 바뀌었습니다.",
                          hint="완료된 응답을 확인하고 남은 작업만 새 목록·새 폴더로 실행하세요.", exit=4)
        if last["complete"]:
            data = dict(out=folder, complete=True, attempt=last["attempt"], latest_sha256=last["sha256"],
                        report=folder / f'{last["attempt"]:06}' / "report.json",
                        succeeded=len(completed), resumable=True, input_changes=0, changed_inputs=[], **info)
            if args.summary:
                return dict(data, reused_count=len(completed), pending_count=0, failed_count=0, failures=[])
            return dict(data, reused=list(completed), steps=[], pending=[])
        previous, number = last["sha256"], last["attempt"] + 1
    else:
        folder = ctx.output(args.out)
        folder.mkdir(mode=0o700)
        jobs_file = folder / "jobs.json"
        expected = _save(jobs_file, plan)
        stamps = {jobs_file: file_identity(jobs_file)}
        if file_hash(jobs_file, quiet) != expected:
            raise Problem("invalid_run", "저장한 작업 목록이 변경되었습니다.", exit=5)
    run_dir = new_path(folder / f"{number:06}", active_run=folder)
    run_dir.mkdir()
    stamps[folder] = file_identity(folder)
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
        outputs = {}
        row = dict(id=key, command=job["command"], before=state(ctx.project))
        try:
            if row["before"] != observed:
                raise Problem("state_changed", "단계 사이에 프로젝트가 변경되었습니다.", exit=4)
            ctx.expected_state = observed
            result = _step(ctx, job, work, completed, getattr(args, "expect", None), records, outputs)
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
        if row.get("error") in ("state_changed", "inputs_changed") or observed != ctx.expected_state:
            resumable = False
        expected = {"response.json": _save(work / "response.json", response)}
        if response["ok"] and row["command"] == "edit plan" and result.get("queue"):
            expected[str(result["queue"].relative_to(work))] = result["queue_sha256"]
        row.update(after=observed, response=str(work / "response.json"),
                   tree_sha256=_tree(work, quiet, stamps, expected))
        _unchanged(outputs)
        steps.append(row)
        if response["ok"]:
            completed[key] = (work, row["tree_sha256"])
        elif code == 130 or not resumable or not args.keep_going:
            break
    complete = len(completed) == len(args._jobs)
    pending = [k for k in args._jobs if k not in completed]
    publication = {}
    if complete:
        # A large output may take time to hash even after the last command has returned.
        try:
            inputs.guard(records)
        except Problem as exc:
            resumable = False
            publication["publication_error"] = exc.error()
    _unchanged(stamps)
    body = dict(format=FORMAT, jobs_sha256=digest(plan), previous=previous, attempt=number, steps=steps,
                inputs=records, inputs_sha256=info["inputs_sha256"], changed_inputs=changes,
                saved=now(), complete=complete, before=before, after=observed, pending=pending,
                resumable=resumable, **publication)
    report = run_dir / "report.json"
    stamp = digest(body)
    if _save(report, dict(body, sha256=stamp)) != file_hash(report, quiet):
        raise Problem("invalid_run", "저장한 회차 기록이 변경되었습니다.", exit=5)
    _unchanged(stamps)
    result = dict(out=folder, complete=complete, attempt=number, report=report, latest_sha256=stamp,
                  succeeded=len(completed), resumable=resumable, **info, **publication,
                  input_changes=len(changes), changed_inputs=changes[:5] if args.summary else changes)
    if args.summary:
        failed = [r for r in steps if r["status"] == "failed"]
        result.update(reused_count=reused, pending_count=len(pending), failed_count=len(failed),
                      failures=[{k: r[k] for k in ("id", "command", "exit", "error", "response")}
                                for r in failed[:5]])
    else:
        result.update(steps=steps, pending=pending)
    if publication:
        raise Problem("inputs_changed", "단계 완료 후 결과를 저장하는 동안 외부 입력이 변경되었습니다.",
                      hint="등록 내역과 batch verify 결과를 대조하세요. 같은 회차는 재사용할 수 없습니다.", details=result, exit=4)
    if not complete:
        hint = ("단계별 response.json을 확인하세요. 같은 목록과 --out에 --resume을 붙이면 성공 단계는 건너뜁니다."
                if resumable else "실행 중 변경으로 재개할 수 없습니다. 저장 결과 확인 후 남은 작업만 batch check하고 새 폴더에서 실행하세요.")
        raise Problem("batch_interrupted" if code == 130 else "batch_incomplete", "완료되지 않은 작업이 있습니다.",
                      hint=hint, details=result, exit=130 if code == 130 else 7 if completed else code)
    return result
