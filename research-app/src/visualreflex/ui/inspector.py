"""Inspect indexed presentation time and lineage without fetching or decoding video."""
from __future__ import annotations

from collections import Counter
import csv
from fractions import Fraction
import json
from pathlib import Path
from zlib import crc32

import numpy as np
from PySide6.QtCore import QAbstractTableModel, QModelIndex, QRectF, QSignalBlocker, Qt
from PySide6.QtGui import QColor, QFont, QPainter
from PySide6.QtWidgets import (
    QAbstractItemView, QCheckBox, QComboBox, QDialog, QFileDialog, QFormLayout,
    QHeaderView, QLineEdit, QPlainTextEdit, QScrollArea, QSizePolicy, QSpinBox,
    QTableView, QTabWidget, QVBoxLayout, QWidget,
)

from ..effects import Look, measurements
from ..media import DEMO_TAG, EDIT_TAG, quiet
from ..registration import PlateFit, REASONS
from ..project import Project, new_output
from ..timing import clock
from .jobs import run_job
from .guide import context_help
from .theme import ACCENT, DIM, button, label, pad, row, fit_window


_KIND = {"original": "가져온 원본", "view": "화면 편집본", "retimed": "시간 편집본",
         "composite": "물체 합성본"}
_ORIGIN = {"unspecified": "출처 미지정", "recording": "실사 촬영", "simulation": "모의 자료"}
_ROLE = {"input": "입력용", "reference": "참조용"}
_RIGHTS = {"pending": "검토 대기 · 배포 보류", "local": "로컬 사용만", "allowed": "배포 허용"}
_CLOCK_NOTE = "표시 시각과 간격은 재생 기준입니다. 촬영 시각이나 센서의 측정 시각을 나타내지 않습니다."


def _ms(value):
    return f"{float(value * 1000):,.3f} ms"


def _origin(info):
    if info["kind"] == "original":
        return _ORIGIN[info["origin"]]
    return _KIND.get(info["kind"], "파생본")


