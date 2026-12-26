"""Cross-check the CLI with Studio. Use --generated without any local footage or projects."""
import argparse
from datetime import datetime, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
from shutil import copytree
import subprocess
import sys
from unittest.mock import patch

import cv2
import numpy as np
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication, QFileDialog, QMessageBox

from check import ROOT, archive_sources, changed
from check_motion_real import DIGEST, SOURCE, START, STOP, check
from check_workflow_real import modal, spin, wait
from read_samples import Samples
from visualreflex.media import file_hash
from visualreflex.project import Project
from visualreflex.stream_reader import replay
from visualreflex.ui.annotation import AnnotationDialog
from visualreflex.ui.editor import Editor
from visualreflex.ui.theme import apply_theme
from visualreflex.ui.variations import VariationsDialog
from visualreflex.ui.window import Studio


def call(p, *args):
    """Run the public executable from a different cwd without a window system."""
    command = [str(ROOT / "scripts/vr"), "-p", str(p), "--json", *map(str, args)]
    env = {key: val for key, val in os.environ.items()
           if key not in {"DISPLAY", "WAYLAND_DISPLAY", "QT_QPA_PLATFORM", "PYTHONPATH"}}
    proc = subprocess.run(command, cwd=p.parent, env=env, capture_output=True, text=True, timeout=180)
    record = dict(command=command, exit=proc.returncode, stderr=proc.stderr)
    with (p.parent / "calls.jsonl").open("a", encoding="utf8") as log:
        print(json.dumps(dict(record, stdout=proc.stdout), ensure_ascii=False), file=log)
    check(proc.returncode == 0 and len(proc.stdout.splitlines()) == 1, (record, proc.stdout[:1500]))
    msg = json.loads(proc.stdout)
    check(msg["ok"] and msg["schema"] == "visualreflex.cli/1", record)
    return msg["result"]


def rgb(filename):
    return cv2.cvtColor(cv2.imread(str(filename)), cv2.COLOR_BGR2RGB)


def inspect_gui(folder, p, video, label, child, original, preview, queue, controls):
    errors = []
    app = QApplication.instance()
    w = Studio()
    w.show()
    v = w.viewer
    screen = {}

    def unexpected():
        box = app.activeModalWidget()
        if isinstance(box, QMessageBox):
            errors.append(box.text())
            box.reject()

    def ready():
        wait(lambda: not v.waiting)
        check(v.rgb is not None and v.position == v.cursor, v.empty_note.text())

    def capture(widget, name):
        spin(60)
        check(widget.grab().save(str(folder / f"{name}.png")), name)
        check(not errors, str(errors))

    def draft(d):
        wait(lambda: d.rgb is not None)
        check((d.revision.id, d.revision.rev, d.revision.state) == (label["id"], 1, "draft"), "주석 수정본")
        data = d._label()
        check((data.event, data.start, data.stop, data.risk, data.outcome)
              == ("FIELD", START, STOP, "unknown", "unknown"), "주석 구간 또는 판정")
        check(set(data.track) == set(range(START, STOP)), "26장 추적 제안")
        capture(d, "draft")
        screen.update(observations=len(data.track), label=d.revision.id)

    def variations(d):
        d.reset()
        d.mode.setCurrentIndex(0)
        d.baseline.setChecked(False)
        for field, text in dict(brightness="-18,18", noise="5", seed="11").items():
            d.fields[field].setText(text)
        d.refresh()
        check(len(d.choices) == len(controls) == 3, d.warning.text())
        screen["control_rgb_sha256"] = []
        for i, rgb_frame in enumerate(controls):
            d.listing.setCurrentRow(i)
            d.slider.setValue(7)
            check(d.confirm.isEnabled() and np.array_equal(d.viewer._rgb, rgb_frame), f"한 항목씩 변경 {i}")
            screen["control_rgb_sha256"].append(sha256(rgb_frame).hexdigest())
        capture(d, "conditions")

    def editor(d):
        modal(d.variants_btn.click, VariationsDialog, variations)
        with patch.object(QFileDialog, "getOpenFileName", return_value=(str(queue), "")):
            d.load_queue()
        check(len(d.queue) == 2, "CLI 조건 목록을 읽을 수 없습니다.")
        d.load_entry(0)
        d.preview()
        d.slider.setValue(7)
        d.preview()
        check(np.array_equal(d.b._rgb, preview), "CLI와 Qt 편집기 미리보기 차이")
        capture(d, "editor")
        with patch.object(QFileDialog, "getSaveFileName", return_value=(str(folder / "gui-queue.json"), "")):
            d.save_queue()

    watchdog = QTimer()
    watchdog.timeout.connect(unexpected)
    watchdog.start(100)
    saved = sys.excepthook
    sys.excepthook = lambda typ, exc, tb: errors.append(repr(exc))
    try:
        w.set_project(Project(p))
        ready()
        v.select(video, START + 7)
        ready()
        v.change_range(START, STOP)
        ready()
        check(v.position == START + 7 and np.array_equal(v.rgb, original), "CLI 추출과 Qt 원본 화소 차이")
        capture(w, "source")
        modal(lambda: w.annotate(annotation=label["id"]), AnnotationDialog, draft)
        modal(w.edit_btn.click, Editor, editor)
        v.select(child, 7)
        ready()
        check(v.position == 7 and np.array_equal(v.rgb, preview), "생성한 CLI 합성 영상의 Qt 화소 차이")
        capture(w, "child")
        screen.update(source_ordinal=START + 7, source_rgb_sha256=sha256(original).hexdigest(),
                      output_ordinal=7, output_rgb_sha256=sha256(preview).hexdigest())
    finally:
        w.close()
        app.processEvents()
        watchdog.stop()
        sys.excepthook = saved
    check(not errors, str(errors))
    return screen


