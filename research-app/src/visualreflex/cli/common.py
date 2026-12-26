"""Boundary checks shared by the terminal commands. No Qt event loop."""
from __future__ import annotations

from dataclasses import asdict, is_dataclass
from fractions import Fraction
from hashlib import sha256
import json
from pathlib import Path
import re
import signal
import sqlite3
import sys
from threading import current_thread, main_thread
import time
import unicodedata
import zlib

from ..audit import verify_lineage
from ..media import Cancelled
from ..project import Conflict, IntegrityError, Project, ProjectBusy, managed_output
from ..releases import parse_json, versions


class Help(Exception):
    """Return help instead of exiting or executing a partially parsed job."""


class Problem(Exception):
    def __init__(self, code, message, *, hint="", details=None, exit=2):
        super().__init__(message)
        self.code = code
        self.hint = hint
        self.details = details
        self.exit = exit

    def error(self):
        result = dict(code=self.code, message=str(self), hint=self.hint)
        if self.details is not None:
            result["details"] = self.details
        return result


def classify(error):
    if isinstance(error, Problem):
        return error
    if isinstance(error, (KeyboardInterrupt, Cancelled)):
        return Problem("cancelled", "실행을 중단했습니다.",
                       hint="완료한 항목은 유지됩니다. 목록과 검증 결과를 확인한 뒤 재시도하세요.", exit=130)
    message = str(error) or type(error).__name__
    if isinstance(error, ProjectBusy):
        return Problem("busy", message, hint="잠금이 풀린 뒤 project status와 변경 대상을 확인하세요.", exit=4)
    if isinstance(error, Conflict):
        return Problem("state_changed", message, hint="최신 상태와 변경 대상을 다시 확인하세요.", exit=4)
    if isinstance(error, FileNotFoundError):
        return Problem("not_found", message, hint="입력 경로와 출력 상위 폴더의 존재 여부를 확인하세요.", exit=3)
    if isinstance(error, FileExistsError):
        return Problem("already_exists", message, hint="기존 내용을 확인하고 새 출력 경로를 지정하세요.", exit=4)
    if isinstance(error, sqlite3.OperationalError) and "locked" in message:
        return Problem("busy", message, hint="다른 쓰기 작업이 끝나면 상태를 확인하고 재시도하세요.", exit=4)
    if getattr(error, "sqlite_errorcode", None) == sqlite3.SQLITE_FULL:
        return Problem("io_error", message, hint="여유 공간을 확보하고 project verify로 반영된 항목을 대조하세요.", exit=6)
    if isinstance(error, sqlite3.OperationalError) and "readonly" in message:
        return Problem("recovery_required", message, exit=5,
                       hint="접근 권한을 확인하세요. 비정상 종료 후라면 모든 작업을 닫고 "
                            "-p NEW project rescue OLD --apply로 사본에서 복구하세요.")
    if isinstance(error, (sqlite3.DatabaseError, KeyError, IntegrityError, zlib.error)):
        return Problem("invalid_project", message, hint="project verify와 보관본을 대조하세요.", exit=5)
    if isinstance(error, (ValueError, OverflowError, ZeroDivisionError)):
        return Problem("invalid_input", message, hint="해당 명령의 --help와 입력 자료를 확인하세요.")
    if isinstance(error, OSError):
        return Problem("io_error", message, hint="입력 파일, 접근 권한, 저장 공간을 확인하세요.", exit=6)
    return Problem("processing_failed", f"{type(error).__name__} · {message}",
                   hint="입력 형식과 작업 결과를 확인하고 오류가 반복되면 명령과 버전을 기록하세요.", exit=6)


def _wire(value):
    if isinstance(value, (Fraction, Path)):
        return str(value)
    if is_dataclass(value):
        return asdict(value)
    if isinstance(value, (set, frozenset)):
        return sorted(value)
    raise TypeError(f"JSON으로 표현할 수 없는 값입니다. {type(value).__name__}")


def encode(value, pretty=False):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, default=_wire,
                      indent=2 if pretty else None, separators=None if pretty else (",", ":"))


def _stdin():
    """Interrupt a blocked pipe immediately. Never throw signals into a database commit."""
    def stop(signum, frame):
        raise Cancelled("표준 입력 중단")

    old = {}
    try:
        if current_thread() is main_thread():
            for signum in (signal.SIGINT, signal.SIGTERM):
                old[signum] = signal.signal(signum, stop)
        return sys.stdin.read()
    finally:
        for signum, handler in old.items():
            signal.signal(signum, handler)


