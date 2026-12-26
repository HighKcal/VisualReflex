"""Private whole-project checkpoints. These keep drafts and the full release chain."""
from __future__ import annotations

from collections import Counter
from contextlib import closing
from hashlib import sha256
import os
from pathlib import Path
import re
import sqlite3
import stat

from .audit import identifier, require, timestamp, verify_project
from .media import check_files, file_hash, file_identity, quiet
from .project import (CATALOG, Conflict, Project, _copy, dumps, new_folder, new_output, now,
                      publish_noreplace, writer_lock)
from .releases import MAX_MANIFEST, parse_json

FORMAT = "visualreflex.backup/1"
DB = "catalog.sqlite3"
MANIFEST = "manifest.json"
_MEDIA = r"[0-9a-f]{32}\.[a-z0-9]{1,12}"


def _outside(root, target):
    dest = Path(target).expanduser().resolve()
    if dest.is_relative_to(root) or any((p / CATALOG).exists() or (p / MANIFEST).exists() for p in dest.parents):
        raise ValueError("기존 프로젝트나 보관본 폴더 밖에 별도로 저장하세요.")


def _save(folder, value):
    body = (dumps(value) + "\n").encode()
    require(len(body) <= MAX_MANIFEST, "목차가 복원 한도를 초과합니다.")
    with new_output(folder / MANIFEST, encoding=None) as out:
        out.write(body)
        out.flush()
        os.fsync(out.fileno())
    return sha256(body).hexdigest()


def _check_layout(folder, files):
    media = folder / "media"
    require(not folder.is_symlink() and not media.is_symlink() and media.is_dir()
            and {p.name for p in folder.iterdir()} == {MANIFEST, DB, "media"}
            and {p.name for p in media.iterdir()} == set(files),
            "전체 백업의 폴더 구성이나 파일 목록이 다릅니다.")


def backup(project: Project, target: Path, progress=quiet):
    """Copy the live SQLite image (including WAL), then verify all committed media."""
    _outside(project.root, target)
    before = project.catalog_stamp()
    with new_folder(target) as stage:
        stage.chmod(0o700)
        (stage / "media").mkdir()
        (stage / ".work").mkdir()
        # SQLite copies a consistent snapshot, unlike copying just the main file.
        with project.db() as source, closing(sqlite3.connect(stage / CATALOG)) as dest:
            def tick(status, left, total):
                progress("원장 백업", total - left, total)
                if status in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
                    raise Conflict("원장이 사용 중입니다. 작업을 마치고 다시 백업하세요.")

            source.backup(dest, pages=128, progress=tick)
            dest.execute("PRAGMA journal_mode=DELETE").fetchone()
        saved = Project(stage, read_only=True)
        files, stamps = {}, {}
        for row in saved.rows("SELECT id,suffix,sha256 FROM assets ORDER BY id"):
            src = project.location(row["id"], row["suffix"])
            stamps[src] = file_identity(src)
            _copy(src, stage / "media" / src.name, progress)
            files[src.name] = row["sha256"]
        report = verify_project(saved, progress)
        (stage / ".work").rmdir()
        (stage / CATALOG).rename(stage / DB)
        body = dict(format=FORMAT, created=now(), project=saved.id,
                    catalog_sha256=file_hash(stage / DB, progress), media=files)
        pin = _save(stage, body)
        _check_layout(stage, files)
        check_files(stamps)
        if project.catalog_stamp() != before:
            raise Conflict("백업 중 원장이 바뀌었습니다. 변경을 마친 뒤 다시 실행하세요.")
        progress("백업 검증 완료", 1, 1)
    return dict(out=target, manifest_sha256=pin, project=saved.id, verified=report, private=True)


def _manifest(folder, expected):
    path = folder / MANIFEST
    require(not path.is_symlink() and path.is_file() and path.stat().st_size <= MAX_MANIFEST,
            "전체 백업 목차의 크기와 파일 형식을 확인하세요.")
    stamp = file_identity(path)
    body = path.read_bytes()
    pin = sha256(body).hexdigest()
    require(expected is None or expected == pin, "전체 백업 목차의 지문이 달라졌습니다.")
    data = parse_json(body.decode())
    require(type(data) is dict and set(data) == {"format", "created", "project", "catalog_sha256", "media"}
            and data["format"] == FORMAT and type(data["media"]) is dict,
            "지원하는 전체 백업이 아닙니다. 판본 보관본은 release restore를 사용하세요.")
    identifier(data["project"])
    timestamp(data["created"])
    for name in data["media"]:
        require(re.fullmatch(_MEDIA, name), "잘못된 백업 영상 이름입니다.")
    _check_layout(folder, data["media"])
    return data, pin, {path: stamp}


def restore(folder: Path, target: Path | None = None, progress=quiet, *, expected=None):
    """Verify bytes in place, or copy once to a new project and replay before publication."""
    folder = Path(folder).expanduser().absolute()
    data, pin, stamps = _manifest(folder, expected)
    files = data["media"]

    def transfer(src, wanted, dst=None):
        require(src.is_file() and not src.is_symlink(), f"일반 파일이 아닙니다. {src.name}")
        stamps[src] = file_identity(src)
        if dst is not None:
            _copy(src, dst, progress)
        require(file_hash(dst or src, progress) == wanted, f"전체 백업 지문 불일치 · {src.name}")

    def read(stage):
        transfer(folder / DB, data["catalog_sha256"], stage / CATALOG if stage else None)
        for name, wanted in files.items():
            transfer(folder / "media" / name, wanted, stage / "media" / name if stage else None)
        _check_layout(folder, files)
        check_files(stamps)

    summary = dict(project=data["project"], manifest_sha256=pin, pinned=expected is not None,
                   created=data["created"], assets=len(files), private=True)
    if target is None:
        read(None)
        return dict(summary, verified="bytes")
    _outside(folder.resolve(), target)
    with new_folder(target) as stage:
        stage.chmod(0o700)
        (stage / ".work").mkdir()
        (stage / "media").mkdir()
        read(stage)
        project = Project(stage, read_only=True)
        require(project.id == data["project"], "복원된 원장의 프로젝트 ID가 다릅니다.")
        report = verify_project(project, progress)
        require(not report["unregistered_media"], "원장에 없는 영상이 포함되어 있습니다.")
        progress("복원 검증 완료", 1, 1)
    return dict(summary, out=target, verified=report)


