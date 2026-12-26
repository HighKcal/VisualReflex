"""Create a local, synthetic training exercise. All verdicts use toy geometry only."""
from __future__ import annotations

from dataclasses import dataclass
from fractions import Fraction
from math import ceil, cos, floor, pi, sin
from pathlib import Path
from zlib import crc32

import av
import cv2
import numpy as np

from .dataset import plan
from .edit import Motion, Recipe
from .effects import Look
from .labels import Label, LabelBook, Observation
from .media import DEMO_TAG, Progress, quiet, scan
from .motion import Box
from .project import Project, new_folder
from .projection import SphereProjection
from .releases import freeze
from .render import render

W, H, FPS = 768, 432, 60
F, CX, CY, CAMERA_Y = 675, W / 2, 78, 1.9
R = .15


@dataclass(frozen=True)
class _Scene:
    number: int
    title: str
    frames: int
    gate: float
    start: tuple[float, float, float]
    velocity: tuple[float, float, float]
    ball: tuple[int, int, int]
    light: tuple[int, int, int]

    def centre(self, t):
        x, y, z = self.start
        vx, vy, vz = self.velocity
        x += vx * t
        if self.number == 1 and t > .5:
            x = self.gate - R - .75 * vx * (t - .5)
        return x, y + vy * t - 4.905 * t * t, z + vz * t

    def conditions(self):
        x, y, z = self.start
        vx, vy, vz = self.velocity
        return (
            "자체 생성한 모의 연습 자료 · 거리 단위 m, 시각 단위 s. "
            f"첫 장부터 t=n/{FPS} (n은 0 시작), 0≤t<{self.frames}/{FPS}. "
            f"반지름 {R}인 공의 중심 X={x:g}{vx:+g}t, Y={y:g}{vy:+g}t−4.905t², Z={z:g}{vz:+g}t. "
            + ("t>0.5에서는 X=1.2−4.275(t−0.5). " if self.number == 1 else "")
            + f"보호면 v1은 X={self.gate:g}, 0.30≤Y≤1.67, 3.3≤Z≤5.6인 직사각형. "
            "화면 오른쪽이 +X, 위가 +Y, 카메라에서 멀어지는 쪽이 +Z. "
            "그림자와 지지대는 판정에서 제외."
        )


_SCENES = (
    _Scene(1, "접촉과 반사", 48, 1.35, (-1.65, 1.22, 5.1), (5.7, 2.64, -1.6),
           (255, 137, 35), (71, 224, 242)),
    _Scene(2, "상단 통과", 36, -1.35, (1.125, 1.47, 4.6), (-5.5, 3.4, .6),
           (190, 255, 51), (162, 150, 255)),
    _Scene(3, "중도 종료", 27, 1.35, (-1.8, 1.02, 4.4), (4.9, 3.25, .4),
           (253, 85, 98), (109, 234, 166)),
    _Scene(4, "직접 주석 달기", 42, -1.35, (1.5, .85, 6.5), (-3.8, 2.9, -3.6),
           (67, 217, 255), (255, 179, 102)),
)


def _project(x, y, z):
    return CX + F * x / z, CY + F * (CAMERA_Y - y) / z