def video_workflow(folder):
    p = folder / "cli.vrstudio"
    check(file_hash(SOURCE) == DIGEST, "공개 촬영 파일 지문")
    call(p, "project", "create", "--apply")
    source = call(p, "video", "import", SOURCE, "--origin", "recording", "--rights", "local", "--apply")
    v = source["items"][0]["id"]
    call(p, "mark", "add", v, "--start", START, "--stop", STOP, "--name", "비행", "--apply")
    frames = call(p, "frame", "extract", v, "--at", START + 7, "--out", "extraction")
    call(p, "frame", "verify", v, frames["manifest"])
    call(p, "frame", "track", v, "--mark", "비행", "--box", "199.5,129,18,14", "--method", "color",
         "--out", "track.json")
    label = call(p, "label", "draft", v, "--mark", "비행", "--event", "FIELD", "--target", "미계측",
                 "--subject", "노란 공", "--track", "track.json", "--basis", "화면 이동만 확인",
                 "--actor", "CLI QA", "--apply")
    sheet = call(p, "review", "sheet", v, "--label", label["id"], "--samples", 6, "--focus", "--out", "review")
    call(p, "review", "verify", "review", "--sha256", sheet["manifest_sha256"])
    before = call(p, "project", "verify", "--out", "before.json")
    factors = call(p, "edit", "plan", v, "--mark", "비행", "--one-factor", "--brightness=-18,18",
                   "--noise", "5", "--seed", "11", "--out", "factors.json")
    check([(r["look"]["brightness"], r["look"]["noise"], r["look"]["seed"]) for r in factors["items"]]
          == [(-18, 0, 0), (18, 0, 0), (0, 5, 11)], "기준과 고정 시드")
    controls = [rgb(call(p, "edit", "preview", v, "--queue", factors["queue"], "--item", i, "--at", 7,
                         "--out", f"factor-{i}.png")["out"]) for i in range(3)]
    queue = folder / "queue.json"
    plan = call(p, "edit", "plan", v, "--mark", "비행", "--motion", "track.json", "--paths", "left,right",
                "--tempos", "2", "--out", queue)
    image = call(p, "edit", "preview", v, "--queue", queue, "--item", 0, "--at", 7, "--out", "preview.png")
    check((image["source_ordinal"], image["object_ordinal"]) == (282, 289), "배경과 물체 순번")
    made = call(p, "edit", "render", v, "--queue", queue, "--apply")
    check(made["created"] == 2, "합성 2편")
    children = [r["id"] for r in made["items"]]
    pairs = call(p, "review", "compare", v, *children, "--frames", "275,282,300", "--out", "pair")
    proof = call(p, "review", "verify", "pair", "--sha256", pairs["manifest_sha256"])
    check(proof["frames"] == 12 and proof["missing_frames"] == 0, "합성 시트 장 대조")
    screen = inspect_gui(folder, p, v, label, children[0], rgb(frames["first"]), rgb(image["out"]), queue, controls)
    other = call(p, "edit", "plan", v, "--queue", "gui-queue.json")
    check([r["recipe_sha256"] for r in plan["items"]] == [r["recipe_sha256"] for r in other["items"]],
          "Qt에서 다시 저장한 조건 지문")
    again = call(p, "edit", "render", v, "--queue", "gui-queue.json", "--apply")
    check(again["skipped"] == 2 and again["created"] == 0, "조건 중복 재실행")
    check(file_hash(SOURCE) == DIGEST, "검증 후 원본 지문")
    verified = call(p, "project", "verify", "--against", before["manifest"], "--sha256", before["manifest_sha256"],
                    "--allow-additions")
    check(verified["changes"]["assets"]["examples"]["added"] == sorted(children), "추가된 편집본 ID")
    return dict(screen=screen, source=DIGEST, object_ordinal=image["object_ordinal"], comparisons=proof,
                created=made["created"], reused=again["skipped"], verified=verified)