def rescue(source: Path, target: Path, progress=quiet):
    """Recover an offline project's hot journal in a separate copy. Never open its source DB."""
    source = Path(source).expanduser().resolve()
    _outside(source, target)
    require((source / "media").is_dir() and not (source / "media").is_symlink(),
            "원장과 media를 포함한 프로젝트 폴더가 필요합니다.")

    def catalog_files():
        return [name for name in (CATALOG, CATALOG + "-journal", CATALOG + "-wal")
                if name == CATALOG or (source / name).exists() or (source / name).is_symlink()]

    with writer_lock(source), new_folder(target) as stage:
        stage.chmod(0o700)
        stamps = {}
        names = catalog_files()
        # Copy DB and its original recovery log together while all writers are
        # offline. The shared-memory index is transient and must be rebuilt.
        for name in names:
            path = source / name
            require(not path.is_symlink() and path.is_file(), f"잘못된 원장 파일입니다. {name}")
            stamps[path] = file_identity(path)
            if name == CATALOG or stamps[path][2]:
                _copy(path, stage / name, progress)
        copy = Project(stage)
        for info in copy.rows("SELECT id,suffix FROM assets"):
            dest = copy.location(info["id"], info["suffix"])
            path = source / "media" / dest.name
            require(path.is_file() and not path.is_symlink(), f"일반 파일이 필요합니다. {dest.name}")
            stamps[path] = file_identity(path)
            _copy(path, dest, progress)
        report = verify_project(copy, progress)
        progress("복구 사본 검증 완료", 1, 1)
        require(names == catalog_files(), "복구 중 원장 파일 구성이 바뀌었습니다.")
        check_files(stamps)
    return dict(out=target, project=copy.id, verified=report, copied_logs=names[1:],
                scope="registered_only", private=True)


def remnants(project: Project, progress=quiet):
    """Only suggest studio-named, unregistered files. Never follow symlinks."""
    registered = {r["id"] + r["suffix"] for r in project.rows("SELECT id,suffix FROM assets")}
    items, other, candidates = [], [], []
    for name, pattern in (("media", _MEDIA), (".work", r"tmp[a-z0-9_]{8}\.[a-z0-9]{1,12}")):
        directory = project.root / name
        require(not directory.is_symlink(), "관리 폴더에 링크가 있습니다.")
        for p in sorted(directory.iterdir()):
            if name == "media" and p.name in registered:
                continue
            relative = p.relative_to(project.root).as_posix()
            if not re.fullmatch(pattern, p.name) or not stat.S_ISREG(p.lstat().st_mode):
                other.append(relative)
                continue
            candidates.append((p, relative, file_identity(p)))
    # A kill *after* COMMIT can leave a second name for a registered video.
    # Move linked names only when every name belongs to the unregistered set.
    links = Counter(stamp[:2] for _, _, stamp in candidates)
    for p, relative, stamp in candidates:
        if p.lstat().st_nlink != links[stamp[:2]]:
            other.append(relative)
            continue
        items.append(dict(path=relative, stamp=stamp, sha256=file_hash(p, progress)))
        check_files({p: stamp})
    body = dict(project=project.id, items=items, manual=other)
    return dict(body, bytes=sum(x["stamp"][2] for x in items),
                confirmation=sha256(dumps(body).encode()).hexdigest())


def quarantine(project: Project, target: Path, confirmation: str, progress=quiet):
    """Caller holds writer_lock. Keep an external manifest even after a partial move."""
    _outside(project.root, target)
    plan = remnants(project, progress)
    if confirmation != plan["confirmation"]:
        raise Conflict("미등록 파일 목록이 달라졌습니다. project remnants를 다시 확인하세요.")
    require(plan["items"], "분리할 임시 파일이 없습니다.")
    verify_project(project, progress)
    require(target.parent.stat().st_dev == project.root.stat().st_dev, "같은 파일시스템의 새 폴더를 지정하세요.")
    with new_folder(target) as stage:
        stage.chmod(0o700)
        for name in ("media", ".work"):
            (stage / name).mkdir()
        _save(stage, dict(plan, format="visualreflex.quarantine/1", created=now()))
    # Publish the recovery record first. A cancelled operation leaves every file
    # in exactly one of the two locations. Never unlink a partially moved set.
    moved = {}
    for i, row in enumerate(plan["items"]):
        progress("미등록 파일 분리", i, len(plan["items"]))
        source = project.root / row["path"]
        dest = target / row["path"]
        require(not source.parent.is_symlink() and not dest.parent.is_symlink()
                and not target.is_symlink(), "분리 경로가 바뀌었습니다.")
        # SIGKILL between link and COMMIT may leave two names for one inode.
        # Renaming the first updates ctime on both. Compare the post-move stamp.
        key = row["stamp"][:2]
        check_files({source: moved.get(key, row["stamp"])})
        publish_noreplace(source, dest)
        moved[key] = file_identity(dest)
    return dict(out=target, moved=len(plan["items"]), bytes=plan["bytes"], manual=plan["manual"])
