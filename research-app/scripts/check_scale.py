"""Measure Studio on generated videos only. Run via ./scripts/python scripts/check_scale.py."""
import argparse
from collections import Counter, defaultdict
from contextlib import contextmanager
from dataclasses import replace
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import resource
import statistics
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import perf_counter
from zipfile import ZipFile

from check import ROOT, archive_sources, git


def require(ok, detail):
    if not ok:
        raise RuntimeError(detail)


def size(folder):
    return sum(p.stat().st_size for p in folder.rglob("*") if p.is_file())


def cli(*args):
    command = [sys.executable, "-B", "-P", "-m", "visualreflex.cli", "--json", *map(str, args)]
    result = subprocess.run(command, capture_output=True, text=True, timeout=120)
    require(result.returncode == 0, (args, result.stderr[-800:], result.stdout[-800:]))
    response = json.loads(result.stdout)
    require(response["ok"] and response["schema"] == "visualreflex.cli/1", args)
    return response["result"]


def gui(project, row, total, measure):
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication
    from visualreflex.ui.annotation import AnnotationDialog
    from visualreflex.ui.datasets import DatasetDialog
    from visualreflex.ui.theme import apply_theme
    from visualreflex.ui.window import Studio

    errors = []
    sys.excepthook = lambda kind, exc, tb: errors.append(repr(exc))
    app = QApplication([])
    app.setOrganizationName("VisualReflex-Scale")
    app.setApplicationName("Studio")
    require(app.platformName() == "offscreen", "가상 화면을 확인하세요.")
    apply_theme(app)

    def ready(view):
        deadline = perf_counter() + 10
        while view.rgb is None:
            require(not errors and perf_counter() < deadline, errors or "화면 응답 시간 초과")
            QTest.qWait(2)
        app.processEvents()

    studio = Studio()
    studio.resize(1280, 768)
    studio.show()
    app.processEvents()
    editor = None
    try:
        with measure("qt_open"):
            studio.set_project(project)
            ready(studio.viewer)
        with measure("qt_catalog"):
            dialog = DatasetDialog(project, row.asset, studio)
            dialog.show()
            app.processEvents()
        panel = dialog.catalog
        require(panel.model.rowCount() == total and not dialog.splits.current.issues, "목록·분할 불일치")
        with measure("qt_filter"):
            panel.search.setText(row.label.event)
            app.processEvents()
        require([r.key for r in panel.model.rows] == [(row.asset, row.id)], "목록 검색 불일치")
        dialog.close()
        with measure("qt_label"):
            editor = AnnotationDialog(project, row.asset, 0, 12, 0, studio, annotation=row.id)
            editor.show()
            ready(editor)
        require(editor.revision == row, "화면 주석 불일치")
    finally:
        if editor:
            editor.close()
        studio.close()
        app.processEvents()
    require(not editor.worker.isRunning(), "주석 작업 미종료")
    require(not studio.viewer.worker.isRunning() and not errors, errors or "관찰실 작업 미종료")