def fingerprints(root):
    return {str(f.relative_to(root)): file_hash(f) for f in sorted(root.rglob("*")) if f.is_file()}


def example(folder, name, expected, *, generated=False):
    folder.mkdir()
    p = folder / f"{name}.vrstudio"
    if generated:
        call(p, "project", "demo", "--apply")
    else:
        original = ROOT / "artifacts/예제" / p.name
        before = fingerprints(original)
        copytree(original, p)
        check(before and before == fingerprints(p), "실습용 사본")
    old = call(p, "release", "list")["items"][0]["id"]
    call(p, "project", "verify")
    plan = folder / "plan.json"
    call(p, "dataset", "plan", "--from-version", old, "--out", plan)
    call(p, "dataset", "check", plan)
    current = call(p, "dataset", "freeze", plan, "--name", "CLI 재현", "--apply")["id"]
    diff = call(p, "release", "compare", old, current)
    check(not diff["summary"], "동일한 조건으로 다시 고정할 때 판본 구성 변경")
    call(p, "release", "check", current)
    call(p, "release", "export", current, "--out", "research")
    call(p, "release", "archive", current, "--out", "private.vrset")
    restored = folder / "restored.vrstudio"
    call(restored, "release", "restore", "private.vrset", "--apply")
    project = call(restored, "project", "verify")
    verified = call(restored, "release", "verify", current, "research", "--audit-frames")
    counts, assets, seen = {}, {}, {}
    for part in ("train", "val", "test"):
        samples = Samples(Project(restored, read_only=True), folder / "research", part)
        counts[part] = 0
        for image, frame in samples.frames():
            asset = frame["asset"]
            check(assets.setdefault(asset, part) == part, "분할 간 같은 영상 노출")
            check(image.shape == (frame["height"], frame["width"], 3) and image.dtype == np.uint8, "RGB")
            rows = samples.labels_for(asset, frame["ordinal"])
            check(rows, "승인 주석 없는 장")
            for row in rows:
                event = row["data"]["event"]
                check(seen.setdefault(event, part) == part, "분할 간 같은 사건 노출")
                if name == "실사 관측":
                    check(row["data"]["risk"] == row["data"]["outcome"] == "unknown", "실사 승인 판정")
            counts[part] += 1
    check(tuple(counts.values()) == expected, str(counts))
    audit = verified["frame_audit"]
    check(not any(x["count"] for x in audit["cross_split"].values()), "예제 분할 간 중복")
    check({k: v["frames"] for k, v in audit["by_split"].items()} == counts, "분할별 소비 결과")
    if not generated:
        check(fingerprints(original) == before, "원래 실습 프로젝트 변경")
    return dict(parent=old, id=current, verified=verified, project=project, events=seen, read=counts)


