"""CPU tools for editing an observed foreground on a fixed background.

Boxes describe continuous pixel edges. These functions produce only image
geometry, review suggestions and RGB pixels. They do not infer physical events.
"""
from __future__ import annotations

from bisect import bisect_left
from dataclasses import dataclass
from fractions import Fraction
from math import ceil, floor, isfinite
from typing import Sequence

import cv2
import numpy as np


@dataclass(frozen=True, slots=True)
class Box:
    """Half-open [x, x+w) × [y, y+h) in displayed image pixels."""

    x: float
    y: float
    w: float
    h: float

    def __post_init__(self):
        for name in ("x", "y", "w", "h"):
            value = getattr(self, name)
            if isinstance(value, (np.floating, np.integer)):
                value = value.item()
                object.__setattr__(self, name, value)
            if type(value) not in (int, float) or not isfinite(value):
                raise ValueError("박스 좌표와 크기는 유한한 숫자여야 합니다.")
        if (not self.x < self.x + self.w < float("inf")
                or not self.y < self.y + self.h < float("inf")):
            raise ValueError("박스의 너비와 높이는 양수여야 합니다.")

    @property
    def center(self) -> tuple[float, float]:
        return self.x + self.w / 2, self.y + self.h / 2


def _ordered(keys, times):
    if not keys or any(
        type(i) is not int or not 0 <= i < len(times) or not isinstance(b, Box)
        for i, b in keys.items()
    ):
        raise ValueError("표시 시각에 대응하는 박스 키프레임이 필요합니다.")
    return sorted(keys)


def _at(keys, order, index, times):
    if type(index) is not int:
        raise ValueError("표시 시각에 대응하는 박스 키프레임이 필요합니다.")
    if not order[0] <= index <= order[-1]:
        raise ValueError("키프레임 범위 밖으로 경로를 연장할 수 없습니다.")
    if index in keys:
        return keys[index]
    j = bisect_left(order, index)
    lo, hi = order[j - 1], order[j]
    if not times[lo] < times[index] < times[hi]:
        raise ValueError("키프레임 사이의 표시 시각이 증가해야 합니다.")
    k = float((times[index] - times[lo]) / (times[hi] - times[lo]))
    a, b = keys[lo], keys[hi]
    return Box(a.x + k * (b.x - a.x), a.y + k * (b.y - a.y),
               a.w + k * (b.w - a.w), a.h + k * (b.h - a.h))


def interpolate(keys: dict[int, Box], index: int, times: Sequence[Fraction]) -> Box:
    """One-shot lookup. The caller may have changed any key since the last call."""
    return _at(keys, _ordered(keys, times), index, times)


class BoxTrack:
    """A validated snapshot for repeated lookup within one job or editor revision."""

    def __init__(self, keys: dict[int, Box], times: Sequence[Fraction]):
        self._keys = dict(keys)
        self._times = tuple(times)
        self.order = tuple(_ordered(self._keys, self._times))

    def __getitem__(self, index: int) -> Box:
        return _at(self._keys, self.order, index, self._times)


def _check_frames(rgb, *others):
    if (not isinstance(rgb, np.ndarray) or rgb.dtype != np.uint8 or rgb.ndim != 3
            or rgb.shape[2] != 3 or 0 in rgb.shape):
        raise ValueError("빈 이미지가 아닌 RGB uint8 배열(H, W, 3)이 필요합니다.")
    for image in others:
        if image is not None and (not isinstance(image, np.ndarray)
                                  or image.dtype != np.uint8 or image.shape != rgb.shape):
            raise ValueError("공 원본과 빈 배경은 현재 영상과 크기와 형식이 같아야 합니다.")


def _region(box, size, margin=0):
    """Image slices including margin, clipped without shifting the object."""
    def span(x, length, limit):
        return slice(min(limit, max(0, floor(x) - margin)),
                     max(0, min(limit, ceil(x + length) + margin)))

    return span(box.y, box.h, size[0]), span(box.x, box.w, size[1])


def _inside(box, size):
    h, w = size
    return 0 <= box.x and box.x + box.w <= w and 0 <= box.y and box.y + box.h <= h