class _Record:
    """One immutable snapshot for the table and the two export formats."""

    def __init__(self, project, asset, index, rgb):
        info = project.asset(asset)
        info.pop("meta")
        self.recipe = json.loads(info.pop("recipe") or "null")
        self.info = info
        media = project.index(asset)
        self.meta, self.t = media.meta, media.timeline
        self.t.check(index, index + 1)
        self.index = index
        self.colors = None
        self.verified_rgb = False
        if rgb is not None:
            if rgb.ndim != 3 or rgb.shape[2] != 3 or rgb.dtype != np.uint8 or not rgb.size:
                raise ValueError("색상 통계에 비어 있지 않은 RGB8 프레임이 필요합니다.")
            self.colors = measurements(rgb)
            for channel, name in enumerate(("red", "green", "blue")):
                self.colors[name] = np.bincount(rgb[:, :, channel].ravel(), minlength=256).tolist()
            self.verified_rgb = (rgb.shape == (self.meta["height"], self.meta["width"], 3)
                                 and crc32(np.ascontiguousarray(rgb)) == media.signatures[index])

        self.parents = []
        self.chain = []
        self.plate = None
        motion = (self.recipe or {}).get("edit", {}).get("motion")
        self.fit = PlateFit.from_dict(motion["alignment"]) if motion and motion.get("alignment") else None
        self.counts = None
        # A clip of a derivative has both an immediate parent and an imported
        # ancestor. Follow the base-image branch only, preserving other roles.
        seen = set()
        child, size = asset, len(self.t)
        while info["kind"] != "original":
            if child in seen:
                raise ValueError("영상 부모 관계가 순환합니다.")
            seen.add(child)
            links = {link["role"]: link for link in project.parents(child)}
            mapping = project.mapping(child)
            if "source" not in links or not mapping or len(mapping) != size:
                raise ValueError("부모 영상 또는 프레임 대응 기록이 맞지 않습니다.")
            source = links["source"]
            parent = source["parent"]
            timeline = project.index(parent).timeline
            start, stop = source["start"], source["stop"]
            timeline.check(start, stop)
            used = bytearray(stop - start)
            for n, fg in mapping:
                if (type(n) is not int or not start <= n < stop or
                        fg is not None and (type(fg) is not int or not 0 <= fg < len(timeline))):
                    raise ValueError("편집 기록의 부모 프레임 번호가 범위를 벗어났습니다.")
                used[n - start] = 1
            if child == asset:
                unique = sum(used)
                self.counts = {"unique": unique, "repeated": size - unique,
                               "omitted": stop - start - unique}
            parent_info = project.asset(parent)
            for role, link in links.items():
                p = parent_info if link["parent"] == parent else project.asset(link["parent"])
                pt = timeline if link["parent"] == parent else project.index(p["id"]).timeline
                pt.check(link["start"], link["stop"])
                self.parents.append(dict(link, name=p["name"], kind=p["kind"], origin=p["origin"],
                                         rights=p["rights"], sha256=p["sha256"], base=str(pt.base)))
                if role == "plate" and child == asset:
                    i = link["start"]
                    self.plate = dict(plate_id=p["id"], plate_ordinal=i,
                                      plate_pts=pt.stamps[i].pts, plate_base=str(pt.base))
            self.chain.append((mapping, parent, timeline))
            child, info, size = parent, parent_info, len(timeline)

    def frame(self, i):
        t = self.t
        s = t.stamps[i]
        inherited = bool((self.recipe or {}).get("estimated_time"))
        issue = t.estimate_note(i, inherited=inherited)
        result = dict(asset=self.info["id"], ordinal=i, number=i + 1,
                      pts=s.pts, time_base=str(t.base), duration_ticks=s.duration,
                      elapsed_seconds=str(t.times[i]), display_clock=clock(t.times[i]),
                      hold_seconds=str(t.boundary(i + 1) - t.times[i]), key=s.key, issue=issue)
        if self.chain:
            mapping, parent, pt = self.chain[0]
            n, fg = mapping[i]
            result.update(source_id=parent, source_ordinal=n, source_pts=pt.stamps[n].pts,
                          source_base=str(pt.base), foreground_ordinal=fg,
                          foreground_pts=pt.stamps[fg].pts if fg is not None else None)
            if self.plate:
                result.update(self.plate)
                if self.fit:
                    for name, frame in (("plate_shift", n), ("foreground_plate_shift", fg)):
                        result[name] = None
                        if frame is not None:
                            step = self.fit.step(frame)
                            if isinstance(step, str):
                                action = "주변 보간" if name == "plate_shift" else "분리용 정렬 보류"
                                result[name] = f"{action} · {REASONS[step]}"
                            else:
                                result[name] = f"X {step[0]:+d}  Y {step[1]:+d}"
            if len(self.chain) > 1:
                for rows, parent, pt in self.chain[1:]:
                    n = rows[n][0]
                result.update(root_id=parent, root_ordinal=n, root_pts=pt.stamps[n].pts,
                              root_base=str(pt.base))
        result["estimated_time"] = inherited or t.estimated(i)
        return result

    def details(self):
        t = self.t
        return dict(catalog=self.info, media=self.meta, recipe=self.recipe, parents=self.parents,
                    source_counts=self.counts, duration_seconds=str(t.end), variable=t.variable,
                    origin_seconds=str(t.origin), estimated_tail=t.estimated_tail,
                    timestamp_issues=dict(Counter(t.issues.values())),
                    clock_note=_CLOCK_NOTE, frame=self.frame(self.index),
                    rgb_matches_index=self.verified_rgb if self.colors else None, colors=self.colors)

    def save(self, path: Path, progress=quiet):
        """Write exclusively and remove only our incomplete file on cancellation."""
        as_csv = path.suffix.lower() == ".csv"
        with new_output(path, encoding="utf-8-sig" if as_csv else "utf-8") as out:
            if as_csv:
                writer = csv.DictWriter(out, fieldnames=list(self.frame(0)))
                writer.writeheader()
                for i in range(len(self.t)):
                    if i % 256 == 0:
                        progress("표시 시각 기록 저장", i, len(self.t))
                    writer.writerow(self.frame(i))
            else:
                json.dump(self.details(), out, ensure_ascii=False, indent=2, allow_nan=False)
                out.write("\n")
            out.flush()
            progress("저장 확인", len(self.t), len(self.t))
        return path