def generated_stream(folder):
    """Start with a new simulation and exercise both public interfaces on a restored copy."""
    folder.mkdir()
    p = folder / "practice.vrstudio"
    call(p, "study", "demo", "--apply")
    version = call(p, "release", "list")["items"][0]["id"]
    fitness = call(p, "dataset", "fitness", "--version", version, "--require", "replay", "--summary")
    check(not fitness["questions"]["early"]["meets_checks"], "모의 판독 대기의 물리 평가 보류")
    cases = call(p, "study", "cases", "--status", "pending")
    check(cases["total"] == 15, "미판독 의뢰")
    backup = call(p, "project", "backup", "--out", "all.vrbackup")
    restored = folder / "restored.vrstudio"
    call(restored, "project", "restore", "all.vrbackup", "--sha256", backup["manifest_sha256"], "--apply")
    check(call(restored, "study", "cases", "--status", "pending") == cases, "복원 후 판독 원장")
    out = folder / "ordered.vrstream"
    pin = call(restored, "stream", "export", version, "--out", out)["manifest_sha256"]
    result = call(restored, "stream", "verify", version, out, "--sha256", pin)
    check(result["pinned"] and (result["streams"], result["frames"], result["labels"]) == (15, 524, 12),
          "복원한 원본과 연속 입력 대조")
    counts = {}
    for part, size in (("train", 171), ("val", 172), ("test", 181)):
        seen = []

        def begin():
            seen.append(0)

            def consume(frame):
                check(frame.ordinal == seen[-1] and frame.rgb.shape == (432, 768, 3), "원본별 입력 순서")
                seen[-1] += 1

            return consume

        counts[part] = replay(out, part, pin, begin)
        check(len(seen) == 5 and sum(seen) == counts[part] == size, f"{part} 분할 읽기")

    first = cases["items"][0]
    asset, ordinal = first["asset"], first["start"]
    item = call(restored, "frame", "extract", asset, "--at", ordinal, "--out", "sample")
    window = Studio()
    window.show()
    try:
        window.set_project(Project(restored))
        viewer = window.viewer
        wait(lambda: not viewer.waiting)
        viewer.select(asset, ordinal)
        wait(lambda: not viewer.waiting)
        check(viewer.position == ordinal and np.array_equal(viewer.rgb, rgb(item["first"])), "CLI와 화면 RGB")
        check(window.grab().save(str(folder / "viewer.png")), "가상 화면 캡처")
    finally:
        window.close()
        QApplication.processEvents()
    return dict(verified=result, read=counts, cases=cases["total"], sample=file_hash(Path(item["first"])),
                project=call(restored, "project", "verify"))


def main():
    parser = argparse.ArgumentParser(description="CLI와 Qt 화면, 원본과 복원한 판본을 대조합니다.")
    parser.add_argument("--generated", action="store_true", help="촬영 자료 없이 새 모의 프로젝트로 검사")
    args = parser.parse_args()
    run = ROOT / "artifacts/qa/cli/workflow" / datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S.%fZ")
    run.mkdir(parents=True)
    print(run, flush=True)
    env = archive_sources(run)
    os.environ["XDG_CONFIG_HOME"] = str(run / "qt-settings")
    app = QApplication([])
    app.setOrganizationName("VisualReflex-Local-QA")
    app.setApplicationName("CLI-Check")
    apply_theme(app)
    report = dict(environment=env, platform=app.platformName(), contacts_measured=False, local_only=True)
    try:
        if args.generated:
            report["generated_stream"] = generated_stream(run / "generated")
        else:
            report["gui"] = video_workflow(run)
            report["real"] = example(run / "real", "실사 관측", (52, 4, 6))
        report["simulation"] = example(run / "simulation", "모의 연습", (96, 27, 36), generated=args.generated)
        report["passed"] = True
    finally:
        report["changed"] = changed(env)
        (run / "run.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf8")
    check(not report["changed"], "검사 중 소스 변경")
    print(json.dumps({k: v for k, v in report.items() if k != "environment"}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
