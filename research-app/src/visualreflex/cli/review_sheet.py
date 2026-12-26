"""Paint review-only, SAR-correct PNGs without loading widgets or opening a window."""
from fractions import Fraction
from math import ceil

import cv2
from PySide6.QtCore import QBuffer, QIODevice, QPointF, QRect, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QGuiApplication, QImage, QPainter, QPen

from ..labels import METHODS, OUTCOMES, RISKS, STATES, VISIBILITY
from ..timing import clock

_MODES = {"sheet": "프레임 검토", "queue": "사건 검토", "source": "입력과 파생본  /  직접 대응",
          "sync": "두 시점  /  저장 기준점 정렬", "elapsed": "같은 표시 시각  /  동기화 미적용"}
_MISSING = {"omitted": "편집에서 생략한 장", "outside_edit": "편집 구간 밖",
            "outside_time": "표시 시간 범위 밖", "copy_unavailable": "요청한 복제 순번 없음"}
_TINT = ("#66e1c5", "#ffbc74")
_WHITE, _SOFT, _ALERT = "#f4f7fc", "#b3c2d4", "#ffba8c"
_WIDTH, _GAP = 580, 18


def _text(p, x, y, width, text, size=16, color=_WHITE, *, bold=False, right=False):
    font = QFont("Noto Sans CJK KR")
    font.setPixelSize(size)
    font.setBold(bold)
    p.setFont(font)
    p.setPen(QColor(color))
    line = p.fontMetrics().elidedText(" ".join(text.split()), Qt.ElideRight, width)
    align = Qt.AlignRight if right else Qt.AlignLeft
    p.drawText(QRect(x, y, width, size + 12), Qt.AlignVCenter | align, line)


def _header(p, x, width, group, panel, video, j):
    tint = _TINT[j]
    label = panel["label"]
    kind = {"original": "원본", "view": "편집", "retimed": "시간 편집", "composite": "합성"}[video["edit_kind"]]
    if video["edit_kind"] == "original":
        kind = {"recording": "실사 원본", "simulation": "모의 원본", "unspecified": "출처 미지정"}[video["origin"]]
    if video["physical_truth"] == "invalid":
        kind += " · 물리 판정 불가"
    side = "AB"[j] + "    " if len(group["panels"]) > 1 else ""
    p.fillRect(x, 64, 4, 48, QColor(tint))
    title = f"{side}{video['asset'][:10]}    /    {kind}    ·    {video['name']}"
    _text(p, x + 15, 58, width - 15, title, 19, tint, bold=True)
    u, v, w, h = panel["crop"]
    size = f"{w}×{h} px" if (w, h) == (video["width"], video["height"]) else f"확대 영역 ({u}, {v})  {w}×{h} px"
    _text(p, x + 15, 88, width - 15, f"{size}    ·    SAR {video['sar']}    ·    SHA-256 {video['source_sha256'][:12]}",
          15, _SOFT)
    if not label:
        return
    title = f"{label['event']}    /    {label['subject']}    ·    {label['target']}"
    _text(p, x, 120, width - 190, title, 17, bold=True)
    _text(p, x + width - 190, 120, 190, f"{label['id'][:10]}   rev {label['rev']}", 15, _SOFT, right=True)
    state = "재검수 필요" if label["stale"] else STATES[label["state"]]
    verdict = f"접촉 여부 {OUTCOMES[label['outcome']]}    ·    위험 여부 {RISKS[label['risk']]}"
    _text(p, x, 148, width, f"{state}    /    기록값    ·    {verdict}", 15,
          _SOFT if state == STATES["approved"] else _ALERT)


def _place(p, x, y, height, rgb, tile, crop, sar):
    u, v, cw, ch = crop
    scale = min(_WIDTH / (cw * sar), height / ch)
    w, h = max(1, round(cw * sar * scale)), max(1, round(ch * scale))
    left, top = x + (_WIDTH - w) // 2, y + (height - h) // 2
    tile["image_rect"] = left, top, w, h
    patch = rgb[v:v + ch, u:u + cw]
    method = cv2.INTER_AREA if scale < 1 else (cv2.INTER_NEAREST_EXACT if scale >= 3 else cv2.INTER_LINEAR)
    pixels = cv2.resize(patch, (w, h), interpolation=method)
    p.drawImage(left, top, QImage(pixels.data, w, h, pixels.strides[0], QImage.Format_RGB888))
    obs = tile["observation"]
    if not obs:
        status = {"outside_label": "주석 구간 밖", "unrecorded": "관측 미기록", "unselected": "주석 미선택"}
        return status[tile["observation_status"]]
    text = f"{VISIBILITY[obs['visibility']]}  ·  {METHODS[obs['method']]}"
    sx, sy = w / cw, h / ch
    p.save()
    p.setClipRect(QRect(left, top, w, h))
    p.setRenderHint(QPainter.Antialiasing)
    if obs["box"]:
        a, b, dx, dy = obs["box"]
        rect = QRectF(left + (a - u) * sx, top + (b - v) * sy, dx * sx, dy * sy)
        region = QRectF(u, v, cw, ch)
        if region.intersects(QRectF(a, b, dx, dy)):
            for color, width in (("#151a20", 4), ("#6affdc", 2)):
                p.setPen(QPen(QColor(color), width))
                p.drawRect(rect)
            text += f"    /    박스 {dx:.1f} × {dy:.1f}"
            if not region.contains(QRectF(a, b, dx, dy)):
                text += " (일부 잘림)"
        else:
            text += "    /    박스 영역 밖"
    if obs["point"]:
        a, b = obs["point"]
        centre = QPointF(left + (a + .5 - u) * sx, top + (b + .5 - v) * sy)
        if u <= a + .5 < u + cw and v <= b + .5 < v + ch:
            p.setPen(QPen(QColor("#251600"), 2))
            p.setBrush(QColor("#ffb552"))
            p.drawEllipse(centre, 4, 4)
            text += f"    /    점 ({a:.1f}, {b:.1f})"
        else:
            text += "    /    점 영역 밖"
    p.restore()
    return text