class _Ledger(QAbstractTableModel):
    """Only visible rows are formatted. The index remains the source of truth."""

    def __init__(self, record, parent):
        super().__init__(parent)
        self.record = record
        self.columns = [("number", "번호", 58), ("elapsed_seconds", "표시 시각", 120),
                        ("pts", "PTS", 88)]
        if record.chain:
            self.columns += [("source_ordinal", "부모 번호", 90), ("source_pts", "부모 PTS", 94)]
            if record.info["kind"] == "composite":
                self.columns += [("foreground_ordinal", "물체 번호", 90),
                                 ("foreground_pts", "물체 PTS", 94)]
            if record.plate:
                self.columns += [("plate_ordinal", "배경 번호", 90), ("plate_pts", "배경 PTS", 94)]
                if record.fit:
                    self.columns += [("plate_shift", "제거 장의 배경 표본", 175),
                                     ("foreground_plate_shift", "물체 장의 배경 표본", 175)]
            if len(record.chain) > 1:
                self.columns += [("root_ordinal", "최초 원본", 95), ("root_pts", "원본 PTS", 95)]
        self.columns += [("duration_ticks", "길이 (틱)", 78), ("hold_seconds", "표시 유지 (ms)", 114),
                         ("key", "키", 44), ("issue", "시각 상태", 90)]
        self._last = {}

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.record.t)

    def columnCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.columns)

    def headerData(self, section, orientation, role=Qt.DisplayRole):
        if orientation == Qt.Horizontal and role == Qt.DisplayRole:
            return self.columns[section][1]

    def data(self, index, role=Qt.DisplayRole):
        if not index.isValid():
            return None
        if role == Qt.TextAlignmentRole:
            return Qt.AlignCenter
        if role not in (Qt.DisplayRole, Qt.ToolTipRole):
            return None
        i = index.row()
        if self._last.get("ordinal") != i:
            self._last = self.record.frame(i)
        key = self.columns[index.column()][0]
        value = self._last[key]
        if value is None:
            return "—"
        if key.endswith("_ordinal"):
            return str(value + 1)
        if key == "key":
            return "K" if value else ""
        if key == "elapsed_seconds":
            return f"{value}초" if role == Qt.ToolTipRole else self._last["display_clock"]
        if key == "hold_seconds":
            return f"{value}초" if role == Qt.ToolTipRole else f"{float(Fraction(value)) * 1000:.3f}"
        return str(value)


class _Histogram(QWidget):
    def __init__(self, colors):
        super().__init__()
        self.colors = colors
        self.channel = "histogram"
        self.setAccessibleName("현재 프레임의 RGB8 히스토그램")
        self.setFixedHeight(105)
        self.setMouseTracking(True)

    def mouseMoveEvent(self, event):
        n = max(0, min(255, int((event.position().x() - 10) * 256 / max(1, self.width() - 20))))
        count = self.colors[self.channel][n]
        self.setToolTip(f"값 {n}  ·  {count:,}픽셀  ·  {count / sum(self.colors[self.channel]):.2%}")

    def paintEvent(self, event):
        colors = {"histogram": ACCENT, "red": "#fa8279", "green": "#80db99", "blue": "#86b9ff"}
        counts = self.colors[self.channel]
        scale = 72 / max(counts)
        dx = (self.width() - 20) / 256
        with QPainter(self) as p:
            p.fillRect(self.rect(), QColor("#141518"))
            p.setPen(QColor("#34373d"))
            for y in (8, 44, 80):
                p.drawLine(10, y, self.width() - 10, y)
            color = QColor(colors[self.channel])
            for i, count in enumerate(counts):
                if count:
                    h = max(1., scale * count)
                    p.fillRect(QRectF(10 + dx * i, 80 - h, dx + .1, h), color)
            p.setFont(QFont("JetBrains Mono", 8))
            p.setPen(QColor(DIM))
            for i in (0, 64, 128, 192, 255):
                x = max(0., min(10 + dx * i - 14, self.width() - 28))
                p.drawText(QRectF(x, 82, 28, 20), Qt.AlignCenter, str(i))


