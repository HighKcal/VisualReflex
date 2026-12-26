"""Transactional local catalog and managed files, shared by UI and tools."""
from __future__ import annotations

import ctypes
import fcntl
import json
import os
import re
import shutil
import sqlite3
import tempfile
import uuid
import zlib
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timezone
from pathlib import Path

from .media import (DEMO_TAG, EDIT_TAG, Index, Progress, Reader, check_files,
                    file_hash, file_identity, jpeg, quiet, scan, stat_identity)
from .timing import Sync

CATALOG = "studio.sqlite3"
SCHEMA = 3
_UNCONDITIONAL = object()
_DDL = """
CREATE TABLE settings(key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE assets(
    id TEXT PRIMARY KEY, name TEXT NOT NULL, kind TEXT NOT NULL,
    sha256 TEXT NOT NULL, size INTEGER NOT NULL CHECK (size>0), suffix TEXT NOT NULL,
    created TEXT NOT NULL, frames INTEGER NOT NULL CHECK (frames>0),
    meta TEXT NOT NULL, recipe TEXT,
    origin TEXT NOT NULL DEFAULT 'unspecified', role TEXT NOT NULL DEFAULT 'input',
    session TEXT NOT NULL DEFAULT '', tags TEXT NOT NULL DEFAULT '',
    notes TEXT NOT NULL DEFAULT '', rights TEXT NOT NULL DEFAULT 'pending',
    archived INTEGER NOT NULL DEFAULT 0 CHECK (archived IN (0,1))
);
CREATE INDEX by_digest ON assets(sha256);
CREATE TABLE frame_index(
    asset TEXT PRIMARY KEY REFERENCES assets(id), samples BLOB NOT NULL, mapping BLOB
);
CREATE TABLE previews(
    asset TEXT REFERENCES assets(id), ordinal INTEGER NOT NULL, jpeg BLOB NOT NULL,
    PRIMARY KEY(asset,ordinal)
);
CREATE TABLE parents(
    child TEXT REFERENCES assets(id), parent TEXT REFERENCES assets(id),
    role TEXT NOT NULL, start INTEGER NOT NULL, stop INTEGER NOT NULL,
    CHECK(child != parent AND start >= 0 AND stop > start), PRIMARY KEY(child,role)
);
CREATE INDEX by_parent ON parents(parent);
CREATE TABLE marks(
    id TEXT PRIMARY KEY, asset TEXT NOT NULL REFERENCES assets(id), name TEXT NOT NULL,
    start INTEGER NOT NULL, stop INTEGER NOT NULL, note TEXT NOT NULL DEFAULT '',
    created TEXT NOT NULL, CHECK(start >= 0 AND stop > start)
);
CREATE TABLE alignments(
    left_asset TEXT REFERENCES assets(id), right_asset TEXT REFERENCES assets(id),
    pairs TEXT NOT NULL, PRIMARY KEY(left_asset,right_asset), CHECK(left_asset != right_asset)
);
CREATE TABLE work(
    asset TEXT REFERENCES assets(id), key TEXT NOT NULL, value TEXT NOT NULL,
    PRIMARY KEY(asset,key)
);
"""

_DATASET_DDL = """
CREATE TABLE annotations(
    id TEXT PRIMARY KEY, asset TEXT NOT NULL REFERENCES assets(id),
    parent TEXT REFERENCES annotations(id), UNIQUE(asset,parent)
);
CREATE INDEX by_asset ON annotations(asset);
CREATE TABLE revisions(
    annotation TEXT NOT NULL REFERENCES annotations(id), rev INTEGER NOT NULL CHECK (rev > 0),
    state TEXT NOT NULL, actor TEXT NOT NULL, reason TEXT NOT NULL, created TEXT NOT NULL,
    data TEXT NOT NULL, parent_rev INTEGER, warnings TEXT NOT NULL, evidence_context TEXT NOT NULL,
    PRIMARY KEY(annotation,rev)
);
CREATE TABLE duplicate_links(
    a TEXT NOT NULL REFERENCES assets(id), b TEXT NOT NULL REFERENCES assets(id),
    decision TEXT NOT NULL CHECK (decision IN ('together','separate')),
    note TEXT NOT NULL, updated TEXT NOT NULL, CHECK (a<b), PRIMARY KEY(a,b)
);
CREATE TABLE releases(
    id TEXT PRIMARY KEY, name TEXT NOT NULL UNIQUE, created TEXT NOT NULL,
    sha256 TEXT NOT NULL, snapshot BLOB NOT NULL
);
"""

