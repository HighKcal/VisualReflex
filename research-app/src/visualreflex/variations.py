"""Build one-factor controls and factorial conditions from one editor recipe."""
from __future__ import annotations

from dataclasses import dataclass, replace
from itertools import product
from math import prod
import re

from .edit import Recipe, rate
from .effects import COLOR_FIELDS
from .media import quiet
from .project import title
from .render import _schedule
from .series import _unique, check_motion_output
from .timing import Schedule

FIELDS = {k: text for text, k, _ in COLOR_FIELDS}
FIELDS.update(seed="난수 시드", size="해상도", speed="저장 배속", fps="출력 FPS", stride="표본 간격")
_COLOR = {k: bounds for _, k, bounds in COLOR_FIELDS}
_TIME = {"speed", "fps", "stride"}
LIMIT = 64


@dataclass(frozen=True)
class Condition:
    description: str
    recipe: Recipe
    schedule: Schedule
    width: int
    height: int

    @property
    def rgb_bytes(self):
        return self.width * self.height * len(self.schedule) * 3


def _value(key, text, frames):
    if key in ("size", "fps") and text == "원래":
        return None
    if key == "size":
        match = re.fullmatch(r"([0-9]{1,5})\s*[xX×]\s*([0-9]{1,5})", text)
        if not match:
            raise ValueError("해상도는 640×360 또는 원래처럼 입력하세요.")
        return tuple(map(int, match.groups()))
    if key in ("fps", "speed"):
        if not re.fullmatch(r"\+?(?:[0-9]+/[0-9]+|[0-9]+(?:\.[0-9]*)?|\.[0-9]+)", text):
            raise ValueError(f"{FIELDS[key]}에 숫자 또는 분수를 입력하세요.")
        return str(rate(text, FIELDS[key], 2000 if key == "fps" else 64))
    if key in ("seed", "stride"):
        lo, hi = (0, 2**31-1) if key == "seed" else (1, frames)
        if not re.fullmatch(r"[0-9]+", text) or not lo <= int(text) <= hi:
            raise ValueError(f"{FIELDS[key]}에 {lo}~{hi} 사이의 정수를 입력하세요.")
        return int(text)
    lo, hi, _, _, digits = _COLOR[key]
    if not re.fullmatch(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)", text):
        raise ValueError(f"{FIELDS[key]}에 숫자를 입력하세요.")
    value = float(text)
    if not lo <= value <= hi or len(text.partition(".")[2].rstrip("0")) > digits:
        raise ValueError(f"{FIELDS[key]} 범위는 {lo}~{hi}, 소수 {digits}자리까지입니다.")
    return value


def _parse(fields, frames):
    if not isinstance(fields, dict) or fields.keys() - FIELDS.keys():
        raise ValueError("알 수 없는 조건입니다.")
    axes = {}
    for key in FIELDS:
        text = fields.get(key, "")
        if not isinstance(text, str) or len(text) > 512:
            raise ValueError(f"{FIELDS[key]} 목록이 잘못되었습니다.")
        if not text.strip():
            continue
        values = [s.strip() for s in text.split(",")]
        if any(not v or len(v) > 32 for v in values):
            raise ValueError(f"{FIELDS[key]} 값을 쉼표로 구분하세요. 빈 항목이나 긴 값이 있습니다.")
        parsed = [_value(key, v, frames) for v in values]
        if len(set(parsed)) != len(parsed):
            raise ValueError(f"{FIELDS[key]}에 같은 값이 있습니다.")
        axes[key] = parsed
    if not axes:
        raise ValueError("바꿀 조건을 한 가지 이상 입력하세요.")
    return axes


def display(value):
    if value is None:
        return "원래"
    if isinstance(value, tuple):
        return f"{value[0]}×{value[1]}"
    return f"{value:g}" if isinstance(value, float) else str(value)


