"""External inputs to the batch allowlist, using the same discovery rules as the CLI."""
from argparse import Namespace
import os
from pathlib import Path
import stat

from ..dataset import digest
from ..media import file_hash, file_identity, stat_identity
from . import dataset, projects
from .common import Problem, event_text_file, read_json


# New commands need a review of their inputs, outputs and side effects before admission.
INTERNAL = {
    "project status", "project rename", "video list", "video info", "video set", "video copy",
    "frame list", "frame extract", "frame track", "mark list", "mark add", "sync show",
    "clock show", "clock export", "review sheet", "review compare", "edit options",
    "edit show", "edit reproduce", "label options", "label list", "label events", "label audit",
    "label show", "label history", "label trace", "label submit", "label return", "label refresh",
    "duplicates list", "duplicates compare", "duplicates decide", "release list", "release show",
    "release check", "release export", "release archive", "release compare", "release footprint",
    "stream export", "study cases", "study history",
}
EXTERNAL = {
    "project verify": {"against": "file"},
    "study source": {"data": "json"}, "study suggest": {"data": "json"},
    "study prepare": {"data": "json", "evidence_file": "file"}, "study evidence": {"file": "file"},
    "video inspect": {"paths": "video"}, "video import": {"paths": "video"},
    "video relink": {"file": "file"}, "clock import": {"file": "file"},
    "sync set": {"pairs": "json"}, "frame verify": {"folder": "frames"},
    "review queue": {"events": "json"}, "review verify": {"folder": "review"},
    "label import": {"file": "file", "frames": "frames"},
    "dataset plan": {"from_plan": "plan", "reference": "reference"},
    "release verify": {"folder": "research"}, "stream verify": {"folder": "research"},
    **{f"edit {action}": {"queue": "file", "motion": "json"} for action in ("plan", "render", "preview")},
    **{f"label {action}": {"data": "json", "track": "json"} for action in ("draft", "revise")},
    **{f"dataset {action}": {"plan": "plan"}
       for action in ("check", "groups", "selection", "distribution", "fitness", "freeze")},
}
ALLOWED = INTERNAL | EXTERNAL.keys()


def bound_paths(args, bound):
    """An ID in a path position cannot silently select an unchecked local file."""
    for field in EXTERNAL.get(args._command, {}):
        old, new = vars(args)[field], bound[field]
        if old == new:
            continue
        for value, resolved in zip(old, new, strict=True) if isinstance(old, list) else [(old, new)]:
            if value != resolved:
                yield value, Path(resolved).expanduser().absolute()


def _sources(args):
    for field, kind in EXTERNAL.get(args._command, {}).items():
        values = vars(args)[field]
        for value in values if isinstance(values, list) else [values]:
            if value is None or value.startswith("@"):
                continue  # A prior step's output is checked against its receipt at binding.
            literal = kind in ("json", "plan") and value.lstrip().startswith(("{", "["))
            if not literal or (field == "events" and event_text_file(value)):
                source = dict(kind=kind, path=str(Path(value).expanduser().absolute()))
                if kind == "video":
                    source.update(recursive=args.recursive, max_files=args.max_files, ingest=args.ingest)
                yield source
            if kind == "plan" and (literal or Path(value).expanduser().is_file()):
                # Only a valid Studio plan can introduce indirect external paths.
                doc = read_json(value)
                if (not isinstance(doc, dict) or doc.get("format") != dataset.FORMAT
                        or not isinstance(doc.get("references"), list)
                        or doc.get("sha256") != digest({k: v for k, v in doc.items() if k != "sha256"})):
                    raise Problem("plan_invalid", "저장한 계획의 형식이나 지문이 다릅니다.", hint=dataset.REPLAN, exit=5)
                for ref in doc["references"]:
                    if not isinstance(ref, dict) or not isinstance(ref.get("path"), str) or not Path(ref["path"]).is_absolute():
                        raise Problem("plan_invalid", "계획의 외부 대조 경로를 확인하세요.", hint=dataset.REPLAN, exit=5)
                    yield dict(kind="reference", path=ref["path"])