def _room(scene):
    """Static RGB stage, supersampled once per flight."""
    scale = 2
    u = np.arange(W * scale, dtype=np.float32)[None, :] / scale
    v = np.arange(H * scale, dtype=np.float32)[:, None] / scale
    wall = 8 + scene.number * .7
    horizon = _project(0, 0, wall)[1]
    accent = np.array(scene.light, dtype=np.float32)
    light = np.exp(-((u - CX) / 320) ** 2)
    surface = np.where(v > horizon, 24 + 36 * (v - horizon) / (H - horizon),
                       30 + 35 * np.exp(-((v - 52) / 110) ** 2))
    colour = surface[..., None] * (.46 + .54 * light[..., None])
    rgb = (colour * np.array([.72, .91, 1.12]) + light[..., None] * accent * .045).astype("uint8")

    def pts(points):
        return np.rint(np.array([_project(*p) for p in points]) * scale).astype("int32")

    def fill(points, colour):
        cv2.fillConvexPoly(rgb, pts(points), colour)

    def line(points, colour, width=1, closed=False):
        cv2.polylines(rgb, [pts(points)], closed, colour, max(1, round(scale * width)))

    # Recessed wall, LED skirting and a perspective floor grid.
    for z in np.arange(3.75, wall, .75):
        line([(-6, 0, z), (6, 0, z)], (61, 76, 91), .5)
    for x in np.arange(-5.25, 5.26, .75):
        line([(x, 0, wall), (x, 0, 3.45)], (61, 76, 91), .5)
    for x in range(-4, 5):
        line([(x, 0, wall), (x, 3.6, wall)], (23, 31, 43), 1.5)
        line([(x + .02, 0, wall), (x + .02, 3.6, wall)], (71, 84, 96), .5)
    for side in (-1, 1):
        x = side * 3.75
        fill([(x, 0, wall), (x, 4, wall), (x, 4, 3), (x, 0, 3)], (20, 30, 43))
        for z in np.arange(4.5, wall, 1.25):
            line([(x, 0, z), (x, 4, z)], (41, 52, 65), 4)
            line([(x, .4, z), (x, 2.4, z)], scene.light, 1.5)
        line([(x, .14, 3), (x, .14, wall), (0, .14, wall)], scene.light, 1)
        line([(x, .05, 3), (x, .05, wall), (0, .05, wall)], (9, 18, 27), 6)
        line([(x, 2.55, 3), (x, 2.55, wall), (0, 2.55, wall)], (24, 34, 48), 14)
        for z in np.arange(4, wall, .5):
            line([(side * 1.24, 0, z), (side * 1.31, 0, z)], scene.light, 1)
    line([(-3.75, 2.5, wall), (3.75, 2.5, wall)], (202, 231, 248), 2)
    # The judging surface is the face at x=gate. Feet and rim are decorative.
    x = scene.gate
    for z in (3.5, 5.4):
        line([(x - .14, 0, z), (x + .14, 0, z)], (11, 23, 31), 8)
        line([(x, 0, z), (x, .36, z)], (20, 32, 45), 7)
        line([(x, 0, z), (x, .36, z)], (105, 127, 143), 2)
    face = [(x, .3, 3.3), (x, 1.67, 3.3), (x, 1.67, 5.6), (x, .3, 5.6)]
    fill(face, tuple((accent * .22 + 14).tolist()))
    fill([(x, 1.67, 5.6), (x, 1.67, 3.3), (x, .97, 3.3), (x, .54, 5.6)],
         tuple((accent * .27 + 17).tolist()))
    line(face, (10, 23, 32), 9, True)
    line(face, scene.light, 3, True)
    line(face, (223, 252, 251), .5, True)
    for radius in (.14, .38, .58):
        ring = [(x, .985 + radius * sin(a), 4.45 + radius * cos(a))
                for a in np.linspace(0, 2 * pi, 72)]
        line(ring, tuple((accent * .68).tolist()), 1, True)
    for z in np.arange(3.5, 5.6, .2):
        line([(x, .37, z), (x, .41, z)], scene.light, 1)
    rgb = cv2.resize(rgb, (W, H), interpolation=cv2.INTER_AREA)
    emitters = cv2.subtract(rgb, (90, 90, 90, 0))
    return cv2.addWeighted(rgb, 1, cv2.GaussianBlur(emitters, (31, 31), 6), 1.2, 0)


