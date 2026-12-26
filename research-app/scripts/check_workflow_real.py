"""Local, repeatable Qt acceptance exercise with three known, silent recordings.

All review states here are automated UI exercises. No collision or safety
judgement is known for any input. This script never downloads anything.
"""
from __future__ import annotations

import argparse
import csv
from collections import Counter
from datetime import datetime, timezone
from fractions import Fraction
import json
import os
from pathlib import Path
import sys
import time
from unittest.mock import patch

import numpy as np
from PySide6.QtCore import QEventLoop, QTimer
from PySide6.QtWidgets import QApplication, QFileDialog, QInputDialog, QMessageBox

from check import archive_sources, sources, snapshot as source_snapshot
from check_full_hd import SOURCE as THIRD, DIGEST as THIRD_SHA
from check_motion_real import DIGEST, KEYS, PLATE, ROOT, ROUTES, SOURCE, START, STOP, check, path_recipe
from visualreflex.audit import verify_project
from visualreflex.dataset import Policy, plan
from visualreflex.edit import Recipe
from visualreflex.effects import Look
from visualreflex.exchange import read_events, verify_research
from visualreflex.labels import LabelBook
from visualreflex.media import Reader, file_hash
from visualreflex.project import Project
from visualreflex.releases import versions, snapshot
from visualreflex.render import render
from visualreflex.ui.annotation import AnnotationDialog
from visualreflex.ui.catalog import OrganizeDialog
from visualreflex.ui.datasets import CocoSource, DatasetDialog
from visualreflex.ui.distribution import DistributionDialog
from visualreflex.ui.exposure import ReferenceDialog
from visualreflex.ui.editor import Editor
from visualreflex.ui.inspector import Inspector
from visualreflex.ui.motion_editor import MotionEditor
from visualreflex.ui.theme import apply_theme
from visualreflex.ui.trace import TraceDialog
from visualreflex.ui.variations import VariationsDialog
from visualreflex.ui.window import Studio

SECOND = ROOT / "data/real/Skyballslowmotion.ogv"
SECOND_SHA = "73c210bb297affc19cbf7c050c20069765198d86758dca24897eb9a3b5453d69"
NAMES = ["왼쪽 진입", "중앙 진입", "오른쪽 진입", "오른쪽 이탈", "공만 두 배속", "공만 절반 배속"]
ACTOR = "Studio 자동 검증"
REASON = "화면과 저장 절차의 자동 점검. 독립 판독이나 실제 접촉 검증을 수행하지 않음."


def select(combo, key):
    n = combo.findData(key)
    check(n >= 0, f"항목 없음 · {key}")
    combo.setCurrentIndex(n)


def spin(milliseconds):
    loop = QEventLoop()
    QTimer.singleShot(milliseconds, loop.quit)
    loop.exec()


def wait(predicate, maximum=30):
    end = time.monotonic() + maximum
    while not predicate():
        check(time.monotonic() < end, "시간 초과")
        spin(5)


def modal(trigger, cls, run):
    """Use the real nested event loop. Override only native picker paths and prompts."""
    seen, errors = [], []

    def act():
        w = QApplication.activeModalWidget()
        seen.append(w)
        try:
            check(isinstance(w, cls), f"기대한 창 {cls.__name__}, 실제 {type(w).__name__}")
            run(w)
        except Exception as exc:
            errors.append(exc)
        finally:
            if w and w.isVisible():
                if isinstance(w, AnnotationDialog):
                    with patch.object(w, "_confirm", return_value=True):
                        w.reject()
                else:
                    w.reject()

    timer = QTimer(singleShot=True)
    timer.timeout.connect(act)
    timer.start(50)
    trigger()
    timer.stop()
    if errors:
        raise errors[0]
    check(len(seen) == 1, "요청한 Qt 창이 열리지 않았습니다.")