def _reveals_missing(source, target, size):
    """Do any clipped source edges become newly visible at the destination?"""
    for s, length, t, extent, edge in (
        (source.x, source.w, target.x, target.w, size[1]),
        (source.y, source.h, target.y, target.h, size[0]),
    ):
        if (max(0, -s) / length > max(0, -t) / extent + 1e-9
                or max(0, s + length - edge) / length > max(0, t + extent - edge) / extent + 1e-9):
            return True
    return False


def _refine(rgb, plate, box):
    """Correct scale drift only when a distinct component covers the centre."""
    roi = _region(box, rgb.shape[:2], max(3, ceil(max(box.w, box.h) * .35)))
    patch = rgb[roi]
    if plate is None:
        border = np.vstack((patch[0], patch[-1], patch[:, 0], patch[:, -1]))
        bg = np.median(border, axis=0).astype(np.int16)
        distance = np.abs(patch.astype(np.int16) - bg).max(axis=2).astype(np.uint8)
    else:
        distance = cv2.absdiff(patch, plate[roi]).max(axis=2)
    _, binary = cv2.threshold(distance, 0, 255, cv2.THRESH_BINARY | cv2.THRESH_OTSU)
    _, labels, stats, _ = cv2.connectedComponentsWithStats(binary)
    cx, cy = box.center
    label = labels[floor(cy) - roi[0].start, floor(cx) - roi[1].start]
    if label:
        x, y, w, h, area = map(int, stats[label])
        if (area >= .35 * w * h and .65 <= w / box.w <= 1.4 and .65 <= h / box.h <= 1.4
                and 0 < x and x + w < patch.shape[1] and 0 < y and y + h < patch.shape[0]):
            return Box(x + roi[1].start, y + roi[0].start, w, h)
    return box