def _frame(scene, room, n):
    """Ray-sphere intersections give subpixel coverage, shading and moving seams."""
    t = n / FPS
    x, y, z = scene.centre(t)
    centre = x, CAMERA_Y - y, z
    box = SphereProjection(F, F, CX, CY, R, *centre, *centre, 1).box(0)
    u, v = _project(x, y, z)
    obs = Observation(point=(u - .5, v - .5), box=(box.x, box.y, box.w, box.h), method="imported")
    rgb = room.copy()
    sx, sy = _project(x, 0, z)
    shadow = round(24 + 12 * y)
    left, top = max(0, round(sx) - 2 * shadow), max(0, round(sy) - shadow)
    patch = rgb[top:round(sy) + shadow, left:round(sx) + 2 * shadow]
    if patch.size:
        j, i = np.indices(patch.shape[:2], dtype=np.float32)
        d = ((left + i - sx) ** 2 + 6 * (top + j - sy) ** 2) / shadow ** 2
        patch[:] = patch * (1 - .60 * np.exp(-d[..., None]) / (1 + y))

    s = 3
    a, b = floor(box.x), floor(box.y)
    crop = rgb[b:ceil(box.y + box.h), a:ceil(box.x + box.w)]
    h, w = crop.shape[:2]
    j, i = np.indices((h * s, w * s), dtype=np.float32)
    rx, ry = (a + (i + .5) / s - CX) / F, (b + (j + .5) / s - CY) / F
    length = 1 + rx * rx + ry * ry
    dot = rx * x + ry * centre[1] + z
    disc = dot * dot - length * (x * x + centre[1] ** 2 + z * z - R * R)
    depth = (dot - np.sqrt(np.maximum(0, disc))) / length
    nx, ny, nz = (depth * rx - x) / R, (depth * ry - centre[1]) / R, (depth - z) / R
    stripe = np.abs(.94 * (nx * cos(9 * t) + nz * sin(9 * t)) + .34 * ny)
    dye = np.where((stripe < .17)[..., None], [251, 246, 223], scene.ball)
    dye[stripe < .10] = (29, 34, 54)
    diffuse = np.clip(-.52 * nx - .66 * ny - .55 * nz, 0, 1)
    specular = np.clip(-.32 * nx - .39 * ny - .863 * nz, 0, 1) ** 48
    rim = np.clip(1 + nz, 0, 1) ** 2
    intensity = .32 + .83 * diffuse + .16 * rim
    colour = dye * intensity[..., None] + (146 * specular + 42 * rim)[..., None]
    background = cv2.resize(crop, (w * s, h * s), interpolation=cv2.INTER_NEAREST)
    samples = np.where((disc >= 0)[..., None], colour, background)
    crop[:] = cv2.resize(np.clip(samples, 0, 255).astype("uint8"), (w, h), interpolation=cv2.INTER_AREA)
    return rgb, obs


def _original(project, scene, room, progress, *, plate=False, visible=None):
    """Keep the full timeline, rendering an empty room outside the optional visible range."""
    tag = f"모의 {scene.number:02}"
    name = tag + (" · 빈 배경" if plate else " · " + scene.title)
    length = 1 if plate else scene.frames
    track, checks = {}, []
    base = Fraction(1, FPS)
    with project.temporary() as temp:
        with av.open(str(temp), "w", format="mov", options={
                "movie_timescale": str(FPS), "video_track_timescale": str(FPS)}) as out:
            out.metadata["comment"] = DEMO_TAG
            stream = out.add_stream("png", rate=FPS)
            ctx = stream.cctx
            ctx.width, ctx.height, ctx.pix_fmt = W, H, "rgb24"
            ctx.time_base = stream.time_base = base
            ctx.thread_count = 1
            ctx.options = {"compression_level": "3"}
            for n in range(length):
                progress(name, n + 1, length)
                if plate or (visible is not None and n not in visible):
                    rgb = room
                else:
                    rgb, track[n] = _frame(scene, room, n)
                checks.append(crc32(rgb))
                frame = av.VideoFrame.from_ndarray(rgb, format="rgb24")
                frame.time_base, frame.pts, frame.duration = base, n, 1
                for packet in stream.encode(frame):
                    packet.duration = 1
                    out.mux(packet)
            for packet in stream.encode():
                packet.duration = 1
                out.mux(packet)
        index = scan(temp, progress)
        timeline = index.timeline
        if (index.meta.get("studio_tag") != DEMO_TAG or checks != index.signatures or timeline.issues or len(timeline) != length
                or any(s.pts is None or s.pts * timeline.base != n * base or not s.duration
                       or s.duration * timeline.base != base for n, s in enumerate(timeline.stamps))):
            raise ValueError(f"{name}의 저장 후 픽셀이나 표시 시각이 모의 조건과 다릅니다.")
        asset = project.publish(temp, name, index, progress=progress)
    project.update(asset, origin="simulation", rights="allowed", tags="모의, 연습, 자체 생성",
                   role="reference" if plate else "input", session=tag,
                   notes="모의 01과 같은 공간에서 공을 뺀 자체 생성 합성용 배경." if plate else scene.conditions())
    return asset, track