def _members(source, path, excluded):
    kind = source["kind"]
    if kind == "video":
        return projects.inputs(Namespace(paths=[path], **source), excluded)
    if kind == "reference" and path.name == "dataset.json":
        return [path, path.parent / "events.jsonl"]
    if kind in ("frames", "review"):
        name = "frames.json" if kind == "frames" else "manifest.json"
        folder = path.parent if path.name == name and not path.is_dir() else path
        if folder.is_symlink():
            raise ValueError(f"링크가 아닌 검증 폴더를 지정하세요. {folder}")
        if kind == "frames":
            return [folder / name, *sorted(p for p in folder.iterdir() if p.match("frame-*.png"))]
        return sorted(folder.iterdir())
    if kind == "research":
        return tree_members(path)
    return [path]


def _raise(error):
    raise error


def tree_members(root):
    """Include empty directories and surface traversal errors in both inputs and receipts."""
    if not stat.S_ISDIR(root.lstat().st_mode):
        raise ValueError(f"링크가 아닌 폴더를 지정하세요. {root}")
    for folder, directories, files in root.walk(on_error=_raise):
        directories.sort()  # Also fixes the traversal order for the recorded directory list.
        for name in directories + sorted(files):
            yield folder / name


def _scan(source, progress, cache, excluded=None):
    path = Path(source["path"])
    record = dict(source=source, files={})
    try:
        if source["kind"] in ("research", "frames", "review") and path.is_symlink():
            raise ValueError(f"검증할 원래 경로를 지정하세요. 링크는 사용할 수 없습니다. {path}")
        target = path.resolve(strict=True)
        item = target.stat()
        record.update(resolved=str(target), identity=[item.st_dev, item.st_ino])
        if source["kind"] == "research":
            record["directories"] = []
        for file in _members(source, path, excluded):
            info = file.lstat()
            if stat.S_ISDIR(info.st_mode) and "directories" in record:
                record["directories"].append(str(file))
                continue
            if not stat.S_ISREG(info.st_mode):
                raise ValueError(f"일반 파일을 지정하세요. {file}")
            name, stamp = str(file), stat_identity(info)
            if name not in cache or cache[name]["identity"] != list(stamp):
                checksum = file_hash(file, progress) if progress is not None else None
                if progress is not None and file_identity(file) != stamp:
                    raise ValueError(f"지문 확인 중 외부 입력이 바뀌었습니다. {file}")
                cache[name] = dict(identity=list(stamp), sha256=checksum)
            record["files"][name] = cache[name]
        if not record["files"]:
            raise FileNotFoundError(path)
    except FileNotFoundError as exc:
        record.update(error="not_found", missing=str(exc.filename or path))
    except Problem as exc:
        if exc.code != "no_videos":
            raise
        record.update(error=exc.code)
    return record


def _collect(sources, progress, excluded=None):
    seen, files = {}, {}
    records = {}
    for key, items in sources.items():
        for source in items:
            token = digest(source)
            if token not in seen:
                seen[token] = _scan(source, progress, files, excluded)
            records.setdefault(key, []).append(seen[token])
    return records