_IMPORT_DDL = """
CREATE TABLE import_groups(
    asset TEXT NOT NULL REFERENCES assets(id), group_sha256 TEXT NOT NULL,
    PRIMARY KEY(asset, group_sha256)
)
"""


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def uid() -> str:
    return uuid.uuid4().hex


def dumps(value) -> str:
    return json.dumps(value, ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(",", ":"))


def pack(value) -> bytes:
    return zlib.compress(dumps(value).encode("utf-8"), 3)


def unpack(data):
    return json.loads(zlib.decompress(data))


def title(value: str) -> str:
    if not isinstance(value, str) or not value.strip() or len(value.strip()) > 300:
        raise ValueError("이름을 1~300자로 입력하세요.")
    return value.strip()


def _owns(path, identity):
    try:
        return os.path.samestat(identity, path.lstat())
    except FileNotFoundError:
        return False


def _unlink_owned(path, identity):
    if _owns(path, identity):
        path.unlink(missing_ok=True)


_RUN = ContextVar("current_batch_folder", default=None)


@contextmanager
def batch_destination(folder):
    token = _RUN.set(folder)
    try:
        yield
    finally:
        _RUN.reset(token)


def managed_marker(folder: Path, *, active_run=None) -> str | None:
    """Name the first marker without opening a project or enumerating its contents."""
    for name in (CATALOG, "dataset.json", "manifest.json", "frames.json"):
        if (folder / name).is_file():
            return name
    ledger = folder / "jobs.json"
    if folder == active_run or not ledger.is_file():
        return None
    # jobs.json can also be a user's list. Only a tagged receipt or an
    # attempt directory indicates a batch output.
    if (folder / "000001").is_dir() or ledger.is_symlink():
        return ledger.name
    with ledger.open("rb") as f:
        return ledger.name if f.read(128).lstrip().startswith(b'{"format":"visualreflex.batch/') else None


def managed_output(folder: Path, *, active_run=None) -> bool:
    return managed_marker(folder, active_run=active_run) is not None


def separate_output(path: Path):
    """Keep private projects and generated files out of existing publications."""
    for parent in path.resolve().parents:
        if managed_output(parent, active_run=_RUN.get()):
            raise ValueError(f"기존 프로젝트나 출력 자료 폴더 밖에 별도로 저장하세요. {parent}")


@contextmanager
def new_output(path: Path, *, encoding="utf-8"):
    """Write exclusively. Never remove a different file installed during a job."""
    separate_output(path)
    handle = path.open("xb") if encoding is None else path.open("x", encoding=encoding, newline="")
    identity = os.fstat(handle.fileno())
    try:
        with handle:
            yield handle
            handle.flush()
            if not os.path.samestat(identity, path.lstat()):
                raise ValueError("저장 중 대상 파일이 바뀌었습니다. 다른 경로로 다시 시도하세요.")
    except BaseException:
        _unlink_owned(path, identity)
        raise


def publish_noreplace(source, target):
    """Ubuntu renameat2(RENAME_NOREPLACE) also protects existing empty folders."""
    rename = ctypes.CDLL(None, use_errno=True).renameat2
    rename.argtypes = (ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint)
    rename.restype = ctypes.c_int
    old, new = os.fsencode(source), os.fsencode(target)
    if b"\0" in old or b"\0" in new:
        raise ValueError("잘못된 저장 경로입니다.")
    at_fdcwd, no_replace = -100, 1
    if rename(at_fdcwd, old, at_fdcwd, new, no_replace):
        number = ctypes.get_errno()
        raise OSError(number, os.strerror(number), target)


@contextmanager
def new_folder(target: Path):
    """Publish the complete directory together. Cancellation leaves no visible target."""
    target = Path(target).expanduser().absolute()
    if target.exists() or target.is_symlink():
        raise FileExistsError("기존 경로는 덮어쓰지 않습니다. 새 폴더 이름을 지정하세요.")
    separate_output(target)
    stage = Path(tempfile.mkdtemp(dir=target.parent, prefix=".vrstage-"))
    parent_id = stage.lstat()
    output = stage / "ready"
    output_id = None
    try:
        output.mkdir()
        output_id = output.lstat()
        yield output
        if not _owns(stage, parent_id) or not _owns(output, output_id):
            raise ValueError("저장 중 임시 폴더가 바뀌었습니다. 별도 경로에 다시 저장하세요.")
        publish_noreplace(output, target)
        output_id = None
    finally:
        # Never recursively delete an unrelated directory moved onto either path.
        if _owns(stage, parent_id):
            if output_id is not None and _owns(output, output_id):
                shutil.rmtree(output)
            if not any(stage.iterdir()):
                stage.rmdir()