def _text(text, role=""):
    w = label(text, role)
    w.setWordWrap(True)
    w.setTextInteractionFlags(Qt.TextSelectableByMouse)
    return w


def _fields(*values):
    w = QWidget()
    form = pad(QFormLayout(w), spacing=7)
    form.setFieldGrowthPolicy(QFormLayout.AllNonFixedFieldsGrow)
    form.setHorizontalSpacing(22)
    for key, value in values:
        title = label(key, "muted")
        title.setMinimumWidth(108)
        field = value if isinstance(value, QWidget) else _text(str(value))
        title.setBuddy(field)
        field.setAccessibleName(key)
        form.addRow(title, field)
    return w


def _choices(options, selected):
    box = QComboBox()
    for key, name in options.items():
        box.addItem(name, key)
    box.setCurrentIndex(box.findData(selected))
    return box


class Inspector(QDialog):
    """Edit catalog fields on acceptance, optionally jumping to a ledger row."""

    def __init__(self, project: Project, asset: str, index: int,
                 rgb: np.ndarray | None, parent=None):
        super().__init__(parent)
        self.setWindowTitle("영상 정보 · VisualReflex Studio")
        self.setModal(True)
        fit_window(self, 880, 650)
        context_help(self, "VIDEO.md#시간과-좌표")
        self.project, self.asset = project, asset
        self.record = _Record(project, asset, index, rgb)
        self.jump_to: int | None = None
        info = self.record.info
        self.tabs = QTabWidget()
        self._summary()
        self._timing()
        self._ledger()
        self._lineage()
        self._organize()
        title = label(info["name"], "title")
        title.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.status = _text("", "warning")
        self.status.hide()
        layout = pad(QVBoxLayout(self), 18, 12)
        kind = _origin(info)
        if info["kind"] == "original":
            kind = "편집본 · 계보 없음" if self.record.meta.get("studio_tag") == EDIT_TAG else "원본 · " + kind
        header = row(label(kind, "accent"), title,
                     label(f"#{index + 1:,}    {clock(self.record.t.times[index])}", "number"),
                     spacing=14)
        header.layout().setStretch(1, 1)
        layout.addWidget(header)
        layout.addWidget(self.tabs, 1)
        layout.addWidget(self.status)
        layout.addWidget(row(
            button("정보 JSON", lambda: self._export("json"), graphic="export",
                   tip="저장된 영상 정보와 현재 프레임 통계를 JSON으로 저장"),
            button("시각 기록 CSV", lambda: self._export("csv"),
                   tip="전체 표시 순번과 PTS, 부모 관계를 CSV로 저장"),
            button("촬영 시계", self._capture, tip="외부 촬영 시각과 측정 범위 관리  Shift+D"),
            None, button("취소", self.reject, flat=True),
            button("적용", self.accept, primary=True, name="applyInspector")))

    def _capture(self):
        from .capture import CaptureDialog
        try:
            dialog = CaptureDialog(self.project, self.asset, self.record.index, self)
            dialog.exec()
            dialog.deleteLater()
        except Exception as exc:
            self._message(str(exc))

    def _tab(self, name, scroll=True):
        body = QWidget()
        if scroll:
            wrapper = QScrollArea()
            wrapper.setWidgetResizable(True)
            wrapper.setWidget(body)
            self.tabs.addTab(wrapper, name)
        else:
            self.tabs.addTab(body, name)
        return pad(QVBoxLayout(body), 16, 10)

    def _summary(self):
        layout = self._tab("기본 정보")
        r = self.record
        info, m, t = r.info, r.meta, r.t
        cards = []
        for k, v in (("표시 크기", f"{m['width']} × {m['height']}"),
                     ("디코드한 프레임", f"{len(t):,}장"), ("표시 길이", clock(t.end))):
            cards.append(row(label(k, "muted"), label(v, "title"), margin=12, spacing=2,
                             vertical=True, name="sheet"))
        layout.addWidget(row(*cards, spacing=10))
        streams = ", ".join(f"#{v}" for v in m["video_streams"])
        rotation = f"반시계 {m['turns'] * 90}° 회전" if m["turns"] else "회전 없음"
        if m["mirror"]:
            rotation += " · 좌우 반전"
        size = f"{info['size']:,} 바이트"
        if m["bitrate"]:
            size += f"  ·  {m['bitrate'] / 1000:,.1f} kbit/s"
        layout.addWidget(_fields(
            ("형식", f"{m['container']}  ·  {m['codec']}  ·  {m['pixel_format']}"),
            ("영상 스트림", f"{streams} 중 #{m['stream']} 사용  ·  오디오 {m['audio_streams']}개"),
            ("저장 크기와 방향", f"{m['coded_width']} × {m['coded_height']} px  ·  {rotation}"),
            ("픽셀 종횡비 (SAR)", f"저장 {m['source_sar']}  →  표시 {m['sar']}"),
            ("색상 코드", f"범위 {m['color_range']}  ·  공간 {m['colorspace']}  ·  "
                        f"전달 {m['transfer']}  ·  원색 {m['color_primaries']}"),
            ("디코더", f"{m['decoder']}  ·  libavcodec {m['avcodec']}  ·  "
                    f"B 프레임 {'있음' if m['b_frames'] else '없음'}"),
            ("파일 크기", size), ("용도와 사용권", f"{_ROLE[info['role']]}  ·  {_RIGHTS[info['rights']]}"),
            ("프로젝트 등록", info["created"]), ("영상 ID", info["id"]),
            ("SHA-256", _text(info["sha256"], "number"))))
        if m["warnings"]:
            layout.addWidget(_text("\n".join(m["warnings"]), "warning"))
        else:
            layout.addWidget(label("색인 중 보고된 경고 없음", "muted"))
        layout.addStretch()

    def _timing(self):
        layout = self._tab("시각과 색상")
        r = self.record
        t, i, m = r.t, r.index, r.meta
        s = t.stamps[i]
        raw = f"{s.pts} × {t.base}초 = {s.pts * t.base}초" if s.pts is not None else "누락"
        duration = "기록 없음" if s.duration is None else f"{s.duration}틱 ({_ms(s.duration * t.base)})"
        before = _ms(t.times[i] - t.times[i - 1]) if i else "이전 장 없음"
        after = _ms(t.times[i + 1] - t.times[i]) if i + 1 < len(t) else "다음 장 없음"
        rate = f"{float(t.nominal):.4g} FPS ({t.nominal})" if t.nominal else "미상"
        cadence = "가변 간격 관측" if t.variable else "일정한 간격 관측"
        if not t.variable and (len(t) < 3 or t.issues):
            cadence = "가변 여부 판정 보류"
        counts = Counter(t.issues.values())
        issues = "  ·  ".join(f"{k} {v:,}장" for k, v in counts.items()) or "PTS 이상 없음"
        layout.addWidget(_fields(
            ("파생본 PTS" if r.chain else "원본 PTS", raw), ("시간 단위", f"1틱 = {t.base}초  ·  표시 기준점 {t.origin}초"),
            ("표시 시각", f"{clock(t.times[i])} ({t.times[i]}초)  ·  "
                      f"{r.frame(i)['issue'] or '기록된 시각'}"),
            ("인접 표시 간격", f"이전 → 현재  {before}    /    현재 → 다음  {after}"),
            ("프레임 길이", f"기록 {duration}  ·  표시 유지 {_ms(t.boundary(i + 1) - t.times[i])}"),
            ("전체 표시 간격", f"{cadence}  ·  스트림 참고값 {rate}"),
            ("프레임 점검", f"컨테이너 표기 {m['reported_frames'] or '미상'}  ·  디코드 {len(t):,}장  ·  "
                        f"빈 패킷 {len(m['empty_packets']):,}개  ·  {issues}")))
        layout.addWidget(_text(_CLOCK_NOTE + " 표시 간격만으로 프레임 유실을 단정할 수 없습니다.", "muted"))
        if r.colors:
            c = r.colors
            chart = _Histogram(c)
            channels = _choices({"histogram": "밝기", "red": "빨강", "green": "초록", "blue": "파랑"},
                                "histogram")
            channels.setAccessibleName("히스토그램 채널")

            def change_channel():
                chart.channel = channels.currentData()
                chart.update()

            channels.currentIndexChanged.connect(change_channel)
            stats = _text(f"밝기 평균 {c['luma_mean']:.2f}  ·  표준편차 {c['luma_std']:.2f}  ·  "
                          f"검정 {c['black']:.2%}  ·  흰색 {c['white']:.2%}", "muted")
            stats.setAlignment(Qt.AlignVCenter | Qt.AlignRight)
            head = row(label("현재 프레임 · RGB8", "section"), channels, stats)
            head.layout().setStretch(2, 1)
            layout.addWidget(head)
            layout.addWidget(chart)
            if not r.verified_rgb:
                layout.addWidget(_text("전달된 화면과 색인 기록이 다릅니다. 통계는 전달된 화면 기준입니다.", "warning"))
        else:
            layout.addWidget(_text("현재 화면이 없어 색상 통계를 계산하지 않았습니다.", "muted"))
        layout.addStretch()

    def _ledger(self):
        layout = self._tab("프레임 원장", scroll=False)
        r = self.record
        self.table = QTableView()
        model = _Ledger(r, self.table)
        self.table.setModel(model)
        self.table.setAccessibleName("표시 순번별 원본 시각과 부모 대응")
        self.table.setAlternatingRowColors(True)
        self.table.setShowGrid(False)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.verticalHeader().setSectionResizeMode(QHeaderView.Fixed)
        self.table.verticalHeader().hide()
        self.table.horizontalHeader().setStretchLastSection(True)
        for j, (_, _, width) in enumerate(model.columns):
            self.table.setColumnWidth(j, width)
        self.number = QSpinBox()
        self.number.setAccessibleName("원장 프레임 번호")
        self.number.setRange(1, len(r.t))
        self.number.setKeyboardTracking(False)
        self.number.setSuffix(f" / {len(r.t):,}")

        def select(number):
            self.table.selectRow(number - 1)
            self.table.scrollTo(model.index(number - 1, 0), QTableView.PositionAtCenter)

        def follow(current):
            with QSignalBlocker(self.number):
                self.number.setValue(current.row() + 1)

        self.number.valueChanged.connect(select)
        self.table.selectionModel().currentRowChanged.connect(follow)
        self.table.activated.connect(lambda cell: self._finish(cell.row()))
        select(r.index + 1)
        action = button("선택한 장으로 이동", lambda: self._finish(self.number.value() - 1),
                        name="jumpToFrame", tip="변경 사항을 적용하고 선택한 프레임으로 이동")
        layout.addWidget(row(label("번호"), self.number, None, action))
        units = f"현재 영상 1틱 = {r.t.base}초"
        if r.chain:
            units += f"  ·  부모 1틱 = {r.chain[0][2].base}초"
        if r.plate:
            units += f"  ·  배경 1틱 = {r.plate['plate_base']}초"
        if len(r.chain) > 1:
            units += f"  ·  최초 원본 1틱 = {r.chain[-1][2].base}초"
        layout.addWidget(_text(units, "muted"))
        layout.addWidget(self.table, 1)
        layout.addWidget(_text("번호는 1부터 표시합니다. K는 키프레임, —는 기록 또는 대응이 없는 항목입니다. "
                               "표시 시각과 유지 시간 위에 마우스를 두면 반올림 전 값을 볼 수 있습니다.", "muted"))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if self.table.isVisible():
            self.table.scrollTo(self.table.currentIndex(), QTableView.PositionAtCenter)

    def _lineage(self):
        layout = self._tab("출처와 편집")
        r = self.record
        if not r.chain:
            layout.addWidget(label("가져온 원본", "section"))
            layout.addWidget(_text("가져온 파일을 프로젝트에 보관했습니다. 이 프로젝트에서 생성한 편집 기록은 없습니다."))
            layout.addWidget(_text("실사 촬영과 모의 자료는 정리 탭에서 구분하세요. 파일을 가져와도 출처와 사용권은 자동으로 확정되지 않습니다.", "muted"))
            layout.addStretch()
            return
        layout.addWidget(label("부모 영상", "section"))
        for link in r.parents:
            kind = "빈 배경" if link["role"] == "plate" else "기준 영상"
            if link["child"] != self.asset:
                kind = "상위 " + kind
            layout.addWidget(_text(f"{kind}  ·  {link['name']}  ·  {link['start'] + 1:,}–{link['stop']:,}번"
                                   f"  ·  {_origin(link)}  ·  {_RIGHTS[link['rights']]}"))
        c = r.counts
        layout.addWidget(_text(f"기준 영상에서 {c['unique']:,}장 사용  ·  추가 반복 {c['repeated']:,}장"
                               f"  ·  구간 안에서 생략 {c['omitted']:,}장", "accent"))
        recipe = r.recipe or {}
        if (r.info["kind"] == "composite" or recipe.get("physical_truth") == "invalid"
                or any(p["kind"] == "composite" for p in r.parents)):
            layout.addWidget(_text("물체 합성이 포함됩니다. 편집한 경로는 실제 이동이나 충돌 시점의 근거로 사용할 수 없습니다.", "warning"))
        if recipe.get("estimated_time"):
            layout.addWidget(_text("기준 영상의 추정 표시 시각 또는 추정 길이를 사용했습니다.", "warning"))
        if recipe:
            edit, tool = recipe["edit"], recipe["tool"]
            look, defaults = edit["look"], Look().to_dict()
            changes = []
            for key, name in (("crop", "자르기"), ("mirror", "좌우 반전"), ("size", "크기"),
                              ("brightness", "밝기"), ("contrast", "대비"), ("gamma", "감마"),
                              ("saturation", "채도"), ("hue", "색상각"), ("blur", "흐림"), ("cover", "가림")):
                if look[key] != defaults[key]:
                    changes.append(name if key == "mirror" else f"{name} {look[key]}")
            fps = f"{edit['fps']} FPS" if edit["fps"] else "원본 간격에 배속 적용"
            layout.addWidget(_fields(
                ("편집 방식", f"{_origin(r.info)}  ·  배속 {edit['speed']}×  ·  {edit['stride']}장 간격  ·  {fps}"),
                ("화면 변형", "  ·  ".join(changes) or "기본값"),
                ("잡음 설정", f"강도 {look['noise']}  ·  시드 {look['seed']}  ·  "
                         f"{'고정 패턴' if look['fixed_noise'] else '프레임별 패턴'}"),
                ("도구 버전", f"Studio {tool['studio']}  ·  PyAV {tool['av']}  ·  "
                         f"OpenCV {tool['opencv']}  ·  NumPy {tool['numpy']}")))
            if edit["motion"]:
                motion = edit["motion"]
                mode = {"move": "이동", "restore": "원위치 대조", "remove": "제거"}[motion["mode"]]
                layout.addWidget(_text(f"물체 {mode}  ·  {motion['tempo']}×  ·  "
                                       f"마스크 {motion['shape']}  ·  관측 키프레임 {len(motion['observed']):,}개"))
                # Large tracks can contain an entry per frame. The export
                # retains every point even when the text preview is abbreviated.
                preview = dict(motion)
                if r.fit:
                    fit = r.fit
                    layout.addWidget(_text(f"빈 배경 위치 맞춤  ·  탐색 ±{fit.radius}px  ·  "
                                           f"원본 맞춤 {len(fit.steps) - fit.rejected}장  ·  정렬 보류 {fit.rejected}장"))
                    if len(fit.steps) > 100:
                        preview["alignment"] = f"{len(fit.steps):,}장 · 전체 값은 정보 JSON에 저장"
                for key in ("observed", "target", "methods"):
                    if len(motion.get(key, {})) > 100:
                        preview[key] = f"{len(motion[key]):,}개 · 전체 값은 정보 JSON에 저장"
                recipe = dict(recipe, edit=dict(edit, motion=preview))
            details = QPlainTextEdit()
            details.setReadOnly(True)
            details.setAccessibleName("저장된 편집 설정")
            details.setFont(QFont("JetBrains Mono", 9))
            details.setMinimumHeight(138)
            details.setPlainText(json.dumps(recipe, indent=2, ensure_ascii=False))
            layout.addWidget(details, 1)

    def _organize(self):
        layout = self._tab("정리")
        info = self.record.info
        self.name = QLineEdit(info["name"])
        self.name.setMaxLength(300)
        self.session = QLineEdit(info["session"])
        self.tags = QLineEdit(info["tags"])
        self.notes = QPlainTextEdit(info["notes"])
        self.notes.setMinimumHeight(70)
        self.notes.setMaximumHeight(115)
        self.origin = None
        origin_note = "파생본 · 부모 영상의 출처는 출처와 편집 탭에서 확인"
        if info["kind"] == "original":
            tag = self.record.meta.get("studio_tag")
            if tag == EDIT_TAG:
                origin_note = "계보 없는 편집본 · 연구용 출력은 원래 프로젝트에서 진행하세요."
            else:
                choices = {k: v for k, v in _ORIGIN.items() if tag != DEMO_TAG or k != "recording"}
                self.origin = _choices(choices, info["origin"])
        self.role = _choices(_ROLE, info["role"])
        self.rights = _choices(_RIGHTS, info["rights"])
        self.archived = QCheckBox("보관함으로 이동")
        self.archived.setChecked(bool(info["archived"]))
        self.archived.setToolTip("목록에서 숨기고 영상 파일과 연결 정보는 유지합니다.")
        layout.addWidget(_fields(
            ("영상 이름", self.name), ("촬영 세션", self.session), ("태그", self.tags),
            ("원본 출처", self.origin or origin_note),
            ("용도", self.role), ("사용권", self.rights), ("메모", self.notes)))
        layout.addWidget(self.archived)
        layout.addWidget(_text("참조용 자료는 학습 입력과 구분합니다. 사용권이 확인되지 않았거나 로컬 사용만 허용된 자료는 배포를 보류하세요. "
                               "파생본은 부모 영상 각각의 사용권도 확인해야 합니다.", "muted"))
        layout.addStretch()

    def _message(self, text):
        self.status.setText(text)
        self.status.show()

    def _export(self, kind):
        title = "표시 시각 기록 저장" if kind == "csv" else "영상 정보 저장"
        name = f"video-{self.asset[:10]}.{kind}"
        result, _ = QFileDialog.getSaveFileName(
            self, title, name, f"{kind.upper()} (*.{kind})",
            options=QFileDialog.DontConfirmOverwrite)
        if not result:
            return
        path = Path(result)
        if path.suffix.lower() != "." + kind:
            path = Path(str(path) + "." + kind)
        if path.exists():
            self._message("같은 이름의 파일이 있습니다. 다른 이름으로 저장하세요.")
            return
        record = self.record
        if run_job(self, title, lambda progress: record.save(path, progress)):
            self._message(f"저장했습니다  ·  {path.name}")

    def _finish(self, jump_to):
        values = dict(name=self.name.text().strip(), session=self.session.text(),
                      tags=self.tags.text(), notes=self.notes.toPlainText(),
                      role=self.role.currentData(), rights=self.rights.currentData(),
                      archived=int(self.archived.isChecked()))
        if self.origin is not None:
            values["origin"] = self.origin.currentData()
        changes = {k: v for k, v in values.items() if self.record.info[k] != v}
        if changes:
            try:
                self.project.update(self.asset, expected=self.record.info, **changes)
            except Exception as exc:
                self._message(str(exc))
                self.tabs.setCurrentIndex(self.tabs.count() - 1)
                self.name.setFocus()
                return
        self.jump_to = jump_to
        super().accept()

    def accept(self):
        self._finish(None)