def event_text_file(value):
    return value.lower().endswith(".txt") and not value.lstrip().startswith("[")


def read_json(value):
    """Read a single strict JSON document from a literal, UTF-8 file, or explicit stdin."""
    text = str(value)
    if text == "-":
        text = _stdin()
    elif not text.lstrip().startswith(("{", "[")):
        text = Path(text).expanduser().read_text(encoding="utf-8-sig")
    try:
        data = parse_json(text)
        # JSON exponents can also overflow to non-finite floats.
        json.dumps(data, allow_nan=False)
        return data
    except json.JSONDecodeError as error:
        raise Problem("invalid_json", f"JSON {error.lineno}행 {error.colno}열 · {error.msg}",
                      hint="UTF-8 JSON 문서 또는 파일 경로를 지정하세요. 표준 입력은 - 로 지정합니다.") from error


def pagination(parser, default=25):
    parser.add_argument("--offset", type=int, default=0, help="처음 건너뛸 수 (기본 0)")
    parser.add_argument("--limit", type=int, default=default, help=f"한 번에 반환할 수 (1~1000, 기본 {default})")


def page(items, args):
    if not 1 <= args.limit <= 1000 or args.offset < 0:
        raise ValueError("--limit은 1~1000, --offset은 0 이상입니다.")
    if not hasattr(items, "__getitem__"):
        items = list(items)
    end = args.offset + args.limit
    return dict(total=len(items), offset=args.offset, items=items[args.offset:end],
                next_offset=end if end < len(items) else None)


def frame_range(parser):
    parser.add_argument("--start", type=int, help="첫 순번 (0 시작, 포함)")
    parser.add_argument("--stop", type=int, help="끝 경계 (제외, 기본은 전체 장수)")


def span(args, total):
    a = args.start if args.start is not None else 0
    b = args.stop if args.stop is not None else total
    if not 0 <= a < b <= total:
        raise Problem("invalid_range", f"구간 [{a}, {b})이 전체 {total}장 범위와 맞지 않습니다.",
                      hint="0 ≤ start < stop ≤ 전체 장수입니다. 화면의 1~5번 장은 --start 0 --stop 5입니다.")
    return a, b


def _normal(text):
    return unicodedata.normalize("NFC", text).casefold()


def review_matches(revision, mode):
    """Filter an active record. A stale approval is pending human review again."""
    if revision.state == "withdrawn":
        return mode == "all"
    return (mode == "all" or (mode == "pending" and (revision.state != "approved" or revision.stale))
            or (mode == "unknown" and "unknown" in (revision.label.risk, revision.label.outcome))
            or (mode == "stale" and revision.stale))


def resolve(rows, ref, what, lookup):
    """Prefer the complete stable identity. Ambiguous names or abbreviations never pick the first row."""
    ref = str(ref)
    key = _normal(ref)
    prefix = bool(re.fullmatch("[0-9a-f]{6,32}", key))
    matches = []
    for item in rows:
        if item["id"] == key:
            return item
        if (prefix and item["id"].startswith(key)) or ("name" in item and _normal(item["name"]) == key):
            matches.append(item)
    if len(matches) == 1:
        return matches[0]
    if not matches:
        raise Problem("not_found", f"{what}을(를) 찾을 수 없습니다. {ref}",
                      hint=f"{lookup}에서 전체 ID 또는 고유한 앞 6자리 이상을 확인하세요.", exit=3)
    raise Problem("ambiguous", f"{what} 후보가 {len(matches)}개입니다.",
                  hint=f"{lookup}에서 확인한 전체 ID로 다시 지정하세요.",
                  details={"matches": [{k: r[k] for k in ("id", "name") if k in r} for r in matches[:10]]},
                  exit=4)


def resolve_many(rows, refs, what, lookup):
    """Build the name and six-character prefix index once for a bulk selection."""
    candidates = {}
    for row in rows:
        keys = {row["id"][:6]}
        if "name" in row:
            keys.add(_normal(row["name"]))
        for key in keys:
            candidates.setdefault(key, {})[row["id"]] = row
    result = {}
    for ref in refs:
        key = _normal(ref)
        matches = candidates.get(key, {})
        if re.fullmatch("[0-9a-f]{6,32}", key):
            matches = matches | candidates.get(key[:6], {})
        item = resolve(matches.values(), ref, what, lookup)
        result[item["id"]] = item
    return list(result.values())


