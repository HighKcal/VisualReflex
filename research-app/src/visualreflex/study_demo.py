"""Independent toy flights for practicing whole-source export and blind reading."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from . import demo, study
from .dataset import Policy, plan
from .demo import FPS, R
from .labels import Label, LabelBook
from .media import Progress, quiet
from .project import Project, new_folder
from .releases import freeze
from .study_log import ANSWER, EVIDENCE


_PROTOCOL = dict(
    name="모의 연속 실습 전용", version="2", target="가상 직사각 보호면 v1",
    scope="반지름 0.15 m인 공과 X=G, 0.30≤Y≤1.67, 3.3≤Z≤5.6인 면. 테두리·지지대·그림자는 제외.",
    risk_rule="모의 연습에 한해 접촉 또는 근접 통과는 위험. 전 구간을 확인하고 무개입·간격 0.10 m 초과면 비위험. "
              "접근 중 기록이 끝나면 사건의 접촉·위험 모두 판단 불가.",
    near_rule="비접촉 통과 시 구 표면과 면 사이 최소 간격이 0.10 m 이하면 근접, 초과면 원거리. 통과가 없으면 미상.",
    anchor_rule="접촉은 첫 접촉, 근접 통과는 최접근 순간이 든 한 장. 나머지는 비워 둔다.",
    axes="가상 좌표 m, 오른쪽 +X, 위 +Y, 카메라에서 멀어지는 쪽 +Z. 진입 운동은 +X 또는 -X.",
    direction_codes=["+X", "-X"],
)
_AUTHOR = "모의 예제 자동 생성기"


@dataclass(frozen=True)
class _Flight:
    number: int
    frames: int
    first: int
    stop: int
    apex: int
    gate: float
    vx: float
    height: float
    depth: float
    vz: float

    title = "연속 관측"

    @property
    def ball(self):
        return demo._SCENES[self.number % len(demo._SCENES)].ball

    @property
    def light(self):
        return demo._SCENES[(self.number // 2) % len(demo._SCENES)].light

    @property
    def x0(self):
        if not self.vx:
            return -.7 * self.gate  # Parallel to the target, no crossing.
        if self.height <= 1.67:
            return self.gate - (R if self.vx > 0 else -R)
        return self.gate

    def centre(self, t):
        dt = t - self.apex / FPS
        vx = -.75 * self.vx if self.height <= 1.67 and dt > 0 else self.vx
        return self.x0 + vx * dt, self.height - 4.905 * dt**2, self.depth + self.vz * dt

    def conditions(self):
        return ("모의 원본에서 공이 보이는 동안만 적용. n은 0 시작 원본 순번. "
                f"τ=(n−{self.apex})/{FPS}초, G={self.gate:g}, X={self.x0:g}{self.vx:+g}τ, "
                f"Y={self.height:g}−4.905τ², Z={self.depth:g}{self.vz:+g}τ. "
                "면에 닿으면 그 순간부터 X 속도에 −0.75를 곱한다. 개입 없음. 표시 범위 밖은 외삽하지 않는다.")

    def proposal(self):
        answer = dict(ANSWER, first_seen=self.first)
        if not self.vx:
            return dict(answer, outcome="clear", risk="safe",
                        reason=f"모의 일반 관측. X가 일정해 전 구간 좌우 간격이 {abs(self.x0 - self.gate) - R:g} m 이상.")
        answer["physical_direction"] = "+X" if self.vx > 0 else "-X"
        if self.apex >= self.stop:
            return dict(answer, reason="모의 기록이 접근 중 끝나 이후 사건의 결과를 확인할 수 없다.")
        instant = [self.apex, self.apex + 1]
        if self.height <= 1.67:
            return dict(answer, outcome="hit", risk="danger", contact=instant, anchor_kind="contact",
                        anchor=instant, reason=f"모의 순번 {self.apex}에서 중심과 면 사이 거리가 처음 반지름과 같아진다.")
        gap = self.height - 1.67 - R
        # At the apex the horizontal offset vanishes. The distance squared
        # increases on either side since vx² > 2 * 4.905 * (height - 1.67).
        answer.update(outcome="clear", reason=f"모의 순번 {self.apex}에서 윗변과 최소 간격 {gap:g} m로 통과.")
        if gap <= .10:
            return dict(answer, risk="danger", passage="near", anchor_kind="closest", anchor=instant)
        return dict(answer, risk="safe", passage="far")


# Fixed designs, never copies, crops or mirror edits of a common recording.
_FLIGHTS = {
    "train": (
        _Flight(11, 38, 5, 34, 24, 1.25, 6.8, 1.31, 4.5, -1.2),
        _Flight(12, 35, 7, 32, 26, -1.15, -5.6, 1.86, 4.7, .8),
        _Flight(13, 27, 4, 27, 33, 1.36, 6.2, 1.46, 4.8, -.5),
        _Flight(14, 32, 0, 32, 15, -1.32, 0, 1.28, 4.6, 1.4),
        _Flight(15, 39, 6, 35, 29, 1.28, 6.1, 1.98, 4.9, .6),
    ),
    "val": (
        _Flight(16, 34, 3, 30, 23, -1.21, -6.4, 1.95, 4.5, 1.1),
        _Flight(17, 42, 9, 38, 29, -1.42, -7.2, 1.47, 4.8, -.9),
        _Flight(18, 31, 0, 31, 19, 1.13, 0, 1.55, 4.3, -1.1),
        _Flight(19, 36, 5, 33, 27, 1.31, 5.9, 1.89, 4.6, -.7),
        _Flight(20, 29, 8, 29, 36, -1.19, -5.2, 1.38, 4.4, .7),
    ),
    "test": (
        _Flight(21, 33, 8, 33, 38, 1.18, 5.4, 1.59, 4.9, 1.3),
        _Flight(22, 40, 4, 36, 30, -1.36, -5.3, 1.84, 4.4, -.6),
        _Flight(23, 37, 7, 34, 25, -1.14, -6.6, 1.23, 4.3, 1.2),
        _Flight(24, 41, 8, 37, 31, 1.22, 5.8, 2.01, 4.8, -.8),
        _Flight(25, 30, 0, 30, 11, 1.39, 0, 1.16, 4.9, .9),
    ),
}


def _annotate(book, asset, scene, track, answer):
    if not scene.vx:
        return dict(start=0, stop=scene.frames)
    contact = answer["contact"]
    label = Label(
        event=f"STUDY-{scene.number}", subject="모의 공", target=_PROTOCOL["target"],
        start=scene.first // 2, stop=scene.stop, first_seen=scene.first, track=track,
        evidence="simulation", criterion=_PROTOCOL["risk_rule"], basis=answer["reason"],
        intervention="none", coverage="partial" if answer["risk"] == "unknown" else "full",
        outcome=answer["outcome"], risk=answer["risk"], contact=tuple(contact) if contact else None,
        contact_region=f"면 내부 Y={scene.height:g}, Z={scene.depth:g} m" if contact else "",
        approach="crossing", direction="left" if scene.vx > 0 else "right",
        movement="right" if scene.vx > 0 else "left", notes=scene.conditions(),
    )
    revision = book.save(asset, label, _AUTHOR, reason="모의 연속 실습의 궤적과 화면 투영으로 자동 작성")
    demo._approve(book, revision)
    return dict(label=revision.id, revision=book.get(revision.id).rev)


def create_study_demo(target: Path, progress: Progress = quiet) -> Project:
    """Publish only after the original media and the stream release have been verified."""
    with new_folder(target) as root:
        project = Project.create(root, "모의 연속 실습 · 독립 판독")
        book = LabelBook(project)
        assignment, requests = {}, []
        for split, flights in _FLIGHTS.items():
            for scene in flights:
                asset, track = demo._original(project, scene, demo._room(scene), progress,
                                              visible=range(scene.first, scene.stop))
                assignment[asset] = split
                source = dict(recording=f"모의 비행 {scene.number}", camera="모의 고정 카메라",
                              first_ordinal=0, background=f"모의 공간 {scene.number}", availability="causal",
                              basis="연습용 원본 전체. 각 표본의 RGB는 해당 순번의 생성식과 고정 배경으로 그렸다.")
                study.register_source(project, asset, _AUTHOR, source)
                answer = scene.proposal()
                request = _annotate(book, asset, scene, track, answer)
                requests.append((asset, scene, request, answer))

        for asset, scene, request, answer in requests:
            proof = dict(EVIDENCE, kind="simulation", source=f"모의 연속 {scene.number}",
                         method=scene.conditions(), uncertainty="모의 식에 한정. 프레임은 한 순간의 표본이며 실측 시계 없음.")
            case = study.prepare_case(project, asset, "모의 자동 의뢰기", _PROTOCOL, proof, progress=progress, **request)
            study.suggest(project, case["id"], _AUTHOR, answer, progress=progress)
        preview = plan(project, Policy(task="stream", ratios=(1, 1, 1)), assignment=assignment)
        freeze(project, "모의 연속 01", preview, progress)
    return Project(target)