def check_variations(w, output, capture, ready):
    """Separate project so the observation release remains unchanged."""
    project = Project.create(output / "화면 조건.vrstudio")
    source = project.import_video(SOURCE)
    project.update(source, origin="recording", rights="local")
    w.set_project(project)
    ready()
    w.viewer.change_range(START, STOP)
    w.viewer.seek(284)
    ready()
    presets = dict(brightness="-20,20", noise="0,6", seed="7,9", size="210x170", speed="1,2", fps="30")
    previews, entries = [], []

    def setup(d):
        d.mode.setCurrentIndex(1)
        d.baseline.click()
        for key, text in presets.items():
            d.fields[key].setText(text)
        wait(lambda: d.confirm.isEnabled())
        check(len(d.choices) == 12, d.summary.text())
        for i in range(len(d.choices)):
            d.listing.setCurrentRow(i)
            previews.append((d.slider.value(), d.viewer._rgb.copy()))
        capture(d, "12-variations")
        d.resize(784, 552)
        capture(d, "12a-small")
        check(d.confirm.isEnabled() and {k: v for k, v in d.values().items() if v} == presets,
              "조합 입력이 달라졌습니다. 독립된 화면에서 확인하세요.")
        d.confirm.click()

    def enqueue(d):
        modal(d.variants_btn.click, VariationsDialog, setup)
        check(len(d.queue) == 12, "화면·시간 목록")
        entries.extend(d.queue)
        with patch.object(QFileDialog, "getSaveFileName", return_value=(str(output / "conditions.json"), "")):
            d.save_queue()

    def generate(d):
        check(d.queue == entries, "조건 복원")
        capture(d, "12b-queue")
        d.batch.click()
        check(len(d.created) == 12, "일괄 생성")

    modal(w.edit_btn.click, Editor, enqueue)
    ready()
    modal(w.edit_btn.click, Editor, generate)
    ready()
    count = 0
    rows = project.assets()[1:]
    for row, (name, recipe), (j, pixels) in zip(rows, entries, previews, strict=True):
        asset = row["id"]
        check(row["name"] == name and Recipe.from_dict(json.loads(row["recipe"])["edit"]) == recipe, name)
        index = project.index(asset)
        step = int(recipe.speed)
        expected = [[i, None] for i in range(START, STOP, step)]
        check(project.mapping(asset) == expected, "변형 장 대응")
        check(index.timeline.times == tuple(Fraction(i, 30) for i in range(len(expected))), "변형 시각")
        with Reader(project.path(asset), index) as reader:
            check(pixels.shape == (170, 210, 3) and np.array_equal(reader.frame(j), pixels), "미리보기 화소")
        count += len(expected)
    check(count == 234 and not LabelBook(project).latest(), "파생 장 수 또는 근거 없는 주석")
    return dict(settings=presets, outputs=len(rows), frames=count, previews=len(previews),
                project=verify_project(project))


def check_extraction(w, output, capture, ready, observation):
    """Round-trip one previously observed box through generic COCO and another project."""
    viewer = w.viewer
    export = w.export_btn.menu().actions()
    messages = []
    viewer.status.connect(messages.append)
    check((viewer.asset, viewer.start, viewer.stop) == (observation.asset, START, STOP), "추출 범위")
    with patch.object(QFileDialog, "getExistingDirectory", return_value=str(output)):
        export[1].trigger()
    manifest, = output.glob("frames-*/frames.json")
    with patch.object(QFileDialog, "getOpenFileName", return_value=(str(manifest), "")):
        export[-1].trigger()
    check("추출 PNG 26장 대조 통과" in messages[-1], "프레임 추출 대조")
    viewer.status.disconnect(messages.append)
    frame = 287
    bbox = observation.label.track[frame].box
    check(bbox and (manifest.parent / "frame-00000288.png").is_file(), "관측 박스와 PNG")
    doc = dict(images=[dict(id=7, file_name="frame-00000288.png", width=420, height=340)],
               categories=[dict(id=1, name="공")],
               annotations=[dict(id=2, image_id=7, category_id=1, bbox=bbox)])
    path = output / "generic-coco.json"
    path.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
    project = Project.create(output / "프레임 대조.vrstudio")
    a = project.import_video(SOURCE)
    project.update(a, origin="recording", rights="local")
    w.set_project(project)
    ready()

    def choose(d):
        d.actor.setText(ACTOR)
        d.event_id.setText(observation.label.event)
        d.target.setText(observation.label.target)
        with patch.object(QFileDialog, "getOpenFileName", return_value=(str(manifest), "")):
            d.pick.click()
        d.confirm.click()
        check(d.save.isEnabled() and d.manifest == manifest, "시각표 선택")
        capture(d, "13-frames-coco")
        d.save.click()

    def add(d):
        with patch.object(QFileDialog, "getOpenFileName", return_value=(str(path), "")):
            modal(d.import_button.menu().actions()[1].trigger, CocoSource, choose)
        check("추출 PNG 대조 통과" in d.status.text(), "외부 주석 연결 실패")

    modal(w.dataset_btn.click, DatasetDialog, add)
    r, = LabelBook(project).latest(a)
    check(r.state == "draft" and r.label.outcome == r.label.risk == "unknown"
          and r.label.track[frame].box == bbox and file_hash(manifest) in r.reason, "외부 박스 초안")
    return dict(frames=STOP-START, ordinal=frame, box=bbox, manifest_sha256=file_hash(manifest),
                generic_coco_synthesized=True, project=verify_project(project))