def suggest(previous_rgb: np.ndarray, current_rgb: np.ndarray, box: Box, *,
            plate: np.ndarray | None = None, radius: int | None = None) -> tuple[Box, float]:
    """Suggest one local RGB template match. The score is not a probability."""
    _check_frames(previous_rgb, current_rgb, plate)
    size = previous_rgb.shape[:2]
    if current_rgb is None or not isinstance(box, Box):
        raise ValueError("이전 장과 현재 장, 관측 박스가 필요합니다.")
    if radius is not None and (type(radius) is not int or radius < 1):
        raise ValueError("탐색 반경은 양의 정수 픽셀이어야 합니다.")
    if not _inside(box, size) or min(box.w, box.h) < 2:
        return box, 0.0

    # Include a narrow ring so a solid-colour object still has contrast.
    margin = max(2, round(min(box.w, box.h) * 0.2))
    ref = _region(box, size, margin)
    area = _region(box, size, margin + (radius or max(48, ceil(max(box.w, box.h) * 2))))
    template, scene = previous_rgb[ref], current_rgb[area]
    if plate is not None:
        template = cv2.absdiff(template, plate[ref])
        scene = cv2.absdiff(scene, plate[area])
    contrast = float(np.max(np.std(template, axis=(0, 1))))
    if contrast < 4:
        return box, 0.0

    # Limit matching work on large objects. Keep the original pixel coordinates.
    factor = min(1.0, 80 / max(template.shape[:2]))
    if factor < 1:
        if min(scene.shape[:2]) * factor < 1:
            return box, 0.0
        scene = cv2.resize(scene, None, fx=factor, fy=factor, interpolation=cv2.INTER_AREA)
    sy, sx = scene.shape[0] / (area[0].stop - area[0].start), scene.shape[1] / (
        area[1].stop - area[1].start)
    candidates = []
    for scale in (1.0, 0.8, 1.2, 1.5):
        w, h = round(template.shape[1] * scale * sx), round(template.shape[0] * scale * sy)
        if w > scene.shape[1] or h > scene.shape[0] or min(w, h) < 3:
            continue
        patch = cv2.resize(template, (w, h), interpolation=cv2.INTER_LINEAR)
        scores = cv2.matchTemplate(scene, patch, cv2.TM_CCOEFF_NORMED)
        # Keep two spatially distinct peaks per scale to detect lookalikes.
        for _ in range(2):
            _, peak, _, (x, y) = cv2.minMaxLoc(scores)
            if peak <= 0:
                break
            window = scene[y:y + h, x:x + w]
            error = cv2.norm(window, patch, cv2.NORM_L2) / patch.size ** .5
            # A high-contrast background can match at the old location after
            # a tiny object disappears. Check the centre separately.
            core = np.s_[h // 3:h - h // 3, w // 3:w - w // 3]
            inside = cv2.norm(window[core], patch[core], cv2.NORM_L2) / patch[core].size ** .5
            score = peak * max(0, 1 - error / max(32, 2 * contrast)) * max(0, 1 - inside / 128)
            scale_x, scale_y = w / sx / template.shape[1], h / sy / template.shape[0]
            found = Box(area[1].start + x / sx + (box.x - ref[1].start) * scale_x,
                        area[0].start + y / sy + (box.y - ref[0].start) * scale_y,
                        box.w * scale_x, box.h * scale_y)
            candidates.append((score, found))
            scores[max(0, y - h // 2):y + h // 2 + 1,
                   max(0, x - w // 2):x + w // 2 + 1] = -1
    if not candidates:
        return box, 0.0
    best, result = max(candidates, key=lambda c: c[0])
    cx, cy = result.center
    second = max((score for score, candidate in candidates
                  if abs(candidate.center[0] - cx) > result.w / 2
                  or abs(candidate.center[1] - cy) > result.h / 2), default=0)
    confidence = min(best, 1.0) * min(1.0, 4 * (best - second))
    return (_refine(current_rgb, plate, result), confidence) if confidence > 0 else (box, 0.0)


def suggest_color(previous_rgb: np.ndarray, current_rgb: np.ndarray, box: Box, *,
                  radius: int | None = None) -> tuple[Box, float]:
    """Local colour-blob translation for vivid objects against textured scenes.

    Keep the user's box size. Refuse a grey seed, weak signal, border clipping
    or similarly convincing candidates. Scores are heuristic, never labels.
    """
    _check_frames(previous_rgb, current_rgb)
    size = previous_rgb.shape[:2]
    if not isinstance(box, Box) or current_rgb is None:
        raise ValueError("두 장과 관측 박스를 지정하세요.")
    if radius is not None and (type(radius) is not int or radius < 1):
        raise ValueError("탐색 반경은 양의 정수 픽셀이어야 합니다.")
    if min(box.w, box.h) < 3 or not _inside(box, size):
        return box, 0.
    cx, cy = box.center
    inner = Box(cx - box.w * .2, cy - box.h * .2, box.w * .4, box.h * .4)
    patch = cv2.cvtColor(previous_rgb[_region(inner, size)], cv2.COLOR_RGB2HSV)
    hue, sat, val = cv2.split(patch)
    s, v = float(np.median(sat)), float(np.median(val))
    if s < 65 or v < 60:
        return box, 0.
    angles = hue.astype(np.float32) * (np.pi / 90.)
    mean = np.mean(np.exp(1j * angles))
    if abs(mean) < .9:
        return box, 0.
    h = float(np.angle(mean) * (90. / np.pi)) % 180

    def mask(rgb):
        hue, sat, val = cv2.split(cv2.cvtColor(rgb, cv2.COLOR_RGB2HSV))
        delta = np.abs(hue.astype(np.float32) - h)
        region = (np.minimum(delta, 180 - delta) <= 10) & (sat >= max(50, s * .55)) & (val >= v * .82)
        return region.astype(np.uint8)

    area = int(mask(previous_rgb[_region(box, size)]).sum())
    if area < max(6, .08 * box.w * box.h):
        return box, 0.
    search = _region(box, size, radius or max(48, ceil(2 * max(box.w, box.h))))
    binary = mask(current_rgb[search])
    count, _, stats, centres = cv2.connectedComponentsWithStats(binary)
    choices = []
    for j in range(1, count):
        x, y, w, height, n = map(int, stats[j])
        if (n < max(6, area / 2) or n > area * 2 or n < w * height * .25 or x <= 0 or y <= 0
                or w > box.w * 1.4 or height > box.h * 1.4
                or x + w >= binary.shape[1] or y + height >= binary.shape[0]):
            continue
        x, y = centres[j] + .5
        found = Box(search[1].start + x - box.w / 2, search[0].start + y - box.h / 2, box.w, box.h)
        score = min(n / area, area / n)
        choices.append((score, found))
    if not choices:
        return box, 0.
    choices.sort(key=lambda p: -p[0])
    best, found = choices[0]
    if not _inside(found, size):
        return box, 0.
    if len(choices) > 1:
        best *= min(1., 3 * (best - choices[1][0]))
    return found, best


def _silhouette(box, roi, shape, polygon):
    """Rasterize at pixel centres, sharing normalised vertices between frames."""
    rows, cols = roi
    u = (np.arange(cols.start, cols.stop)[None, :] + .5 - box.x) / box.w
    v = (np.arange(rows.start, rows.stop)[:, None] + .5 - box.y) / box.h
    if shape == "ellipse":
        return ((u - .5) ** 2 + (v - .5) ** 2 <= .25) & (u < 1) & (v < 1)
    if shape in ("rect", "rectangle"):
        return (u >= 0) & (u < 1) & (v >= 0) & (v < 1)
    if shape != "polygon":
        raise ValueError("마스크 모양은 ellipse, rectangle, polygon 중 하나입니다.")
    vertices = np.asarray(polygon, dtype=np.float32)
    if (vertices.ndim != 2 or vertices.shape[1] != 2 or len(vertices) < 3
            or not np.all((vertices >= 0) & (vertices <= 1))
            or cv2.contourArea(vertices) == 0):
        raise ValueError("박스 안의 면적이 있는 다각형을 0~1 상대 좌표로 지정하세요.")
    mask = np.zeros((v.size, u.size), bool)
    x0, y0 = vertices[-1]
    for x1, y1 in vertices:
        if y0 != y1:
            mask ^= ((v > y0) != (v > y1)) & (u < x0 + (v - y0) * (x1 - x0) / (y1 - y0))
        x0, y0 = x1, y1
    return mask


def _opacity(mask, feather):
    if type(feather) not in (int, float) or not isfinite(feather) or feather < 0:
        raise ValueError("경계 너비는 0 이상의 유한한 픽셀 값이어야 합니다.")
    if feather == 0 or not mask.size:
        return mask.astype(np.float32)
    # Feather inward only. Never sample a surrounding rectangular strip as foreground.
    d = cv2.distanceTransform(np.pad(mask.astype(np.uint8), 1), cv2.DIST_L2, 5)[1:-1, 1:-1]
    return np.clip((d - .5) / feather, 0, 1)


def object_mask(size: tuple[int, int], box: Box, *, shape="ellipse", polygon=None,
                feather=1.0) -> np.ndarray:
    """Return a full-resolution float32 geometric opacity mask for review."""
    if len(size) != 2 or min(size) < 1:
        raise ValueError("마스크에 양의 높이와 너비가 필요합니다.")
    mask = np.zeros(size, dtype=np.float32)
    roi = _region(box, size)
    mask[roi] = _opacity(_silhouette(box, roi, shape, polygon), feather)
    return mask


def _plate_indices(size, roi, shift, occluder, active):
    # Registration is defined on the visible subject and removal mask only.
    # A clipped *unused* inpainting margin must not displace the sampling grid.
    dx, dy = shift
    yy, xx = np.nonzero(active)
    y, x = yy + roi[0].start + dy, xx + roi[1].start + dx
    if (np.any(y < 0) or np.any(y >= size[0]) or np.any(x < 0) or np.any(x >= size[1])
            or (occluder is not None and np.any(occluder[y, x]))):
        raise ValueError("정렬한 배경이 화면 밖이거나 보호 영역과 겹칩니다. 배경 위치를 다시 맞추세요.")
    return y, x


def _plate_patch(plate, roi, shift, occluder, active):
    if shift is None:
        return plate[roi]
    y, x = _plate_indices(plate.shape[:2], roi, shift, occluder, active)
    patch = np.zeros((*active.shape, 3), np.uint8)
    patch[active] = plate[y, x]
    return patch


def _removal_region(size, original, shape, polygon, padding, occluder):
    # A small extra ring gives inpaint intact neighbours even after dilation.
    roi = _region(original, size, padding + 8)
    mask = _silhouette(original, roi, shape, polygon)
    if padding and mask.any():
        mask = cv2.dilate(mask.astype(np.uint8), None, iterations=padding) != 0
    if occluder is not None:
        mask &= occluder[roi] == 0
    return roi, mask


def plate_selection(size, original, *, shape, polygon, padding, protection, shift=(0, 0)):
    """Plate pixels copied to the removal area, before adding the foreground."""
    selected = np.zeros(size, np.uint8)
    if shift is None:
        return selected
    guard = None
    if protection:
        x, y, w, h = protection
        guard = np.zeros(size, bool)
        guard[y:y+h, x:x+w] = True
    roi, mask = _removal_region(size, original, shape, polygon, padding, guard)
    selected[_plate_indices(size, roi, shift, guard, mask)] = 1
    return selected


def _remove(result, original, plate, shape, polygon, padding, occluder, shift, registered):
    roi, mask = _removal_region(result.shape[:2], original, shape, polygon, padding, occluder)
    if not mask.any():
        return
    patch = result[roi]
    if plate is not None:
        patch[mask] = _plate_patch(plate, roi, shift, occluder, mask)[mask]
    else:
        invalid = mask
        if registered and occluder is not None:
            # Version 2 fallback: do not use a protected foreground object's
            # colours to paint the neighbouring hole. Version 1 renders keep
            # their original context to preserve exact project replays.
            invalid = mask | (occluder[roi] != 0)
        if invalid.all():
            raise ValueError("주변에 복원에 쓸 픽셀이 없습니다. 빈 배경을 지정하세요.")
        context = np.where(invalid[..., None], np.uint8(0), patch) if registered else patch
        clean = cv2.inpaint(context, invalid.astype(np.uint8), 3, cv2.INPAINT_TELEA)
        patch[mask] = clean[mask]


_srgb = np.arange(256, dtype=np.float32) / 255
_LINEAR = np.where(_srgb <= .04045, _srgb / 12.92, ((_srgb + .055) / 1.055) ** 2.4)


def _encode(linear):
    c = np.clip(linear, 0, 1)
    srgb = np.where(c <= .0031308, c * 12.92, 1.055 * c ** (1 / 2.4) - .055)
    return np.rint(srgb * 255).astype(np.uint8)


def _cutout(pixels, opacity, background, difference):
    """Premultiplied linear RGB for resampling, plus one opacity channel."""
    color = _LINEAR[pixels]
    a = opacity[..., None]
    if background is None:
        premultiplied = color * a
    else:
        if difference is not None:
            diff = cv2.absdiff(pixels, background).max(axis=2, keepdims=True).astype(np.float32)
            ramp = min(255 - difference, max(1, difference))
            a = a * np.clip((diff - difference) / ramp, 0, 1)
            if not a.any():
                raise ValueError("빈 배경과 구분되는 공이 없습니다. 차분 기준과 박스를 확인하세요.")
        bg = _LINEAR[background]
        # I = a F + (1-a) B, 0 <= F <= 1. Raise low edge coverage only
        # as much as required to make the observed foreground representable.
        delta = color - bg
        limit = np.where(delta > 0, 1 - bg, bg)
        minimum = np.max(np.abs(delta) / np.maximum(limit, 1e-8), axis=2, keepdims=True)
        a = np.where(a > 0, np.maximum(a, minimum), 0)
        premultiplied = np.clip(color - (1 - a) * bg, 0, a)
    return np.concatenate((premultiplied, a), axis=2)


def composite(rgb: np.ndarray, original: Box, target: Box | None, *,
              foreground: np.ndarray | None = None, source: Box | None = None,
              plate: np.ndarray | None = None, shape="ellipse", feather=1.0, padding=2,
              polygon=None, occluder: np.ndarray | None = None,
              difference: int | None = None, offsets=None) -> np.ndarray:
    """Remove the current object and optionally insert a retimed foreground.

    The reference plate is a registered empty image. The optional occluder is
    a fixed mask of nearer objects in both the background and foreground frame.
    Nonzero pixels stay untouched, including when the foreground is retimed.
    Optional plate offsets are separate for the displayed and foreground frames.
    A missing entry in an offset pair explicitly requests local restoration.
    """
    _check_frames(rgb, foreground, plate)
    size = rgb.shape[:2]
    if not isinstance(original, Box) or any(b is not None and not isinstance(b, Box)
                                            for b in (target, source)):
        raise ValueError("관측 박스와 목표 박스를 확인하세요.")
    if type(padding) is not int or padding < 0 or padding > max(size):
        raise ValueError("제거 여백은 영상 크기 이하의 0 이상 정수 픽셀이어야 합니다.")
    if difference is not None and (plate is None or type(difference) is not int
                                   or not 0 <= difference < 255):
        raise ValueError("차분으로 공을 분리하려면 빈 배경과 0~254의 정수 기준이 필요합니다.")
    if occluder is not None and (not isinstance(occluder, np.ndarray)
                                 or occluder.shape != size
                                 or occluder.dtype not in (np.uint8, np.bool_)):
        raise ValueError("가림 마스크는 원본 크기의 2차원 bool 또는 uint8 배열이어야 합니다.")
    removal_plate = plate
    removal_shift = fg_shift = None
    if offsets is not None:
        if (plate is None or not isinstance(offsets, tuple) or len(offsets) != 2 or any(s is not None and
                (not isinstance(s, tuple) or len(s) != 2 or not all(type(v) is int and abs(v) < 64 for v in s))
                for s in offsets)):
            raise ValueError("배경 두 시점의 정렬값을 확인하세요.")
        removal_shift, fg_shift = offsets
        if removal_shift is None:
            removal_plate = None
        if fg_shift is None:
            if difference is not None:
                raise ValueError("배경이 정렬되지 않은 장에 차분 기준을 적용할 수 없습니다.")
            plate = None
    result = rgb.copy()
    _remove(result, original, removal_plate, shape, polygon, padding, occluder, removal_shift, offsets is not None)
    if target is None:
        return result
    dst = _region(target, size)
    h, w = result[dst].shape[:2]
    if not h or not w:
        return result
    source = original if source is None else source
    if _reveals_missing(source, target, size):
        raise ValueError("잘린 부분이 드러납니다. 온전히 보이는 공 원본을 지정하세요.")
    src = _region(source, size)
    mask = _silhouette(source, src, shape, polygon)
    if not mask.any():
        raise ValueError("공 원본의 마스크 안에 보이는 픽셀이 없습니다.")
    if occluder is not None and source != target and np.any(occluder[src][mask]):
        raise ValueError("가려진 공은 옮길 수 없습니다. 보호 영역과 물체 원본을 확인하세요.")

    image = rgb if foreground is None else foreground
    background = None if plate is None else _plate_patch(plate, src, fg_shift, occluder, mask)
    cutout = _cutout(image[src], _opacity(mask, feather), background, difference)

    # Inverse-map destination pixel centres to the *unclipped* boxes. Clipping
    # the displayed ROI first must never shrink the object as it leaves view.
    sx, sy = source.w / target.w, source.h / target.h
    x = source.x - src[1].start - .5 + (dst[1].start + .5 - target.x) * sx
    y = source.y - src[0].start - .5 + (dst[0].start + .5 - target.y) * sy
    rgba = cv2.warpAffine(cutout, np.array([[sx, 0, x], [0, sy, y]]), (w, h),
                          flags=cv2.INTER_LINEAR | cv2.WARP_INVERSE_MAP,
                          borderMode=cv2.BORDER_REPLICATE)
    patch = result[dst]
    mixed = _encode(rgba[:, :, :3] + (1 - rgba[:, :, 3:]) * _LINEAR[patch])
    visible = _silhouette(target, dst, "rect", None)
    if occluder is not None:
        visible &= occluder[dst] == 0
    np.copyto(patch, mixed, where=visible[..., None])
    return result