def worker(n):
    from support import movie, sample
    from visualreflex.audit import verify_project
    from visualreflex.dataset import plan
    from visualreflex.distribution import distribution
    from visualreflex.duplicates import find_duplicates
    from visualreflex.edit import Recipe
    from visualreflex.effects import Look
    from visualreflex.labels import LabelBook, Label, Observation
    from visualreflex.media import Reader
    from visualreflex.project import Project
    from visualreflex.render import render, reproduce

    times = defaultdict(list)
    temps = []
    root = Path.cwd()

    @contextmanager
    def measure(key):
        start = perf_counter()
        yield
        times[key].append(round((perf_counter() - start) * 1000, 4))

    def progress(phase, current, total):
        if phase == "영상 등록":
            temps.append(size(project.root / ".work"))

    load = os.getloadavg()
    with measure("generate"):
        paths = [root / f"sim-{i}.mov" for i in range(n)]
        for i, path in enumerate(paths):
            movie(path, count=12, variant=i % 40, start=900 * (i // 40))
    fingerprint = hashlib.sha256(b"".join(hashlib.sha256(p.read_bytes()).digest() for p in paths)).hexdigest()
    with measure("create"):
        project = Project.create(root / "scale.vrstudio")
    with measure("import"):
        keys = [project.import_video(path, progress, initial=dict(
            origin="simulation", rights="allowed", session=f"s{i % 40}")) for i, path in enumerate(paths)]
    require(len(set(keys)) == n, "반입한 영상 수 불일치")
    with measure("seek"):
        for i, key in enumerate(keys):
            with Reader(project.path(key), project.index(key), cache_bytes=1) as reader:
                for j in (11, 0, 6):
                    require((reader.frame(j) == sample(j, variant=i % 40)).all(), (i, j))

    book = LabelBook(project)
    rows = []
    with measure("draft"):
        for i, key in enumerate(keys):
            for j in range(10):
                label = Label(f"sim-{i:04d}-{j}", "공", "모의 표적", j, j + 1, basis="화면 위치만 관측",
                              track={j: Observation(box=(12+j, 35, 17, 17))})
                rows.append(book.save(key, label, "작성"))
    revised = []
    with measure("revise"):
        for row in rows[::10]:
            revised.append(book.save(row.asset, replace(row.label, notes="확인"), "작성",
                                     annotation=row.id, expected=row.rev, reason="메모"))
    with measure("review"):
        for row in revised:
            submitted = book.transition(row.id, row.rev, "submitted", "작성")
            book.transition(row.id, submitted.rev, "approved", "검수")
    with measure("render"):
        edit = render(project, keys[0], "반전", Recipe(0, 12, Look(mirror=True)), progress)
    with measure("reproduce"):
        copy = reproduce(project, edit, progress)
    with measure("open"):
        project = Project(project.root)
    book = LabelBook(project)
    for row in rows[-10:]:
        with measure("get"):
            loaded = book.get(row.id)
        require(loaded.rev == (4 if row.label.start == 0 else 1), "라벨 이력 불일치")
        with measure("per_video"):
            latest = book.latest(row.asset)
        require(len(latest) == 10 and loaded in latest, "영상별 주석 조회 불일치")
    with measure("events"):
        require(len(book.events()) == 10*n, "사건 수 불일치")
    with measure("plan"):
        preview = plan(project)
    with measure("distribution"):
        counts = distribution(preview)
    require(not counts.blocked and counts.values("labels")[-1] == counts.values("boxes")[-1] == n,
            preview.issues or counts.counts)
    require(preview.assignment[keys[0]] == preview.assignment[edit] == preview.assignment[copy],
            "편집 계보 분할 누수")
    with measure("duplicates"):
        pairs = find_duplicates(project)
    require(any({p.a, p.b} == {edit, copy} and p.kind in ("file", "frames") for p in pairs),
            "재현한 편집 쌍을 찾지 못했습니다.")
    with measure("verify"):
        audit = verify_project(project)
    require(audit["assets"] == n + 2 and audit["frames"] == 12*(n + 2) and audit["annotations"] == 10*n + 2
            and audit["revisions"] == 13*n + 2 and not audit["stale"] and not audit["unregistered_media"], audit)

    args = ("-p", project.root)
    with measure("cli_start"):
        cli("system", "info")
    target = rows[-1]
    with measure("cli_search"):
        found = cli(*args, "label", "list", "--event", target.label.event)
    require(found["total"] == 1 and found["items"][0]["id"] == target.id, "CLI 검색 불일치")
    jobs = [dict(id=f"s{i}", args=["label", "show", r.id]) for i, r in enumerate(rows[-32:])]
    batch = root / "batch"
    with measure("batch"):
        report = cli(*args, "batch", "run", json.dumps(jobs), "--out", batch, "--summary")
    require(report["complete"] and report["succeeded"] == len(jobs), report)
    with measure("batch_verify"):
        receipt = cli(*args, "batch", "verify", batch, "--summary", "--sha256", report["latest_sha256"])
    require(receipt["complete"] and receipt["pinned"] and receipt["succeeded_count"] == len(jobs), receipt)
    gui(project, target, audit["annotations"], measure)
    require(len(temps) == n + 2 and not list((project.root / ".work").iterdir()), "임시 영상 점검 실패")
    disk = dict(input=sum(p.stat().st_size for p in paths), project=size(project.root),
                database=project.db_path.stat().st_size, batch=size(batch), temp_max=max(temps))
    print(json.dumps(dict(n=n, input_sha256=fingerprint, audit=audit, splits=counts.values("labels"),
                          duplicates=Counter(p.kind for p in pairs), jobs=len(jobs), ms=times,
                          bytes=disk, rss_kib=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
                          cli_rss_kib=resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss,
                          load_average=[load, os.getloadavg()])))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--videos", type=int, nargs="+", default=[10, 100])
    parser.add_argument("--repeat", type=int, default=3)
    parser.add_argument("--ref", help="Measure src from this local Git revision with the same fixture and interpreter")
    args = parser.parse_args()
    if not 1 <= args.repeat or min(args.videos) < 4:
        parser.error("반복은 1회 이상, 영상은 4개 이상 지정하세요.")
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S.%fZ")
    run = ROOT / "artifacts/qa/shipping/scale" / stamp
    run.mkdir(parents=True)
    print(run.relative_to(ROOT), flush=True)
    info = dict(run=stamp, **archive_sources(run), args=vars(args), results=[], complete=False)
    info["processor"] = next(line.split(":")[-1].strip() for line in Path("/proc/cpuinfo").read_text().splitlines()
                             if line.startswith("model name"))
    def save():
        (run / "run.json").write_text(json.dumps(info, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    with TemporaryDirectory(dir=run) as temp:
        app = Path(temp) / "research-app"
        with ZipFile(run / "source.zip") as files:
            for path in files.namelist():
                if not args.ref or not path.startswith("research-app/src/"):
                    files.extract(path, temp)
        if args.ref:
            ref = git("rev-parse", "--verify", "--end-of-options", args.ref + "^{commit}")
            require(ref, args.ref)
            info["measured_commit"] = ref
            archive = run / "measured.zip"
            subprocess.run(["git", "archive", "--format=zip", f"--output={archive}", ref, "research-app/src"],
                           cwd=ROOT, check=True)
            with ZipFile(archive) as files:
                files.extractall(temp)
        info["measured_src_sha256"] = {p.relative_to(app).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
                                       for p in sorted((app / "src").rglob("*")) if p.is_file()}
        save()
        for n in args.videos:
            for i in range(args.repeat):
                with TemporaryDirectory(dir=run) as work:
                    env = dict(os.environ, PYTHONPATH=os.pathsep.join(str(app / f) for f in ("src", "tests", "scripts")),
                               QT_QPA_PLATFORM="offscreen", XDG_CONFIG_HOME=work, PYTHONHASHSEED="0")
                    result = subprocess.run([sys.executable, "-B", "-P", "-W", "error", "-c",
                                             f"import check_scale; check_scale.worker({n})"],
                                            cwd=work, env=env, stdout=subprocess.PIPE, text=True, check=True)
                trial = json.loads(result.stdout)
                info["results"].append(trial)
                print(n, i + 1, {k: round(statistics.median(v), 2) for k, v in trial["ms"].items()}, flush=True)
                save()
    info["complete"] = True
    save()


if __name__ == "__main__":
    main()
