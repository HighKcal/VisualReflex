"""The public CLI wire format, command catalogue and project access boundary."""
from __future__ import annotations

import argparse
from contextlib import closing, contextmanager
import fcntl
import os
from pathlib import Path
import signal
import sqlite3
import sys

from .. import __version__
from ..project import Project
from . import annotations, batch, clocks, dataset, edit, label_write, observations, projects, review
from .common import Context, Help, Problem, classify, encode, new_path, state
from .console import render

SCHEMA = "visualreflex.cli/1"
GROUPS = {
    "project": "프로젝트 관리와 무결성 확인",
    "video": "영상 조사·가져오기·정리",
    "frame": "장별 시간·화소·물체 관측과 추출",
    "mark": "관심 구간",
    "clock": "별도 측정한 촬영 시계",
    "sync": "영상 간 시각 대응",
    "review": "검토 시트와 사건별 시각 자료",
    "edit": "영상 변형·궤적·일괄 생성과 재현",
    "label": "사건·라벨·초안·검수 이력",
    "duplicates": "중복 후보와 근거",
    "dataset": "분할·누수·구성 검사와 판본 고정",
    "release": "고정 판본·비교·내보내기·복원",
    "batch": "여러 작업의 검사와 순차 실행",
    "system": "로컬 실행 환경과 기능 목록",
}
ACCESS = {
    "standalone": "프로젝트 없이 실행",
    "read": "프로젝트 조회",
    "file": "프로젝트 조회 및 새 파일 출력",
    "write": "기존 프로젝트 변경 · --apply 필요",
    "create": "새 프로젝트 생성 · --apply 필요",
    "batch": "새 작업 기록 생성 · 변경이 포함되면 --confirm과 --apply 필요",
}
COMMON = {
    "project": (("-p", "--project"), dict(metavar="DIR", help="프로젝트 폴더")),
    "json": (("--json",), dict(action="store_true", help="성공·실패를 표준 출력 한 줄 JSON으로 받기")),
    "apply": (("--apply",), dict(action="store_true", help="프로젝트 변경을 명시적으로 실행")),
    "expect": (("--expect",), dict(metavar="STATE", help="project.state가 같은 경우만 실행")),
    "progress": (("--progress",), dict(action="store_true", help="표준 오류에 진행 표시")),
}


class ShowHelp(argparse.Action):
    def __call__(self, parser, namespace, values, option_string=None):
        raise Help(parser)


class Parser(argparse.ArgumentParser):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, allow_abbrev=False, add_help=False,
                         formatter_class=argparse.RawDescriptionHelpFormatter, **kwargs)
        self.commands = {}
        self.mode = None
        self.example = ""
        self.add_argument("-h", "--help", action=ShowHelp, nargs=0, help="도움말")
        group = self.add_argument_group("공통 옵션")
        for flags, kwargs in COMMON.values():
            group.add_argument(*flags, default=argparse.SUPPRESS, **kwargs)
        self.set_defaults(_parser=self)

    def error(self, message):
        hint = f"{self.prog} --help 로 형식과 예시를 확인하세요."
        for verb in ("info", "show", "status"):
            if verb in self.commands:
                hint = f"상세 조회 명령은 {self.prog} {verb} 입니다. " + hint
                break
        raise Problem("usage", message, hint=hint)

    def child(self, name, summary, **kwargs):
        if not self.commands:
            self.subs = self.add_subparsers(title="명령", metavar="COMMAND")
        parser = self.subs.add_parser(name, help=summary, **kwargs)
        self.commands[name] = parser
        parser.summary = summary
        return parser

    def describe(self):
        result = dict(usage=self.format_usage().strip(), description=self.description,
                      mode=self.mode, options=[])
        if self.example:
            result["example"] = self.example
        if self.commands:
            result["commands"] = {k: dict(summary=p.summary, mode=p.mode) for k, p in self.commands.items()}
        for action in self._actions:
            if isinstance(action, argparse._SubParsersAction) or action.help == argparse.SUPPRESS:
                continue
            field = dict(flags=action.option_strings or [action.dest], help=action.help, required=action.required)
            if action.choices:
                field["choices"] = list(action.choices)
            if action.default is not None and action.default != argparse.SUPPRESS:
                field["default"] = action.default
            if action.nargs is not None:
                field["nargs"] = action.nargs
            result["options"].append(field)
        return result


def environment(ctx, args):
    import av
    import cv2
    import numpy
    import sqlite3

    return dict(studio=__version__, schema=SCHEMA, python=sys.version.split()[0],
                av=av.__version__, opencv=cv2.__version__, numpy=numpy.__version__,
                sqlite=sqlite3.sqlite_version, ffmpeg=av.library_versions,
                coordinates="표시 픽셀, 점은 픽셀 중심, 박스는 좌상단 경계 x,y,w,h",
                timeline="순번은 0 시작, 구간은 [start, stop), 시간은 분수 초")


def commands(ctx, args):
    items = []
    for key, group in args._root_parser.commands.items():
        if args.group and key != args.group:
            continue
        for name, p in group.commands.items():
            if not args.query or args.query.casefold() in (key + " " + name + " " + p.summary).casefold():
                items.append(dict(command=key + " " + name, mode=p.mode, summary=p.summary))
    return dict(count=len(items), items=items)


