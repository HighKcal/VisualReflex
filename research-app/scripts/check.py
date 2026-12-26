"""Run the local regression suite and preserve the exact working sources."""
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import platform
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
from zipfile import ZipFile, ZipInfo, ZIP_DEFLATED

import av
import cv2
import numpy as np
import PySide6

APP = Path(__file__).resolve().parents[1]
ROOT = APP.parent


def sources():
    paths = [ROOT / name for name in ("README.md", ".gitignore", "AGENTS.md", "scripts/studio", "scripts/vr")]
    paths.extend(APP / name for name in ("README.md", "pyproject.toml", "uv.lock", "scripts/studio",
                                          "scripts/vr", "scripts/python"))
    for folder in (APP / "src", APP / "tests", APP / "scripts", APP / "docs", ROOT / ".agents/skills"):
        paths.extend(p for p in folder.rglob("*") if p.suffix in {".py", ".svg", ".md", ".json", ".yaml"}
                     and p.is_file() and not p.is_symlink() and "__pycache__" not in p.parts)
    return {p.relative_to(ROOT).as_posix(): p.read_bytes() for p in sorted(paths) if p.is_file()}


def git(*args):
    try:
        result = subprocess.run(["git", *args], text=True, cwd=ROOT, capture_output=True)
    except FileNotFoundError:
        return None
    return result.stdout.strip() if not result.returncode else None


def snapshot(files):
    return {name: hashlib.sha256(content).hexdigest() for name, content in files.items()}


def archive_sources(run):
    files = sources()
    modes = {}
    with ZipFile(run / "source.zip", "x", compression=ZIP_DEFLATED) as archive:
        for name, content in files.items():
            member = ZipInfo.from_file(ROOT / name, name)
            modes[name] = oct(member.external_attr >> 16)
            archive.writestr(member, content, compress_type=ZIP_DEFLATED)
    return {"commit": git("rev-parse", "HEAD"), "git": git("status", "--short", "--branch", "-uall"),
            "platform": platform.platform(), "python": platform.python_version(), "cpu": platform.machine(),
            "sqlite": sqlite3.sqlite_version, "qt": PySide6.__version__, "numpy": np.__version__,
            "av": av.__version__, "ffmpeg": av.library_versions, "opencv": cv2.__version__,
            "source_sha256": snapshot(files), "source_modes": modes}


def changed(info):
    files = sources()
    return (snapshot(files) != info["source_sha256"] or
            {key: oct((ROOT / key).stat().st_mode) for key in files} != info["source_modes"])


def main():
    run = ROOT / "artifacts" / "qa" / "runs" / datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S.%fZ")
    run.mkdir(parents=True)
    print("기록 폴더", run.relative_to(ROOT), flush=True)
    env = os.environ.copy()
    env.update(PYTHONPATH=str(APP / "src"), QT_QPA_PLATFORM="offscreen",
               XDG_CONFIG_HOME=str(run / "config"))
    command = [sys.executable, "-B", "-W", "error", "-m", "unittest", "discover", "-s", "tests", "-v"]
    info = {"run": run.name, **archive_sources(run), "cwd": APP.name, "command": ["./scripts/python", *command[1:]]}
    with TemporaryDirectory(dir=run, prefix="work-") as temp:
        env.update(TMPDIR=temp)
        with (run / "tests.log").open("x", encoding="utf-8") as log:
            result = subprocess.run(command, cwd=APP, env=env, stdout=log, stderr=subprocess.STDOUT)
    info["exit"] = result.returncode
    info["changed_during_test"] = changed(info)
    (run / "run.json").write_text(json.dumps(info, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print("\n".join((run / "tests.log").read_text(encoding="utf-8").splitlines()[-10:]))
    if info["changed_during_test"]:
        print("검사 도중 소스가 바뀌었습니다. 최종 검사를 다시 실행하세요.")
    return result.returncode or int(info["changed_during_test"])


if __name__ == "__main__":
    raise SystemExit(main())