def _match(row):
    if "target_s" in row:
        text = f"목표 {clock(Fraction(row['target_s']))}"
        if "elapsed_in_frame_s" in row:
            text += f"    ·    장 시작 후 {float(Fraction(row['elapsed_in_frame_s'])) * 1000:.3f} ms"
        return text
    text = f"부모 순번 {row['source_ordinal']}"
    if row.get("missing") == "copy_unavailable":
        text += f"    ·    복제 순번 {row['copy_index']} 요청  /  총 {row['copy_count']}장"
    elif row["copy_count"] > 1:
        text += f"    ·    반복 {row['copy_index'] + 1} / {row['copy_count']}"
    if row.get("object_parent_ordinal") is not None:
        text += f"    ·    물체 순번 {row['object_parent_ordinal']}"
    return text


def draw(videos, group, images, count, name):
    app = QGuiApplication.instance() or QGuiApplication(["vr", "-platform", "offscreen"])
    if not isinstance(app, QGuiApplication):
        raise RuntimeError("이미지 글꼴을 사용할 수 없습니다.")
    panels = group["panels"]
    compare = len(panels) == 2
    columns = 2 if compare or count > 1 else 1
    width = _WIDTH * columns + (columns - 1) * _GAP
    sar = [float(Fraction(videos[v["asset"]]["sar"])) for v in panels]
    heights = [round(_WIDTH * v["crop"][3] / (v["crop"][2] * s)) for v, s in zip(panels, sar)]
    height = max(160, min(490, max(heights)))
    header = 188 if any(v["label"] for v in panels) else 130
    extra = compare or "times_s" in group["selection"]
    block = 84 + height + (26 if extra else 0)
    rows = count if compare else ceil(count / columns)
    canvas = QImage(width + 2 * _GAP, header + (block + _GAP) * rows, QImage.Format_RGB32)
    canvas.fill(QColor("#101720"))
    with QPainter(canvas) as p:
        _text(p, _GAP, 12, width - 200, _MODES[group["comparison"]["mode"]], 22, bold=True)
        _text(p, _GAP, 15, width, "로컬 검토 전용    /    " + name, 15, _SOFT, right=True)
        for j, panel in enumerate(panels):
            _header(p, _GAP + j * (_WIDTH + _GAP), _WIDTH if compare else width, group, panel,
                    videos[panel["asset"]], j)
        for index, (tile, rgb) in enumerate(images):
            j = tile["panel"]
            x = _GAP + index % columns * (_WIDTH + _GAP)
            y = header + index // columns * (block + _GAP)
            p.fillRect(x, y, _WIDTH, block, QColor("#1c2836"))
            p.fillRect(x, y + 44, _WIDTH, height, QColor("#080d12"))
            if rgb is None:
                _text(p, x + 14, y + 6, _WIDTH - 28, "대응 장 없음", 18, _ALERT, bold=True)
                _text(p, x + 24, y + 28 + height // 2, _WIDTH - 48, _MISSING[tile["match"]["missing"]], 22, _ALERT)
            else:
                title = f"순번 {tile['ordinal']}    /    화면 {tile['frame_number']}번"
                _text(p, x + 14, y + 6, 255, title, 18, _TINT[j], bold=True)
                pts = "—" if tile["pts"] is None else tile["pts"]
                time = clock(Fraction(tile["elapsed"])) + (" 추정" if tile["estimated_time"] else "")
                _text(p, x + 267, y + 7, _WIDTH - 281, f"{time}    ·    PTS {pts}", 16, right=True)
                text = _place(p, x, y + 44, height, rgb, tile, panels[j]["crop"], sar[j])
                label = panels[j]["label"]
                if label and label["contact"] and label["contact"][0] <= tile["ordinal"] < label["contact"][1]:
                    text = "주석상 첫 접촉 후보    /    " + text
                if label and tile["ordinal"] == label["first_seen"]:
                    text = "주석상 첫 가시    /    " + text
                _text(p, x + 14, y + 50 + height, _WIDTH - 28, text, 15, _SOFT)
            if extra:
                note = ""
                if j:
                    note = _match(tile["match"])
                elif "requested_time_s" in tile:
                    note = "요청 " + clock(Fraction(tile["requested_time_s"]))
                elif compare:
                    note = "기준 장"
                _text(p, x + 14, y + 76 + height, _WIDTH - 28, note, 15, _TINT[j])
    buffer = QBuffer()
    if not buffer.open(QIODevice.WriteOnly) or not canvas.save(buffer, "PNG"):
        raise OSError("검토 PNG를 만들 수 없습니다.")
    return bytes(buffer.data())