def catalogue():
    root = Parser(prog="vr", description="VisualReflex Studio · 로컬 영상 연구 도구\n"
                  "숫자 순번은 0부터, 구간은 [start, stop)입니다. 사용 예는 각 명령의 --help를 보세요.",
                  epilog="scripts/vr -p DIR --json project status\nscripts/vr review --help")
    root.add_argument("--version", action="store_true", help="Studio 버전과 CLI 형식")
    def add(name, summary, handler, *, mode="read", description="", example=""):
        group, verb = name.split()
        if group not in root.commands:
            root.child(group, GROUPS[group], description=GROUPS[group] + " · 각 명령 뒤에 --help를 붙이세요.")
        p = root.commands[group].child(verb, summary, description=(description or summary) + "\n" + ACCESS[mode],
                                       epilog=(f"예시\n  scripts/vr {example}" if example else None))
        p.mode, p.example = mode, example
        p.set_defaults(_fn=handler, _command=name)
        return p

    for module in (projects, observations, clocks, review, edit, annotations, label_write, dataset):
        module.register(add)
    batch.register(add, root)
    add("system info", "실행 환경, 시각·좌표 단위", environment, mode="standalone")
    p = add("system commands", "명령별 용도와 변경 범위 검색", commands, mode="standalone")
    p.add_argument("--group", choices=GROUPS, help="명령 그룹")
    p.add_argument("--query", help="명령 이름 또는 설명에 포함된 단어")
    p.set_defaults(_root_parser=root)
    return root


@contextmanager
def _access(ctx, mode, apply, expected):
    root = ctx.root
    if mode in ("create", "write") and not apply:
        raise Problem("apply_required", "프로젝트 변경에는 --apply가 필요합니다.",
                      hint="대상과 변경 내용을 검토하세요. 실행할 때만 --apply를 추가합니다.")
    if root is None and mode != "standalone":
        raise Problem("project_required", "대상 프로젝트가 필요합니다.", hint="-p DIR로 폴더를 지정하세요.")
    if mode in ("standalone", "create"):
        if expected is not None:
            raise ValueError("--expect는 기존 프로젝트에만 사용할 수 있습니다.")
        yield None, None
        return
    fd = None
    try:
        if mode == "write":
            fd = os.open(root, os.O_DIRECTORY | os.O_RDONLY)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise Problem("busy", "이 프로젝트에 다른 CLI 변경 작업이 진행 중입니다.",
                              hint="작업 완료 후 project status를 다시 조회하세요.", exit=4) from exc
        project = Project(root, read_only=True)
        before = state(project)
        if expected is not None and expected != before:
            raise Problem("state_changed", "읽은 후 프로젝트가 변경되었습니다.",
                          hint="상태와 작업 대상을 다시 확인한 뒤 새 project.state를 사용하세요.", exit=4)
        if mode != "write":
            yield project, before
            return
        # Keep WAL open between short writes without holding a transaction. Otherwise SQLite
        # checkpoints on last writer close and our own state token immediately becomes stale.
        with closing(sqlite3.connect(project.db_path.as_uri() + "?mode=ro", uri=True)) as observer:
            observer.execute("PRAGMA journal_mode").fetchone()
            project = Project(root, checkpoint=ctx.write_checkpoint, after_commit=ctx.committed)
            ctx.expected_state = before
            yield project, before
    finally:
        if fd is not None:
            os.close(fd)


def _report(phase, count, total):
    print(f"{phase} · {count}/{total}", file=sys.stderr, flush=True)


def invoke(ctx, args, envelope):
    mode = args._parser.mode
    if mode == "batch":
        mode = batch.parse_jobs(args)
    with _access(ctx, mode, getattr(args, "apply", False), getattr(args, "expect", None)) as (project, before):
        ctx.checkpoint()
        if mode == "create":
            ctx.root = new_path(ctx.root)
        ctx.project = project
        result = args._fn(ctx, args)
        if ctx.project:
            current = state(ctx.project)
            envelope["project"] = dict(id=ctx.project.id, name=ctx.project.name, path=ctx.project.root, state=current)
            if (mode in ("read", "file") and before != current) or (mode == "write" and current != ctx.expected_state):
                raise Problem("state_changed", "작업 중 프로젝트가 변경되었습니다.",
                              hint="이 결과의 사용을 보류하고 작업이 끝난 뒤 새 경로로 다시 확인하세요.",
                              details={"unverified_result": result}, exit=4)
        return result


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    machine = "--json" in argv
    response = dict(schema=SCHEMA, command=None)
    handlers = {}
    try:
        parser = catalogue()
        args = parser.parse_args(argv)
        if getattr(args, "version", False) is True:
            response.update(ok=True, command="version", result=dict(studio=__version__, schema=SCHEMA))
        else:
            if not args._parser.mode:
                raise Help(args._parser)
            response["command"] = args._command
            root = Path(args.project).expanduser().absolute() if hasattr(args, "project") else None
            ctx = Context(root, _report if getattr(args, "progress", False) else None)

            def cancel(signum, frame):
                ctx.cancelled = True

            for signum in (signal.SIGINT, signal.SIGTERM):
                handlers[signum] = signal.signal(signum, cancel)
            result = invoke(ctx, args, response)
            response.update(ok=True, result=result)
        output = encode(response) if machine else render(response["command"], response["result"])
    except Help as help_request:
        selected = help_request.args[0]
        response.update(command="help", ok=True, result=selected.describe())
        output = encode(response) if machine else selected.format_help().rstrip()
    except (Exception, KeyboardInterrupt) as exc:
        issue = classify(exc)
        response.update(ok=False, error=issue.error())
        if machine:
            print(encode(response))
        else:
            print(f"{issue.code} · {issue}\n{issue.hint}", file=sys.stderr)
            if issue.details is not None:
                print(encode(issue.details, pretty=True), file=sys.stderr)
        return issue.exit
    finally:
        for signum, handler in handlers.items():
            signal.signal(signum, handler)
    print(output)
    return 0