def _example(scene, track):
    label = dict(event=f"DEMO-{scene.number:02}", subject="모의 공 01",
                 target=f"모의 {scene.number:02} · 고정 보호면 v1", start=0, stop=scene.frames,
                 first_seen=0, track=track, evidence="simulation", intervention="none",
                 direction="left" if scene.gate > 0 else "right",
                 movement="right" if scene.gate > 0 else "left", approach="crossing",
                 notes="진입 당시의 화면 방향. 관측은 모의 중심과 구의 접선 박스를 투영해 자동 입력. "
                       + scene.conditions(),
                 criterion="연습 전용 가정. 접촉하면 위험, 개입 없이 전 구간 공과 면의 간격이 "
                           "0.10 m를 넘으면 비위험, 나머지는 판단 불가.")
    if scene.number == 1:
        return Label(**label, outcome="hit", risk="danger", contact=(30, 31), coverage="full",
                     contact_region="고정 보호면 내부 (Y=1.31375 m, Z=4.30 m)",
                     basis="31번째 장 t=0.50 s에서 X+0.15=1.35 m로 처음 닿고 반사된다. "
                           "시각 구간은 이 순간을 포함하는 한 장이다.")
    if scene.number == 2:
        return Label(**label, outcome="clear", risk="safe", coverage="full",
                     basis="0.40~0.50 s에는 아래로 굽은 포물선에서 Y≥1.94375 m이므로 "
                           "공의 하단이 보호면 위로 0.12375 m 이상 떨어진다. "
                           "그 외 시각은 |X+1.35|≥0.275 m라 좌우 간격이 0.125 m 이상이다.")
    return Label(**label, coverage="partial",
                 basis="t=0.45 s에서 기록이 끝나고 후속 조건이 없다. "
                       "공이 계속 접근 중이므로 전체 사건의 결과는 판단할 수 없다.")


def _approve(book, revision):
    submitted = book.transition(revision.id, revision.rev, "submitted", "모의 예제 자동 생성기",
                                "연습용으로 자동 제출한 가상 사건")
    book.transition(submitted.id, submitted.rev, "approved", "모의 예제 자동 검수기",
                    "연습용 자동 검수 · 모의 예제의 라벨 형식과 대응을 확인함. 사람의 검수 이력 없음.")


def _edits(project, book, asset, plate, track, progress):
    mirror = render(project, asset, "모의 01 · 좌우 반전", Recipe(0, len(track), Look(mirror=True)), progress)
    project.update(mirror, session="모의 01", rights="allowed", tags="모의, 연습, 반전",
                   notes="자체 생성 모의 원본과 같은 사건. 두 영상의 좌우 좌표와 운동 방향을 비교하세요.")
    proposal, = book.latest(mirror)
    _approve(book, proposal)

    start, stop = 16, 40
    observed = {n: Box(*track[n].box) for n in range(start, stop)}
    # Move the texture clear of the face around the old contact. This changes
    # neither the virtual camera nor the original evidence behind the labels.
    target = {n: Box(b.x, b.y - 102 * sin(pi * (n - start) / (stop - start - 1)) ** 2, b.w, b.h)
              for n, b in observed.items()}
    motion = Motion("move", observed, target, plate=(plate, 0), feather=.7, padding=2)
    child = render(project, asset, "모의 01 · 경로 합성", Recipe(start, stop, motion=motion), progress)
    project.update(child, session="모의 01", rights="allowed", tags="모의, 연습, 합성",
                   notes="빈 배경을 이용해 공만 옮긴 편집 예제. 그림자와 물리 운동은 다시 계산하지 않았다. "
                         "기존 접촉 판정과 좌표를 쓰지 않고 파생 제안으로 남겼다.")
    mark = project.save_mark(asset, "보호면 앞에서 반사", start, stop,
                             "31번째 장 전후를 한 장씩 살펴본 뒤 구간 편집이나 좌우 반전을 시도하세요.")
    project.save_work(asset, "view", [26, start, stop, mark])


def create_demo(target: Path, progress: Progress = quiet) -> Project:
    """Publish a self-contained practice project to a new path only on success."""
    with new_folder(target) as root:
        progress("모의 연습 프로젝트 준비", 0, 1)
        project = Project.create(root, "모의 연습 · 공과 보호면")
        book = LabelBook(project)
        first_room = _room(_SCENES[0])
        for scene in _SCENES:
            room = first_room if scene.number == 1 else _room(scene)
            asset, track = _original(project, scene, room, progress)
            if scene.number == 1:
                source, primary_track = asset, track
            if scene.number != 4:
                revision = book.save(asset, _example(scene, track), "모의 예제 자동 생성기",
                                     reason="가상 조건과 공의 투영으로 연습용 기록 자동 생성")
                _approve(book, revision)
        plate, _ = _original(project, _SCENES[0], first_room, progress, plate=True)
        _edits(project, book, source, plate, primary_track, progress)
        preview = plan(project)
        if not all(row["groups"] for row in preview.counts().values()):
            raise ValueError("모의 독립 사건을 세 분할에 배정하지 못했습니다.")
        freeze(project, "모의 연습 01 · 자동 검수", preview, progress)
    return Project(target)