def capture(args, progress):
    """Hash each distinct file once. Consume a plan only after its bytes are pinned."""
    sources = {key: _sources(job["args"]) for key, job in args._jobs.items()}
    if args.jobs != "-" and not args.jobs.lstrip().startswith(("[", "{")):
        sources["$jobs"] = [dict(kind="jobs", path=str(Path(args.jobs).expanduser().absolute()))]
    # A protected folder can be an earlier run. Report exclusions separately so
    # they never become input files or change an existing receipt's identity.
    excluded = {}
    records = _collect(sources, progress, excluded)
    for key, job in args._jobs.items():
        if job["command"] in ("video inspect", "video import"):
            files = {p for row in records.get(key, []) for p in row["files"]}
            projects.check_file_count(len(files), job["args"].max_files)
    if "$jobs" in records and read_json(args.jobs) != args._spec:
        raise Problem("inputs_changed", "지문을 확인하는 동안 작업 목록이 바뀌었습니다.", exit=4)
    guard(records)
    files = {name for entries in records.values() for r in entries for name in r["files"]}
    unavailable = [dict(id=key, path=r.get("missing", r["source"]["path"]), error=r["error"])
                   for key, entries in records.items() for r in entries if "error" in r]
    info = dict(inputs_sha256=digest(records), input_files=len(files),
                unavailable_count=len(unavailable), unavailable=unavailable[:5], **projects.exclusion_report(excluded))
    return records, info


def changes(before, after):
    return sorted(key for key in before.keys() | after.keys() if before.get(key) != after.get(key))


def require_layout(records, frozen):
    """Earlier /2 receipts pinned files but had no evidence of the verified directory layout."""
    blocked = sorted(key for key, rows in records.items() if key in frozen and any(
        r["source"]["kind"] == "research" and "directories" not in r for r in rows))
    if blocked:
        raise Problem("inputs_changed", "구판 기록에 검증한 연구 폴더의 하위 폴더 목록이 없습니다. " + ", ".join(blocked[:5]),
                      hint="저장 결과를 대조한 뒤 폴더 검증과 남은 작업만 batch check하고 새 폴더에서 실행하세요.",
                      details=dict(resumable=False, blocked=blocked), exit=4)


def restored(old, new):
    """Allow only previously absent files, never a changed collection or replacement."""
    return (len(old) == len(new) and
            all(a == b or (a.get("error") == "not_found" and not a["files"] and "identity" not in a
                           and a["source"] == b["source"] and len(b["files"]) == 1
                           and b["source"]["path"] in b["files"] and "error" not in b)
                for a, b in zip(old, new)))


def compare(records, progress):
    """Check the recorded absolute sources even when verifying from another directory."""
    sources = {key: [entry["source"] for entry in entries] for key, entries in records.items()}
    current = _collect(sources, progress)
    guard(current)
    keys = changes(records, current)

    def members(snapshot):
        entries = {}
        for key in keys:
            for row in snapshot[key]:
                entries.update(row["files"])
                entries.update(dict.fromkeys(row.get("directories", ())))
        return entries

    old, new = members(records), members(current)
    diff = dict(added=new.keys() - old.keys(), missing=old.keys() - new.keys(),
                changed={k for k in old.keys() & new.keys() if old[k] != new[k]})
    return dict(same_inputs=not keys, input_changes=len(keys), changed_inputs=keys,
                input_differences={k: dict(count=len(v), examples=sorted(v)[:5]) for k, v in diff.items()})


def _unchanged(record):
    source, files = record["source"], record["files"]
    path = source["path"]
    # The common case at a transaction boundary is a previously resolved, regular file.
    if (not record.get("error") and record["resolved"] == path and len(files) == 1 and path in files
            and source["kind"] in ("jobs", "file", "json", "plan", "video")):
        return list(stat_identity(os.lstat(path))) == files[path]["identity"]
    return _scan(source, None, files.copy()) == record


def guard(records):
    try:
        distinct = {id(row): row for rows in records.values() for row in rows}
        changed = {index for index, row in distinct.items() if not _unchanged(row)}
        if not changed:
            return
        changes = [key for key, rows in records.items() if any(id(r) in changed for r in rows)]
        message = "외부 입력이 바뀌었습니다. " + ", ".join(changes[:5])
    except (OSError, ValueError, Problem) as exc:
        message = f"외부 입력을 다시 확인할 수 없습니다. {exc}"
    raise Problem("inputs_changed", message, exit=4,
                  hint="단계별 저장 결과를 확인하고 batch check로 남은 작업을 다시 검사하세요.")