def main(output):
    files = {p.name: file_hash(p) for p in (SOURCE, SECOND, THIRD)}
    check(files == {SOURCE.name: DIGEST, SECOND.name: SECOND_SHA, THIRD.name: THIRD_SHA},
          "공개 샘플 원본 지문 불일치")
    output = output.absolute()
    output.mkdir(parents=True, exist_ok=False)
    print(output, flush=True)
    evidence = archive_sources(output)
    os.environ["XDG_CONFIG_HOME"] = str(output / "qt-settings")
    app = QApplication([])
    app.setOrganizationName("VisualReflex-Local-QA")
    app.setApplicationName("Studio")
    apply_theme(app)
    w = Studio()
    w.show()
    v = w.viewer
    errors = []
    summary = {"started_utc": datetime.now(timezone.utc).isoformat(), "platform": app.platformName(),
               "screen": app.primaryScreen().size().toTuple(),
               "run": output.name, "environment": evidence,
               "task": "automated workflow only", "contacts_measured": False, "local_only": True,
               "files": files, "actor": ACTOR}
    sys.excepthook = lambda typ, exc, tb: errors.append(repr(exc))
    watchdog = QTimer()
    watchdog.setInterval(100)

    def unexpected():
        box = app.activeModalWidget()
        if isinstance(box, QMessageBox):
            if (box.windowTitle() == "일부 장의 빈 배경을 맞출 수 없습니다."
                    and "보호 영역과 겹침 3장" in box.text() and "plate_warning" not in summary):
                summary["plate_warning"] = box.text()
                box.grab().save(str(output / "02a-plate-review.png"))
                next(b for b in box.buttons() if b.text() == "보간과 함께 적용").click()
                return
            errors.append(box.text())
            box.reject()

    watchdog.timeout.connect(unexpected)
    watchdog.start()

    def capture(widget, name):
        spin(90)
        check(widget.grab().save(str(output / f"{name}.png")), name)
        check(not errors, str(errors))

    def ready():
        wait(lambda: not v.waiting)
        check(v.rgb is not None and v.position == v.cursor, v.empty_note.text())

    def arrange(key, name, notes, session, original=True):
        v.select(key)
        ready()

        def change(dialog):
            dialog.tabs.setCurrentIndex(dialog.tabs.count()-1)
            dialog.name.setText(name)
            if original:
                select(dialog.origin, "recording")
            select(dialog.rights, "local")
            dialog.session.setText(session)
            dialog.tags.setText("공개 촬영, 실사 검증" if original else "파생, 시각 변형")
            dialog.notes.setPlainText(notes)
            dialog.accept()

        modal(w.inspect_btn.click, Inspector, change)

    flip = Recipe(START, STOP, Look(mirror=True, contrast=1.08, brightness=12))

    def generate(d):
        for title, (_, x0, x1, tempo) in zip(NAMES, ROUTES, strict=True):
            d.fill(path_recipe(x0, x1, tempo))
            d.name.setText(title + " · 합성")
            d.preview()
            d.add.click()
        capture(d, "02-edit")
        # Record one additional aligned version of the same double-speed path.
        d.fill(path_recipe(210, 210, "2"))

        def align(m):
            m.tabs.setCurrentIndex(2)
            select(m.plate_asset, first)
            m.plate_frame.setValue(PLATE + 1)
            m.align_plate.click()
            fit = m.alignment
            check(fit and fit.rejected == 3 and fit.steps[:3] == ("protected",)*3, "보호선 침범 검사")
            m.frame_no.setValue(293)
            m._seek(292)
            capture(m, "02a-aligned")
            m.plate_view.click()
            m.mask.click()
            check("복원에 쓸" in m.readout.text(), "빈 배경의 복사 위치 표시")
            capture(m, "02d-sampling")
            m.mask.click()
            m.veto_plate.click()
            check(m.alignment.omitted == (292,) and m.alignment.at(292) is None, "현재 장의 배경 복사 제외")
            capture(m, "02e-manual")
            for number in (276, 277, 278, 293):
                m.next_gap.click()
                check(m.frame_no.value() == number, "보간한 장 순회")
            m.veto_plate.click()
            check(m.alignment == fit, "제외한 장 복원")
            summary["plate_review"] = {"excluded_then_restored": 293, "visited": [276, 277, 278, 293]}
            m.accept()
            check(m.motion and m.motion.alignment == fit, "배경 위치 저장 실패")
            summary["plate_fit"] = {"steps": fit.steps, "registered": len(fit.steps) - fit.rejected}

        modal(d.open_motion, MotionEditor, align)
        d.name.setText("배경 정렬 · 공만 두 배속")
        d.preview()
        d.add.click()
        d.fill(flip)
        d.name.setText("반전 · 밝기 보정")
        d.preview()
        d.add.click()
        check(len(d.queue) == 8, "생성 목록 장수")
        d.batch.click()
        check(len(d.created) == 8, f"생성 실패 · {errors}")

    def reopen(d):
        check(d.asset == first and d.slider.value() == 4, "다시 편집할 입력과 장")
        check(d.motion and d.motion.alignment and d.motion.alignment.rejected == 3, "맞춤 조건 누락")
        check(np.array_equal(d.b._rgb, v.rgb), "다시 편집 미리보기와 저장한 합성 영상의 차이")
        capture(d, "02c-variant")
        d.reject()
        summary["reopened_edit"] = {"output_ordinal": 4, "same_rgb": True}

    def review(d):
        d.tabs.setCurrentWidget(d.history)
        d.actor.setText(ACTOR)
        d.history.actions["submitted"].click()
        check(d.revision.state == "submitted", f"제출 실패 · {errors}")
        d.reason.setText(REASON)
        d.history.actions["approved"].click()
        check(d.revision.state == "approved", f"검수 전이 실패 · {errors}")
        check(d.revision.label.outcome == d.revision.label.risk == "unknown", "물리 판정 오류")

    def annotate(d, key):
        wait(lambda: d.rgb is not None)
        d.actor.setText(ACTOR)
        event, subject = {first: ("THROW-01", "노란 공"), second: ("SKY-01", "초록 공"),
                          third: ("FIELD-01", "밥캣 · 고해상도 장면 관측")}[key]
        d.event_id.setEditText(event)
        d.subject.setText(subject)
        d.target.setText("촬영 위치 주변 · 보호 범위 미계측")
        d.basis.setPlainText("실제 촬영·재생 시간비, 보호체 위치, 깊이와 접촉 계측 자료가 없습니다.")
        d.notes.setPlainText(REASON)
        select(d.choices["coverage"], "partial")
        if key == first:
            select(d.choices["movement"], "left")
            d.tabs.setCurrentWidget(d.track)
            seed = KEYS[START]
            d.track.draw(box=(seed.x, seed.y, seed.w, seed.h))
            scores = []
            for i in range(START+1, STOP):
                d.track.color.click()
                wait(lambda: d.rgb is not None)
                check(d.position == i and d.track.pending, f"추적 중단 · {i}")
                scores.append(float(d.track.pending[2]))
                if i == START + 9:
                    capture(d, "03-candidate")
                d.track.adopt.click()
            summary["color_tracking"] = {"proposals": len(scores), "min_score": min(scores)}
            check(len(d.track.track) == STOP - START, "관측 누락")

            def analyze(t):
                check(t.kind.currentData() == "box" and len(t.plot.values) == STOP-START, "관측 그래프 누락")
                t.pick(START+12)
                capture(t, "03-trace")
                t.channel.setCurrentIndex(4)
                check(len(t.plot.values) == STOP-START-1, "연속 관측 변화율 누락")
                trace_file = output / "observation-box.csv"
                with patch.object(QFileDialog, "getSaveFileName", return_value=(str(trace_file), "")):
                    t.export.click()
                with trace_file.open(encoding="utf-8-sig", newline="") as handle:
                    rows = list(csv.DictReader(handle))
                check(len(rows) == STOP-START and not rows[0]["dx_px_per_display_s"], "관측 변화율 시작")
                for i, row in enumerate(rows, START):
                    check(int(row["ordinal"]) == i and row["usage"] == "observation_only", "관측 순번 및 용도")
                    x, _, width, _ = d.track.track[i].box
                    check(abs(float(row["x_px"]) - (x+width/2-.5)) < 1e-8, "중심 좌표")
                    if i > START:
                        prev = float(rows[i-1-START]["x_px"])
                        expected = (float(row["x_px"]) - prev) * 30
                        check(abs(float(row["dx_px_per_display_s"]) - expected) < 1e-7, "관측 변화량")
                summary["observation_csv"] = {"frames": len(rows), "intervals": len(t.plot.values),
                                              "sha256": file_hash(trace_file)}
                t.go.click()

            modal(d.track.analyze.click, TraceDialog, analyze)
            wait(lambda: d.position == START+12 and d.rgb is not None)
        d.save.click()
        check(d.revision is not None, f"주석 저장 실패 · {errors}")
        review(d)
        if key == first:
            capture(d, "04-review")

    research, local = output / "research", output / "local.vrset"
    restored = output / "복원.vrstudio"

    def organize_edits(d):
        c = d.catalog
        select(c.filters["kind"], "derived")
        c.table.selectAll()
        check(set(c.selected_clips()) == {r["id"] for r in children}, "파생본 선택")

        def change(dialog):
            select(dialog.picks["rights"], "local")
            dialog.tags.setText("로컬 검증, 시각 변형")
            check(not dialog.save.isEnabled(), "사용 범위 확인 누락")
            dialog.confirm.click()
            capture(dialog, "02b-organize")
            dialog.save.click()

        modal(c.organize.click, OrganizeDialog, change)
        check(all(p.asset(r["id"])["rights"] == "local" for r in children), "파생 영상 사용권 저장")

    def dataset(d):
        check(d.catalog.select_asset(mirror), "반전본 선택")

        def confirm(child):
            wait(lambda: child.rgb is not None)
            value = child.revision.label
            check(child.revision.state == "proposed" and value.movement == "right", "반전 방향")
            check(len(value.track) == STOP-START, "반전 관측 수")
            review(child)

        modal(d.catalog.annotate.click, AnnotationDialog, confirm)
        d.audit.click()
        check("무결성 확인" in d.status.text(), f"무결성 확인 실패 · {errors}")
        d.tabs.setCurrentWidget(d.splits)
        d.splits.toggles["local"].setChecked(True)
        d.splits.toggles["simulations"].setChecked(False)
        d.splits.recalc.click()
        preview = d.splits.current
        check(not preview.issues and preview.inputs == {first, second, third, mirror}, str(preview.issues))
        check(preview.assignment[mirror] == preview.assignment[first], "원본 분할 불일치")
        check({preview.assignment[a] for a in (first, second, third)} == {"train", "val", "test"}, "독립 영상 미분리")
        check(all(preview.assignment[r["id"]] == preview.assignment[first] for r in children), "파생본 분리")
        summary.update(counts=preview.counts(), warnings=preview.warnings)
        d.tabs.setCurrentWidget(d.catalog)
        capture(d, "05-catalog")
        d.tabs.setCurrentWidget(d.splits)
        capture(d, "06-split")
        d.splits.stats.click()
        stats = QApplication.activeModalWidget()
        check(isinstance(stats, DistributionDialog), "분할 구성표 열기")
        counts = stats.report.counts
        check(stats.report.version is None and stats.report.values("events")[-1] == 3, "원본 사건 집계")
        check(stats.report.values("risk_unknown")[-1] == 4, "실사 위험 미상 집계")
        capture(stats, "06a-distribution")
        stats.close()
        summary["distribution"] = counts
        with patch.object(QInputDialog, "getText", return_value=("로컬 관측 01", True)):
            d.splits.freeze.click()
        check(d.versions.key(), f"판본 고정 실패 · {errors}")
        d.versions.stats.click()
        stats = QApplication.activeModalWidget()
        check(isinstance(stats, DistributionDialog) and stats.report.version == d.versions.key()
              and stats.report.counts == counts, "미리보기와 고정 판본의 분할 집계")
        report = output / "distribution.csv"
        with patch.object(QFileDialog, "getSaveFileName", return_value=(str(report), "")):
            stats.save.click()
        stats.close()
        with report.open(encoding="utf-8-sig", newline="") as f:
            distribution = {r["metric"]: r for r in csv.DictReader(f)}
        check(distribution["frames"]["total"] == "62", "고정판 구성표 저장")
        with patch.object(QFileDialog, "getSaveFileName", return_value=(str(research), "")):
            d.versions.export.click()
        check("검증 통과" in d.versions.result.text(), str(errors))
        for split in ("train", "val", "test"):
            coco = json.loads((research / "annotations" / f"instances_{split}.json").read_text())
            check(len(list((research / "images" / split).glob("*.png"))) ==
                  int(distribution["frames"][split]), "분할별 PNG 수 대조")
            check(len(coco["annotations"]) == int(distribution["boxes"][split]), "분할별 COCO 박스 수 대조")
        capture(d, "07-export")
        with (patch.object(QFileDialog, "getSaveFileName", return_value=(str(local), "")),
              patch.object(QMessageBox, "question", return_value=QMessageBox.Yes)):
            d.versions.backup.click()
        check("저장 완료" in d.versions.result.text(), str(errors))

    def verify(d):
        check(d.splits.policy() == Policy(local=True, simulations=False), "복원 후 포함 조건 변경")
        check(d.splits.current.counts() == summary["counts"], "복원 후 분할 변경")
        d.tabs.setCurrentWidget(d.splits)

        def match(dialog):
            with patch.object(QFileDialog, "getOpenFileNames", return_value=([str(research / "dataset.json")], "")):
                dialog.add.click()
            r = dialog.report
            check(r and not r.changes and not r.conflicts and r.matched == 3, "복원과 기존 분할 불일치")
            capture(dialog, "08a-exposure")
            dialog.keep.click()

        modal(d.splits.cross.click, ReferenceDialog, match)
        check(d.splits.freeze.isEnabled() and len(d.references) == 1, "기존 배정 대조 후 고정 상태")
        d.tabs.setCurrentWidget(d.versions)
        with patch.object(QFileDialog, "getExistingDirectory", return_value=str(research)):
            d.versions.verify.click()
        check("검증 통과" in d.versions.result.text(), str(errors))
        capture(d, "08-restore")

    def reuse(d):
        def motion(m):
            with patch.object(QInputDialog, "getItem", side_effect=lambda *args: (args[3][0], True)):
                m.copy_boxes.click()
            track = LabelBook(w.project).latest(first)[0].label.track
            check(len(m.observed) == STOP-START, "승인 박스 개수")
            for i, box in m.observed.items():
                check((box.x, box.y, box.w, box.h) == track[i].box, "승인 박스 좌표")
            capture(m, "09-reuse")
            summary["reused_boxes"] = len(m.observed)

        modal(d.open_motion, MotionEditor, motion)

    def exchange(coco):
        # Reproduce a linked clip under new local IDs, with no labels or previous policy.
        project = Project.create(output / ("박스 교환.vrstudio" if coco else "사건 교환.vrstudio"))
        a = project.import_video(SOURCE)
        project.update(a, origin="recording", rights="local")
        b = render(project, a, "반전", flip)
        project.update(b, rights="local")
        if not coco:
            for path in (SECOND, THIRD):
                project.update(project.import_video(path), origin="recording", rights="local")
        w.set_project(project)
        ready()

        def exchange_dialog(d):
            if coco:
                part = next(r["split"] for r in events if r["asset"] == first)
                path = research / f"annotations/instances_{part}.json"
                for asset in (a, b):
                    def choose(dialog):
                        select(dialog.source, asset)
                        dialog.actor.setText(ACTOR)
                        dialog.confirm.click()
                        dialog.save.click()

                    with patch.object(QFileDialog, "getOpenFileName", return_value=(str(path), "")):
                        modal(d.import_button.menu().actions()[1].trigger, CocoSource, choose)
                    check("초안 1개" in d.status.text(), f"COCO 입력 실패 · {errors}")
            else:
                for suffix, result in (("csv", "초안 4개"), ("jsonl", "같은 내용 4개")):
                    with (patch.object(QFileDialog, "getOpenFileName",
                                       return_value=(str(research / f"events.{suffix}"), "")),
                          patch.object(QInputDialog, "getText", return_value=(ACTOR, True))):
                        d.import_button.menu().actions()[0].trigger()
                    check(result in d.status.text(), f"사건표 입력 실패 · {errors}")
            capture(d, "11-boxes" if coco else "10-events")
            d.tabs.setCurrentWidget(d.splits)
            expected = {r["sha256"]: r["split"] for r in events}
            groups = d.splits.current.graph.groups
            # Deliberately change all *preview* assignments in the new project.
            # No actual split exposure or approval may be created by the repair.
            original = {k: expected[v["sha256"]] for k, v in d.splits.current.assets.items()}
            wrong = {k: "test" if s == "train" else "train" for k, s in original.items()}
            check(d.recalculate(assignment=wrong), "잘못된 미리보기 대조 준비")

            def repair(dialog):
                with patch.object(QFileDialog, "getOpenFileNames", return_value=([str(research / "dataset.json")], "")):
                    dialog.add.click()
                r = dialog.report
                n = len(set(groups.values()))
                check(n == (1 if coco else 3) and r.matched == n and len(r.changes) == n
                      and not r.conflicts and dialog.apply.isEnabled(), "다른 프로젝트 분할 대조")
                if not coco:
                    capture(dialog, "10a-realign")
                summary["coco_matched" if coco else "event_groups_matched"] = n
                dialog.apply.click()

            modal(d.splits.cross.click, ReferenceDialog, repair)
            check(d.splits.current.assignment == original and not d.splits.current.locked
                  and not d.splits.freeze.isEnabled(), "기존 배정 대응 또는 승인·잠금 상태")

        modal(w.dataset_btn.click, DatasetDialog, exchange_dialog)
        revisions = LabelBook(project).latest()
        check(len(revisions) == (2 if coco else 4) and all(r.state == "draft" for r in revisions), "초안")
        original = next(r for r in revisions if r.asset == a)
        child = next(r for r in revisions if r.asset == b)
        check(child.parent == original.id and child.stale, "상위 검수 근거")
        for r in revisions:
            previous = book.get(r.id)
            check(r.label.event == previous.label.event, "사건 ID")
            check(r.label.outcome == r.label.risk == "unknown", "실제 접촉이 전파됨")
            check({i: x.box for i, x in r.label.track.items()} ==
                  {i: x.box for i, x in previous.label.track.items()}, "교환 후 박스 불일치")
        draft_plan = plan(project, Policy(local=True))
        check(not draft_plan.inputs and draft_plan.graph.groups[a] == draft_plan.graph.groups[b], "누수·승인")
        summary["coco_import" if coco else "csv_jsonl_import"] = verify_project(project)

    try:
        capture(w, "00-start")
        with (patch.object(QInputDialog, "getText", return_value=("실사 관측", True)),
              patch.object(QFileDialog, "getExistingDirectory", return_value=str(output))):
            w.welcome.new_button.click()
        p = w.project
        paths = [str(p) for p in (SOURCE, SECOND, THIRD)]
        with patch.object(QFileDialog, "getOpenFileNames", return_value=(paths, "")):
            w.import_btn.click()
        ready()
        first, second, third = (r["id"] for r in p.assets())
        arrange(third, "밥캣 · 야외 관측", "USFWS/NCTC · 2014 · "
                "https://commons.wikimedia.org/wiki/File:Bobcat_(Lynx_rufus).webm", "Field-2014")
        arrange(second, "바운스 · 고속 촬영", "Bcjordan · CC BY-SA 3.0 · "
                "https://commons.wikimedia.org/wiki/File:Skyballslowmotion.ogv", "Sky-2009")
        arrange(first, "야외 투척", "Nesnad · CC BY-SA 4.0 · "
                "https://commons.wikimedia.org/wiki/File:Throwing-slowmotion-man2013.ogv", "Throw-2013")
        for key, name, a, b in [(first, "투척과 비행", START, STOP), (first, "던지는 순간", 250, START),
                                (first, "통과 후", STOP, 340), (second, "바운스 일부", 18, 24),
                                (third, "관측 일부", 140, 144)]:
            p.save_mark(key, name, a, b)
        v.select(first, START)
        ready()
        v.in_btn.click()
        v.seek(STOP - 1)
        ready()
        v.out_btn.click()
        v.seek(284)
        ready()
        capture(w, "01-viewer")
        modal(w.edit_btn.click, Editor, generate)
        ready()
        children = p.assets()[3:]
        mirror = children[-1]["id"]
        aligned = json.loads(children[-2]["recipe"])
        check(aligned["physical_truth"] == "invalid" and aligned["edit"]["version"] == 2
              and aligned["edit"]["motion"]["alignment"]["steps"] ==
              json.loads(json.dumps(summary["plate_fit"]["steps"])), "정렬한 편집 이력")
        v.select(children[-2]["id"], 4)
        ready()
        modal(w.variant.trigger, Editor, reopen)
        v.select(mirror)
        ready()
        modal(w.dataset_btn.click, DatasetDialog, organize_edits)
        for key, a, b in [(first, START, STOP), (second, 18, 24), (third, 140, 144)]:
            v.select(key, a)
            ready()
            v.change_range(a, b)
            modal(w.label_btn.click, AnnotationDialog, lambda dialog: annotate(dialog, key))
        book = LabelBook(p)
        for row in children[:-1]:
            r, = book.latest(row["id"])
            check(r.state == "proposed" and not r.label.track and
                  r.label.risk == r.label.outcome == "unknown", "합성본 물리 정답 전파 오류")
        v.select(first, 284)
        ready()
        modal(w.dataset_btn.click, DatasetDialog, dataset)
        check(not plan(p, Policy(local=True, task="contact")).inputs, "실측 접촉 입력 오류")
        check(not plan(p, Policy(local=True, task="risk")).inputs, "실측 위험 입력 오류")
        version, = versions(p)
        w.home()
        with (patch.object(QFileDialog, "getExistingDirectory", return_value=str(local)),
              patch.object(QFileDialog, "getSaveFileName", return_value=(str(restored), ""))):
            w.welcome.restore_button.click()
        ready()
        copy = w.project
        check(copy.root == restored and copy.id == p.id, "새 프로젝트 복원 실패")
        check(snapshot(copy, version["id"]) == snapshot(p, version["id"]), "판본 왕복 불일치")
        check(LabelBook(copy).latest() == book.latest(), "검수 왕복 불일치")
        modal(w.dataset_btn.click, DatasetDialog, verify)
        summary["release"] = version
        summary["review_states"] = Counter(r.state for r in book.latest())
        summary["verified_project"] = verify_project(copy)
        summary["research"] = verify_research(copy, version["id"], research)
        check(summary["research"] == dict(frames=62, labels=4, boxes=52), "연구 자료 수 불일치")
        events = read_events(research / "events.csv")
        check(events == read_events(research / "events.jsonl"), "사건표 불일치")
        check(all(r["data"]["risk"] == r["data"]["outcome"] == "unknown" for r in events), "물리 정답 오류")
        v.select(first, START)
        ready()
        v.change_range(START, STOP)
        modal(w.edit_btn.click, Editor, reuse)
        summary["extraction"] = check_extraction(w, output, capture, ready, book.latest(first)[0])
        exchange(False)
        exchange(True)
        summary["variations"] = check_variations(w, output, capture, ready)
        check(files == {p.name: file_hash(p) for p in (SOURCE, SECOND, THIRD)}, "공개 원본 변경")
        check(not errors, str(errors))
        check(source_snapshot(sources()) == evidence["source_sha256"], "검사 중 소스 변경")
        summary["finished_utc"] = datetime.now(timezone.utc).isoformat()
        report = json.dumps(summary, ensure_ascii=False, indent=2)
        (output / "run.json").write_text(report + "\n", encoding="utf-8")
        print(json.dumps({k: v for k, v in summary.items() if k != "environment"}, ensure_ascii=False, indent=2))
    finally:
        watchdog.stop()
        w.close()
        app.processEvents()
        sys.excepthook = sys.__excepthook__
        if errors:
            print(errors, file=sys.stderr)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="공개 촬영본 로컬 검증")
    parser.add_argument("output", type=Path, nargs="?", default=ROOT / "artifacts/qa" /
                        ("workflow-" + datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")))
    main(parser.parse_args().output)