def _copy(source: Path, target: Path, progress: Progress) -> tuple:
    """Copy into staging space owned by the caller."""
    with target.open("wb") as out:
        return _copy_into(source, out, progress, "프로젝트에 복사")


def _copy_into(source, out, progress, phase):
    original = source.stat()
    total = original.st_size
    if not total:
        raise ValueError("빈 파일입니다.")
    if shutil.disk_usage(Path(out.name).parent).free < total:
        raise OSError("영상을 복사할 디스크 공간이 부족합니다.")
    with source.open("rb") as inp:
        while block := inp.read(2**20):
            out.write(block)
            progress(phase, out.tell(), total)
        out.flush()
        os.fsync(out.fileno())
        stored = stat_identity(os.fstat(out.fileno()))
        if (out.tell() != total or stored != stat_identity(Path(out.name).lstat())
                or stat_identity(os.fstat(inp.fileno())) != stat_identity(original)
                or file_identity(source) != stat_identity(original)):
            raise ValueError("복사 중 파일이 바뀌었습니다. 녹화 또는 저장을 마친 뒤 다시 시도하세요.")
        return stored


def inherited_time(info):
    """The saved edit may depend on an inferred parent or plate schedule."""
    return bool(json.loads(info["recipe"] or "{}").get("estimated_time"))


def check_origin(meta, origin):
    if meta.get("studio_tag") == EDIT_TAG and origin != "unspecified":
        raise ValueError("계보가 없는 Studio 편집본입니다. 원본 프로젝트를 열거나 로컬 보관본을 복원하세요.")
    if meta.get("studio_tag") == DEMO_TAG and origin == "recording":
        raise ValueError("Studio 모의 예제를 실사 촬영으로 지정할 수 없습니다.")


class Conflict(ValueError):
    """Optimistic write rejected because a previously observed record changed."""


class ProjectBusy(Conflict):
    """Another Studio or CLI write session owns the project directory."""


@contextmanager
def writer_lock(root: Path):
    """Advisory, process-lifetime lock for the GUI and mutating CLI sessions."""
    fd = os.open(root, os.O_DIRECTORY | os.O_RDONLY)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise ProjectBusy("프로젝트를 다른 Studio 창이나 CLI 작업에서 사용 중입니다. "
                              "해당 창에서 시작 화면으로 돌아가거나 진행 중인 작업을 마치세요.") from exc
        yield
    finally:
        os.close(fd)


class IntegrityError(ValueError):
    """A managed file or its saved lineage does not match the catalogue."""