def managed(folder, *, active_run=None):
    """Share output protection and recursive discovery exclusions."""
    if managed_output(folder):
        return True
    ledger = folder / "jobs.json"
    if folder == active_run or not ledger.is_file():
        return False
    # A user's jobs.json can be the input array. Batch receipts have a tagged
    # object header and numbered attempts. Do not read the whole job list.
    if (folder / "000001").is_dir() or ledger.is_symlink():
        return True
    with ledger.open("rb") as f:
        return f.read(128).lstrip().startswith(b'{"format":"visualreflex.batch/')


def new_path(value, *, active_run=None):
    """Only write new outputs outside Studio projects and existing dataset folders."""
    if not str(value).strip() or str(value) == "-":
        raise ValueError("새 파일 또는 새 폴더 경로를 지정하세요.")
    path = Path(value).expanduser()
    if path.is_symlink() or path.exists():
        raise FileExistsError(f"기존 경로를 덮어쓰지 않습니다. {path}")
    path = path.parent.resolve(strict=True) / path.name
    if not path.parent.is_dir():
        raise NotADirectoryError(path.parent)
    for parent in path.parents:
        if managed(parent, active_run=active_run):
            raise Problem("protected_output", f"기존 자료 폴더 안에는 출력하지 않습니다. {parent}",
                          hint="프로젝트·보관본·연구용 자료·추출·작업 기록 폴더 밖의 새 경로를 고르세요.", exit=4)
    return path


def state(project):
    """Local optimistic token, including committed SQLite WAL changes, never a portable dataset ID."""
    material = (project.id, *project.catalog_stamp())
    return sha256(encode(material).encode()).hexdigest()


class Context:
    def __init__(self, root, progress=None):
        self.root = root
        self.active_run = None
        self.project: Project | None = None
        self._report = progress
        self._last = 0
        self.cancelled = False
        self.expected_state = None
        self.check_inputs = None

    def checkpoint(self):
        if self.cancelled:
            raise Cancelled("중단 요청")

    def write_checkpoint(self, conn=None):
        """Check each transaction under BEGIN IMMEDIATE and honour cancellation before COMMIT."""
        self.checkpoint()
        if conn is None and self.check_inputs:
            self.check_inputs()
        if conn is not None:
            if state(self.project) != self.expected_state:
                raise Conflict("작업 중 프로젝트 상태가 변경되었습니다.")
            self._version = conn.execute("PRAGMA data_version").fetchone()[0]

    def committed(self, conn):
        """Advance only for our own write. Never raise after a successful media publication."""
        self.expected_state = None
        try:
            current = state(self.project)
            # On this same connection, only a *different* writer advances data_version.
            if conn.execute("PRAGMA data_version").fetchone()[0] == self._version:
                self.expected_state = current
        except (OSError, sqlite3.Error):
            pass  # The next check will stop the command and preserve the completed items.

    def progress(self, phase, count, total):
        self.checkpoint()
        t = time.monotonic()
        if self._report and t - self._last >= .3:
            self._report(phase, count, total)
            self._last = t

    def output(self, value):
        return new_path(value, active_run=self.active_run)

    def validate_lineage(self, asset, index=None):
        try:
            verify_lineage(self.project, asset, self.progress, index=index)
        except (ValueError, TypeError, KeyError, IndexError, RecursionError, zlib.error) as error:
            raise Problem("invalid_mapping", str(error), exit=5,
                          hint="project verify로 편집 조건·원본 대응표와 선행 영상을 확인하세요.") from error

    def verify_media(self, asset, *, stamps=None):
        try:
            return self.project.verify_file(asset, self.progress, file_stamps=stamps)
        except (ValueError, FileNotFoundError) as error:
            raise Problem("invalid_media", str(error), exit=5,
                          hint="project verify로 누락을 확인하고 동일한 원본을 다시 연결하세요.") from error

    def asset(self, ref):
        rows = self.project.rows("SELECT id,name FROM assets ORDER BY created,id")
        return resolve(rows, ref, "영상", "video list --include-archived")["id"]

    def label(self, ref):
        rows = self.project.rows("SELECT id FROM annotations ORDER BY id")
        return resolve(rows, ref, "라벨", "label list")["id"]

    def mark(self, asset_id, ref):
        return resolve(self.project.marks(asset_id), ref, "구간", "mark list")

    def version(self, ref):
        return resolve(versions(self.project), ref, "판본", "release list")["id"]