def variants(recipe, index, fields, *, combine=False, baseline=False):
    """No file I/O. Keep the same motion, crop, mirror, seed mode and cover."""
    axes = _parse(fields, recipe.stop - recipe.start)
    fixed_seed = None
    if not combine and not recipe.look.noise and any(axes.get("noise", ())) and "seed" in axes:
        # An inactive seed cannot be a factor of its own. Pin one for the
        # noise sweep only, preserving the original recipes for the controls.
        if len(axes["seed"]) != 1:
            raise ValueError("한 항목씩 바꿀 때는 잡음에 고정 시드 한 개를 쓰세요. 여러 시드는 모든 조합으로 지정하세요.")
        fixed_seed, = axes.pop("seed")
    noise = axes.get("noise", [recipe.look.noise]) if combine else [recipe.look.noise]
    if "seed" in axes and not any(noise):
        raise ValueError("시드를 적용하려면 0보다 큰 잡음을 지정하세요.")
    if combine:
        total = prod(map(len, axes.values()))
        choices = (dict(zip(axes, values)) for values in product(*axes.values()))
    else:
        total = sum(map(len, axes.values()))
        choices = ({k: v} for k, values in axes.items() for v in values)
    if total > LIMIT:
        raise ValueError(f"입력 조합이 {total:,}개입니다. 한 번에 {LIMIT}개 이하로 나누세요.")
    w, h = index.meta["width"], index.meta["height"]
    original = recipe.look.resolve(w, h)
    native = original.w, original.h
    conditions, seen = [], set()

    def add(values):
        if fixed_seed is not None and values.get("noise"):
            values = dict(values, seed=fixed_seed)
        look = replace(recipe.look, **{k: v for k, v in values.items() if k not in _TIME})
        item = replace(recipe, look=look, **{k: v for k, v in values.items() if k in _TIME})
        g = look.resolve(w, h)
        # The caller validates the shared motion once. Changing output time
        # can select different source samples, checked again before enqueue.
        schedule = replace(item, motion=None).plan(index.timeline)
        effective = replace(look, size=(g.width, g.height), seed=look.seed if look.noise else 0)
        key = effective, schedule.speed, schedule.fps, schedule.stride
        if key in seen:
            return
        seen.add(key)
        if len(seen) > LIMIT:
            raise ValueError(f"기준을 포함해 한 번에 {LIMIT}개 이하로 나누세요.")
        parts = []
        for k, v in values.items():
            if k == "seed" and not look.noise:
                continue
            parts.append(f"{FIELDS[k]} {display(native if k == 'size' and v is None else v)}")
        conditions.append(Condition(" · ".join(parts) or "현재 조건", item, schedule, g.width, g.height))

    if baseline:
        add({})
    for candidate in choices:
        add(candidate)
    return conditions


def prepare_variants(project, asset, name, recipe: Recipe, fields, *, combine=False, baseline=False,
                     reserved=(), progress=quiet):
    """Use the same media, timing and mask checks as the original motion queue."""
    name = title(name)
    index = project.index(asset)
    recipe.plan(index.timeline)
    choices = variants(recipe, index, fields, combine=combine, baseline=baseline)
    project.verify_file(asset, progress)
    if recipe.motion and recipe.motion.plate and recipe.motion.plate[0] != asset:
        project.verify_file(recipe.motion.plate[0], progress)
    used = set(reserved)
    used.update(row["name"] for row in project.rows("SELECT name FROM assets"))
    entries, checked_time, checked_motion = [], set(), set()
    for i, condition in enumerate(choices):
        progress("화면·시간 조건 확인", i, len(choices))
        item, schedule = condition.recipe, condition.schedule
        output = _unique(condition.description, name, used)
        timing = schedule.speed, schedule.fps, schedule.stride
        if timing not in checked_time:
            _schedule(schedule, progress)
            checked_time.add(timing)
        visible = timing, condition.width, condition.height
        if item.motion and visible not in checked_motion:
            geometry = item.look.resolve(index.meta["width"], index.meta["height"])
            check_motion_output(project, asset, output, item, schedule, geometry, progress,
                                f"{i+1}/{len(choices)}  ·  {output[:40]}  ·  합성 확인")
            checked_motion.add(visible)
        if item.motion:
            item = replace(item, motion=item.motion.snapshot())
        entries.append((output, item))
    progress("화면·시간 조건 확인", len(choices), len(choices))
    return entries