class Project:
    """Short-lived per-operation connections are safe to open on a worker thread."""

    @classmethod
    def create(cls, root: Path, name: str | None = None):
        root = Path(root).expanduser().resolve()
        name = title(name or root.stem)
        separate_output(root)
        root.mkdir(parents=True, exist_ok=True)
        if any(root.iterdir()):
            raise FileExistsError("빈 폴더에 프로젝트를 만드세요. 기존 프로젝트는 열기를 선택하세요.")
        (root / "media").mkdir()
        (root / ".work").mkdir()
        with sqlite3.connect(root / CATALOG) as db:
            db.executescript(_DDL + _DATASET_DDL + _IMPORT_DDL)
            db.executemany("INSERT INTO settings VALUES(?, ?)", [
                ("schema", str(SCHEMA)), ("name", name), ("id", uid()), ("created", now()),
            ])
            db.execute(f"PRAGMA user_version = {SCHEMA}")
        db.close()
        return cls(root)

    def __init__(self, root: Path, *, read_only=False, checkpoint=None, after_commit=None):
        self.read_only = read_only
        self._checkpoint = checkpoint
        self._after_commit = after_commit
        self.root = Path(root).expanduser().resolve()
        self.db_path = self.root / CATALOG
        if not self.db_path.is_file() or self.db_path.is_symlink():
            raise FileNotFoundError("VisualReflex 프로젝트 폴더가 아닙니다.")
        for folder in ("media", ".work"):
            if (self.root / folder).is_symlink():
                raise ValueError("프로젝트의 내부 폴더에 심볼릭 링크를 사용할 수 없습니다.")
        with self.db() as db:
            version = db.execute("PRAGMA user_version").fetchone()[0]
            if version not in (1, 2, SCHEMA):
                raise ValueError("이 프로젝트 형식은 지원되지 않습니다.")
            settings = dict(db.execute("SELECT key,value FROM settings"))
            if settings.get("schema") != str(version):
                raise ValueError("프로젝트 판본 정보가 일치하지 않습니다.")
            self.id = settings["id"]
            if not re.fullmatch(r"[0-9a-f]{32}", self.id):
                raise ValueError("프로젝트 고유 식별자가 잘못되었습니다.")
            self.name = settings["name"]
        if not read_only:
            for folder in ("media", ".work"):
                (self.root / folder).mkdir(exist_ok=True)
        if version < SCHEMA:
            if read_only:
                raise ValueError("이전 형식입니다. Studio에서 프로젝트를 먼저 열어 갱신하세요.")
            # Only add new tables. Existing media, decisions, releases and
            # unfinished work stay untouched during the atomic migration.
            with self.db(True) as db:
                version = db.execute("PRAGMA user_version").fetchone()[0]
                if version == 1:
                    for sql in _DATASET_DDL.split(";"):
                        if sql.strip():
                            db.execute(sql)
                if version in (1, 2):
                    db.execute(_IMPORT_DDL)
                    db.execute("INSERT INTO settings SELECT 'release_start',id FROM releases ORDER BY rowid LIMIT 1")
                    db.execute("INSERT INTO settings SELECT 'release_head',sha256 FROM releases ORDER BY rowid DESC LIMIT 1")
                    db.execute("UPDATE settings SET value=? WHERE key='schema'", (str(SCHEMA),))
                    db.execute(f"PRAGMA user_version={SCHEMA}")

    @contextmanager
    def db(self, write=False, *, on_abort=None):
        if write and self.read_only:
            raise PermissionError("읽기 전용 프로젝트입니다.")
        mode = "ro" if self.read_only else "rw"
        conn = sqlite3.connect(self.db_path.as_uri() + "?mode=" + mode, timeout=10, uri=True)
        conn.row_factory = sqlite3.Row
        committed_changes = False
        try:
            conn.execute("PRAGMA foreign_keys=ON")
            conn.execute("PRAGMA trusted_schema=OFF")
            conn.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            committing = False
            try:
                with conn:
                    if write and self._checkpoint:
                        self._checkpoint(conn)
                    yield conn
                    if write and self._checkpoint:
                        self._checkpoint()
                    committing = True
            except BaseException as exc:
                # sqlite3 also rolls back on a failed COMMIT (e.g. SQLITE_BUSY).
                # An asynchronous interruption at the boundary is ambiguous.
                if on_abort and (not committing or isinstance(exc, sqlite3.Error)):
                    on_abort()
                raise
            # total_changes includes rolled-back INSERTs. Only inspect it
            # once the transaction context has actually committed.
            committed_changes = bool(conn.total_changes)
            if write and self._after_commit:
                # Publication has succeeded. This observer must never signal rollback.
                self._after_commit(conn)
        finally:
            try:
                # A read, unchanged save or rollback in Studio must not checkpoint
                # an earlier CLI write and invalidate its DB + WAL token.
                if not self.read_only and not committed_changes and hasattr(sqlite3, "SQLITE_DBCONFIG_NO_CKPT_ON_CLOSE"):
                    conn.setconfig(sqlite3.SQLITE_DBCONFIG_NO_CKPT_ON_CLOSE, True)
            finally:
                conn.close()

    def rows(self, sql: str, args=()) -> list[dict]:
        with self.db() as db:
            return [dict(row) for row in db.execute(sql, args)]

    def catalog_stamp(self):
        """Local file identities for the catalogue, including an active SQLite WAL."""
        try:
            wal = file_identity(self.db_path.with_name(self.db_path.name + "-wal"))
        except FileNotFoundError:
            wal = None
        # A read connection can create an empty WAL after a checkpoint.
        return file_identity(self.db_path), wal if wal and wal[2] else None

    def rename(self, name: str, *, expected=None):
        name = title(name)
        with self.db(True) as db:
            if expected is not None and db.execute(
                    "SELECT value FROM settings WHERE key='name'").fetchone()[0] != expected:
                raise Conflict("프로젝트 이름이 변경되었습니다. 최신 이름을 확인하세요.")
            db.execute("UPDATE settings SET value=? WHERE key='name'", (name,))
        self.name = name

    def assets(self, *, archived=False) -> list[dict]:
        where = "" if archived else "WHERE archived=0"
        return self.rows(f"SELECT * FROM assets {where} ORDER BY created,id")

    def cards(self):
        return self.rows("""
            SELECT id, name, kind, suffix, frames, tags, session, notes, jpeg
            FROM assets LEFT JOIN previews ON asset=id AND ordinal=0
            WHERE archived=0 ORDER BY created,id
        """)

    def asset(self, asset: str) -> dict:
        rows = self.rows("SELECT * FROM assets WHERE id=?", (asset,))
        if not rows:
            raise ValueError("영상이 프로젝트에 없습니다.")
        return rows[0]

    def update(self, asset: str, *, expected=None, **changes):
        with self.db(True) as db:
            self._update(db, asset, changes, expected)

    def organize(self, selection, *, add_tags="", **changes):
        """Change explicit clips together, or none if one has changed since selection."""
        from .labels import identity
        rows = {r["id"]: r for r in selection}
        if not rows or set(changes) - {"session", "origin", "role", "rights", "archived"}:
            raise ValueError("선택 영상과 일괄 정리 항목을 확인하세요.")
        tags = [s.strip() for s in add_tags.split(",") if s.strip()]
        if not changes and not tags:
            raise ValueError("수정할 정보나 추가할 태그를 입력하세요.")
        with self.db(True) as db:
            for key, row in rows.items():
                fields = changes.copy()
                if tags:
                    old = row["tags"]
                    seen = {identity(s) for s in old.split(",")}
                    for tag in tags:
                        if identity(tag) not in seen:
                            old += (", " if old else "") + tag
                            seen.add(identity(tag))
                    fields["tags"] = old
                self._update(db, key, fields, row)
        return len(rows)

    @staticmethod
    def _update(db, asset, changes, expected):
        record = db.execute("SELECT * FROM assets WHERE id=?", (asset,)).fetchone()
        if record is None:
            raise ValueError("영상이 프로젝트에 없습니다.")
        if expected is not None and any(record[k] != expected[k] for k in (
                "id", "name", "origin", "role", "session", "tags", "notes", "rights", "archived")):
            raise Conflict(f"영상 정보가 변경되었습니다. 새로 고친 뒤 다시 확인하세요. · {record['name']}")
        rules = {"role": {"input", "reference"}, "rights": {"pending", "local", "allowed"},
                 "origin": {"unspecified", "recording", "simulation"}, "archived": {0, 1}}
        if not changes or set(changes) - {"name", "session", "tags", "notes", *rules}:
            raise ValueError("수정할 수 없는 영상 정보입니다.")
        if "name" in changes:
            changes["name"] = title(changes["name"])
        for key in ("session", "tags", "notes"):
            if key in changes and (type(changes[key]) is not str or len(changes[key]) > 65536
                                   or "\x00" in changes[key]):
                raise ValueError("세션·태그·메모는 각 65,536자 이내의 문자열로 입력하세요.")
        for key, options in rules.items():
            if key in changes and changes[key] not in options:
                raise ValueError(f"유효하지 않은 {key} 값입니다.")
        if "origin" in changes:
            if record["kind"] != "original":
                raise ValueError("파생 영상을 실사 원본으로 바꿀 수 없습니다.")
            check_origin(json.loads(record["meta"]), changes["origin"])
        fields = ",".join(f"{key}=?" for key in changes)
        db.execute(f"UPDATE assets SET {fields} WHERE id=?", (*changes.values(), asset))

    def location(self, asset: str, suffix: str) -> Path:
        if not re.fullmatch(r"[0-9a-f]{32}", asset) or not re.fullmatch(r"\.[a-z0-9]{1,12}", suffix):
            raise ValueError("영상 식별자 또는 확장자가 잘못되었습니다.")
        path = self.root / "media" / (asset + suffix)
        if path.is_symlink() or path.parent.is_symlink():
            raise ValueError("영상 파일에 심볼릭 링크를 사용할 수 없습니다.")
        return path

    def path(self, asset: str) -> Path:
        return self.location(asset, self.asset(asset)["suffix"])

    @contextmanager
    def temporary(self, suffix=".mov"):
        if self.read_only:
            raise PermissionError("읽기 전용 프로젝트입니다.")
        fd, name = tempfile.mkstemp(dir=self.root / ".work", suffix=suffix)
        try:
            yield Path(name)
        finally:
            try:
                _unlink_owned(Path(name), os.fstat(fd))
            finally:
                os.close(fd)

    def import_video(self, source: Path, progress: Progress = quiet, *, stream=None,
                     initial=None, preserve_existing=False) -> str:
        """Set metadata in the import transaction. Repeated bulk imports can opt out of reactivation."""
        source = Path(source).expanduser().resolve()
        if not source.is_file():
            raise FileNotFoundError(source)
        source_stamp = file_identity(source)
        suffix = source.suffix.lower()
        if not re.fullmatch(r"\.[a-z0-9]{1,12}", suffix):
            suffix = ".bin"
        with self.temporary(suffix) as temp:
            copied = _copy(source, temp, progress)
            index = scan(temp, progress, stream)
            if index.file_stamp != copied:
                raise ValueError("복사한 영상과 색인을 만든 파일이 다릅니다.")
            name = source.name
            if len(index.meta["video_streams"]) > 1:
                name += f" · #{index.meta['stream']}"
            return self.publish(temp, name, index, progress=progress, imported_from=source,
                                initial=initial, preserve_existing=preserve_existing,
                                inputs={source: source_stamp})

    def publish(self, temp, name, index: Index, *, kind="original", parents=(),
                recipe=None, mapping=None, progress: Progress = quiet, imported_from=None,
                inputs=None, initial=None, preserve_existing=False) -> str:
        if initial and (kind != "original" or set(initial) - {"tags", "session", "origin", "role", "rights"}):
            raise ValueError("가져올 원본의 세션·태그·출처·역할·사용권을 확인하세요.")
        asset = uid()
        suffix = temp.suffix
        dest = self.location(asset, suffix)
        original = temp.lstat()
        if index.file_stamp != stat_identity(original):
            raise ValueError("색인을 만든 파일과 등록할 영상이 다릅니다.")
        checksum = file_hash(temp, progress)
        size = original.st_size
        records = pack(index.records())
        packed_map = pack(mapping) if mapping is not None else None
        progress("영상 등록", 1, 1)
        linked = False

        def finish(*, existing=False):
            nonlocal linked
            if not existing:
                if stat_identity(temp.lstat()) != stat_identity(original):
                    raise ValueError("등록할 임시 영상이 바뀌었습니다.")
                os.link(temp, dest)
                linked = True
            registered = dest.lstat()
            if linked and not os.path.samestat(registered, original):
                raise ValueError("등록할 영상 파일이 바뀌었습니다.")
            progress("등록 확인", 1, 1)
            if stat_identity(dest.lstat()) != stat_identity(registered):
                raise ValueError("등록 중 보관본이 바뀌었습니다. 파일 무결성을 확인하세요.")
            if inputs:
                check_files(inputs)

        def abort_link():
            # A re-import may be replacing an absent file for an existing row.
            # Before COMMIT we know that even this link belongs to the failed attempt.
            nonlocal linked
            if linked:
                _unlink_owned(dest, original)
                linked = False

        try:
            with self.db(True, on_abort=abort_link) as db:
                if kind == "original":
                    existing = list(db.execute(
                        """SELECT id,meta,suffix,kind,recipe,origin,role,rights FROM assets
                           WHERE sha256=? AND json_extract(meta,'$.stream')=?
                           ORDER BY archived,created,id""", (checksum, index.meta["stream"])))
                    # The same bytes may be produced by a crop, a composite or a
                    # plain edit. Never infer a more permissive lineage by age.
                    if len(existing) > 1:
                        exact = [r for r in existing if self.location(r["id"], r["suffix"]) == imported_from]
                        if exact:
                            existing = exact
                        else:
                            # Repeated renders of the same recipe and parents have
                            # the same provenance. Any disagreement is ambiguous.
                            def lineage(row):
                                links = tuple(tuple(p) for p in db.execute(
                                    "SELECT parent,role,start,stop FROM parents WHERE child=? ORDER BY role",
                                    (row["id"],)))
                                return (links, row["kind"], row["recipe"], row["origin"], row["role"], row["rights"])

                            first = lineage(existing[0])
                            if any(lineage(r) != first for r in existing[1:]):
                                raise ValueError("같은 내용과 스트림이 여러 계보에 등록되어 있습니다. "
                                                 "목록이나 보관함에서 해당 영상의 출처를 확인하고 여세요.")
                    if existing:
                        row = existing[0]
                        previous = json.loads(row["meta"])
                        if any(previous[k] != index.meta[k] for k in ("width", "height", "sar", "turns", "mirror")):
                            raise ValueError("같은 파일의 기존 표시 좌표가 다릅니다. 새 프로젝트에서 비교하세요.")
                        asset = row["id"]
                        dest = self.location(asset, row["suffix"])
                        present = dest.exists()
                        if present and file_hash(dest, progress) != checksum:
                            raise FileExistsError("기존 보관본의 지문이 다릅니다. 별도 보관 후 다시 연결하세요.")
                        if preserve_existing:
                            if not present:
                                raise FileNotFoundError(f"기존 보관본 누락 · {row['id']} · 영상 다시 연결이 필요합니다.")
                        else:
                            db.execute("UPDATE assets SET archived=0 WHERE id=?", (row["id"],))
                        finish(existing=present)
                        return row["id"]
                    if index.meta.get("studio_tag") == EDIT_TAG:
                        index.meta["warnings"].append("편집 계보가 누락된 Studio 파일입니다. 화면 관측만 가능합니다. "
                                                      "연구용 출력에는 원본 프로젝트나 로컬 보관본이 필요합니다.")
                if kind != "original" and (not parents or len(mapping) != len(index.timeline)):
                    raise ValueError("파생 영상의 출처 또는 표본 대응이 없습니다.")
                db.execute("""
                    INSERT INTO assets(id,name,kind,sha256,size,suffix,created,frames,meta,recipe)
                    VALUES(?,?,?,?,?,?,?,?,?,?)
                """, (asset, title(name), kind, checksum, size, suffix, now(), len(index.timeline),
                      dumps(index.meta), dumps(recipe) if recipe is not None else None))
                if kind == "original" and index.meta.get("studio_tag") == DEMO_TAG:
                    db.execute("UPDATE assets SET origin='simulation' WHERE id=?", (asset,))
                if initial:
                    self._update(db, asset, initial.copy(), None)
                db.execute("INSERT INTO frame_index VALUES(?,?,?)", (asset, records, packed_map))
                db.executemany("INSERT INTO previews VALUES(?,?,?)",
                               ((asset, i, b) for i, b in index.thumbnails.items()))
                for parent, role, start, stop in parents:
                    item = db.execute("SELECT frames FROM assets WHERE id=?", (parent,)).fetchone()
                    if not item or not 0 <= start < stop <= item["frames"]:
                        raise ValueError("부모 영상과 사용 구간이 맞지 않습니다.")
                    db.execute("INSERT INTO parents VALUES(?,?,?,?,?)",
                               (asset, parent, role, start, stop))
                if kind != "original":
                    from .labels import propose_for_asset
                    propose_for_asset(db, asset)
                finish()
        except BaseException:
            if linked:
                # COMMIT can finish immediately before interruption or a failed
                # post-commit notification. Only undo an uncommitted link.
                try:
                    registered = self.rows("SELECT 1 FROM assets WHERE id=?", (asset,))
                except (sqlite3.Error, OSError):
                    registered = True  # Leave uncertain files for explicit recovery.
                if not registered:
                    _unlink_owned(dest, original)
            raise
        return asset

    def relink(self, asset: str, file: Path, progress: Progress = quiet):
        info = self.asset(asset)
        dest = self.location(asset, info["suffix"])
        with self.temporary(info["suffix"]) as temp:
            _copy(Path(file), temp, progress)
            if file_hash(temp, progress) != info["sha256"]:
                raise ValueError("저장된 원본과 내용 지문이 다릅니다.")
            if dest.exists():
                if file_hash(dest, progress) != info["sha256"]:
                    raise FileExistsError("기존 파일이 달라 덮어쓰지 않았습니다. 먼저 별도 보관하세요.")
            else:
                os.link(temp, dest)

    def verify_file(self, asset: str, progress: Progress = quiet, *, file_stamps=None) -> Path:
        info = self.asset(asset)
        path = self.location(asset, info["suffix"])
        if not path.is_file():
            raise FileNotFoundError(f"보관본 누락 · {info['name']}")
        stamp = file_identity(path)
        if stamp[2] != info["size"] or file_hash(path, progress) != info["sha256"]:
            raise IntegrityError(f"내용 지문 불일치 · {info['name']}")
        if file_stamps is not None:
            file_stamps[path] = stamp
        return path

    def export_movie(self, asset: str, target: Path, progress: Progress = quiet):
        info = self.asset(asset)
        source = self.location(asset, info["suffix"])
        if not source.is_file() or source.stat().st_size != info["size"]:
            raise IntegrityError(f"보관본의 위치와 크기를 확인하세요. · {info['name']}")
        with new_output(target, encoding=None) as out:
            _copy_into(source, out, progress, "동영상 복사")
            if file_hash(target, progress) != info["sha256"]:
                raise IntegrityError("복사한 영상과 프로젝트에 기록된 내용 지문이 다릅니다.")
        return target

    def index(self, asset: str) -> Index:
        with self.db() as db:
            row = db.execute("""
                SELECT meta,samples FROM assets JOIN frame_index ON asset=id WHERE id=?
            """, (asset,)).fetchone()
            if not row:
                raise ValueError("프레임 색인이 없습니다.")
            previews = dict(db.execute("SELECT ordinal,jpeg FROM previews WHERE asset=?", (asset,)))
        return Index.restore(json.loads(row["meta"]), unpack(row["samples"]), previews)

    def thumbnail(self, asset: str, ordinal: int = 0) -> bytes | None:
        result = self.rows("SELECT jpeg FROM previews WHERE asset=? AND ordinal=?", (asset, ordinal))
        return result[0]["jpeg"] if result else None

    def mapping(self, asset):
        data = self.rows("SELECT mapping FROM frame_index WHERE asset=?", (asset,))[0]["mapping"]
        return unpack(data) if data else None

    def parents(self, asset):
        return self.rows("SELECT * FROM parents WHERE child=? ORDER BY role", (asset,))

    def marks(self, asset: str):
        return self.rows("SELECT * FROM marks WHERE asset=? ORDER BY start,stop,created", (asset,))

    def save_mark(self, asset: str, name: str, start: int, stop: int, note="", mark=None):
        if type(start) is not int or type(stop) is not int or not 0 <= start < stop <= self.asset(asset)["frames"]:
            raise ValueError("저장 구간이 영상 범위를 벗어났습니다.")
        name = title(name)
        preview = None
        if self.thumbnail(asset, start) is None:
            with Reader(self.path(asset), self.index(asset)) as reader:
                preview = jpeg(reader.frame(start))
        with self.db(True) as db:
            if preview is not None:
                db.execute("INSERT OR IGNORE INTO previews VALUES(?,?,?)", (asset, start, preview))
            if mark is None:
                mark = uid()
                db.execute("INSERT INTO marks VALUES(?,?,?,?,?,?,?)",
                           (mark, asset, name, start, stop, note, now()))
            elif not db.execute("UPDATE marks SET name=?,start=?,stop=?,note=? WHERE id=? AND asset=?",
                                (name, start, stop, note, mark, asset)).rowcount:
                raise ValueError("수정할 구간을 찾을 수 없습니다.")
        return mark

    def delete_mark(self, mark):
        with self.db(True) as db:
            db.execute("DELETE FROM marks WHERE id=?", (mark,))

    def alignment(self, left, right):
        rows = self.rows("SELECT pairs FROM alignments WHERE left_asset=? AND right_asset=?",
                         (left, right))
        return json.loads(rows[0]["pairs"]) if rows else []

    def align(self, left, right, pairs, *, expected=None) -> Sync:
        if left == right:
            raise ValueError("비교할 서로 다른 영상을 선택하세요.")
        a, b = self.index(left).timeline, self.index(right).timeline
        if any(not (0 <= x < len(a) and 0 <= y < len(b)) for x, y in pairs):
            raise ValueError("기준점이 영상 범위를 벗어났습니다.")
        sync = Sync.fit((a.times[x], b.times[y]) for x, y in pairs)
        with self.db(True) as db:
            if expected is not None:
                for a, b, old in ((left, right, expected), (right, left, [[j, i] for i, j in expected])):
                    row = db.execute("SELECT pairs FROM alignments WHERE left_asset=? AND right_asset=?",
                                     (a, b)).fetchone()
                    if (json.loads(row[0]) if row else []) != old:
                        raise Conflict("다른 작업에서 동기화 기준점을 변경했습니다. 다시 확인하세요.")
            db.execute("INSERT OR REPLACE INTO alignments VALUES(?,?,?)", (left, right, dumps(pairs)))
            db.execute("INSERT OR REPLACE INTO alignments VALUES(?,?,?)",
                       (right, left, dumps([[y, x] for x, y in pairs])))
        return sync

    def work(self, asset, key, default=None):
        rows = self.rows("SELECT value FROM work WHERE asset=? AND key=?", (asset, key))
        return json.loads(rows[0]["value"]) if rows else default

    def save_work(self, asset, key, value, *, expected=_UNCONDITIONAL):
        if key.startswith("study:"):
            raise ValueError("조사 기록은 기존 행을 덮어쓸 수 없습니다.")
        with self.db(True) as db:
            row = db.execute("SELECT value FROM work WHERE asset=? AND key=?", (asset, key)).fetchone()
            actual = row["value"] if row else "{}"

            def matches(encoded):
                if actual == encoded:
                    return True
                # JSON object keys from older editor states may sort as
                # integers in memory and as strings after a round trip.
                try:
                    return dumps(json.loads(actual)) == dumps(json.loads(encoded))
                except (ValueError, RecursionError):
                    return False

            if expected is not _UNCONDITIONAL and not matches(dumps(expected)):
                raise Conflict("다른 창에서 작업 기록을 변경했습니다. 현재 조건을 별도 파일로 저장하고 "
                               "최신 작업을 다시 여세요.")
            encoded = dumps(value)
            if not row or not matches(encoded):
                db.execute("INSERT OR REPLACE INTO work VALUES(?,?,?)", (asset, key, encoded))
