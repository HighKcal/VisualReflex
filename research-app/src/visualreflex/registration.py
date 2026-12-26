"""Optional integer translation for a nearly stationary camera and a clean plate.

All offsets map a current-frame pixel to a pixel in the plate. Store the
actual sampling decisions so that replays never need to match images again.
"""
from __future__ import annotations

from bisect import bisect_left
from dataclasses import dataclass, replace

import cv2
import numpy as np

from .motion import Box, _check_frames, _region

REASONS = {
    "texture": "주변 무늬 부족",
    "ambiguous": "비슷한 후보가 여럿",
    "weak": "배경 불일치",
    "boundary": "탐색 끝에 걸림",
    "outside": "빈 배경 밖",
    "protected": "보호 영역과 겹침",
    "manual": "직접 제외",
}


@dataclass(frozen=True, slots=True)
class PlateFit:
    start: int
    radius: int
    # A reason disables the plate for removal and for foreground extraction.
    steps: tuple[tuple[int, int] | str, ...]
    # Keep the original fit when a reviewer vetoes a contaminated sample.
    omitted: tuple[int, ...] = ()

    def __post_init__(self):
        if (type(self.start) is not int or self.start < 0 or type(self.radius) is not int
                or not 4 <= self.radius <= 64 or not isinstance(self.steps, tuple)):
            raise ValueError("빈 배경 정렬의 시점과 탐색 범위를 확인하세요.")
        for step in self.steps:
            if isinstance(step, str) and step in REASONS and step != "manual":
                continue
            if (not isinstance(step, tuple) or len(step) != 2
                    or not all(type(x) is int and abs(x) < self.radius for x in step)):
                raise ValueError("잘못된 빈 배경 정렬값입니다.")
        if not any(isinstance(step, tuple) for step in self.steps):
            raise ValueError("빈 배경을 정렬한 장이 없습니다. 주변 보간이나 다른 배경을 사용하세요.")
        if (not isinstance(self.omitted, tuple)
                or any(type(i) is not int or not self.start <= i < self.start + len(self.steps) for i in self.omitted)
                or any(a >= b for a, b in zip(self.omitted, self.omitted[1:]))):
            raise ValueError("직접 제외한 배경의 순번을 확인하세요.")

    @property
    def rejected(self):
        return (sum(isinstance(v, str) for v in self.steps)
                + sum(isinstance(self.steps[i-self.start], tuple) for i in self.omitted))

    def step(self, i):
        if type(i) is not int or not self.start <= i < self.start + len(self.steps):
            raise ValueError("빈 배경 정렬 범위를 벗어났습니다.")
        raw = self.steps[i - self.start]
        # A re-fit can also reject a previously vetoed sample. Keep both
        # decisions and never offer to restore an invalid displacement.
        if isinstance(raw, str):
            return raw
        pos = bisect_left(self.omitted, i)
        if pos < len(self.omitted) and self.omitted[pos] == i:
            return "manual"
        return raw

    def at(self, i):
        step = self.step(i)
        return None if isinstance(step, str) else step

    def toggle(self, i):
        step = self.step(i)
        if isinstance(step, str) and step != "manual":
            raise ValueError("자동 정렬이 보류된 장에는 배경을 복사할 수 없습니다.")
        return replace(self, omitted=tuple(sorted(set(self.omitted) ^ {i})))

    @classmethod
    def from_dict(cls, data):
        if not isinstance(data, dict) or not isinstance(data.get("steps"), (list, tuple)):
            raise ValueError("빈 배경 정렬 기록이 손상되었습니다.")
        if not isinstance(data.get("omitted", ()), (list, tuple)):
            raise ValueError("직접 제외한 배경 기록이 손상되었습니다.")
        return cls(**{**data, "omitted": tuple(data.get("omitted", ())),
                      "steps": tuple(tuple(s) if isinstance(s, (list, tuple)) else s for s in data["steps"])})


def _scores(rgb, plate, box, padding, protection, left, top=None, right=None, bottom=None):
    """Compare only surroundings visible at every displacement being tested."""
    top = left if top is None else top
    right = left if right is None else right
    bottom = top if bottom is None else bottom
    h, w = size = rgb.shape[:2]
    ys, xs = _region(box, size, max(left, top, right, bottom) + padding + 36)
    y0, y1 = max(top, ys.start), min(h - bottom, ys.stop)
    x0, x1 = max(left, xs.start), min(w - right, xs.stop)
    if y0 >= y1 or x0 >= x1:
        return None
    ring = np.ones((y1-y0, x1-x0), dtype=np.uint8)

    def exclude(region, margin):
        y, x = _region(region, size, margin)
        ring[max(0, y.start-y0):max(0, y.stop-y0), max(0, x.start-x0):max(0, x.stop-x0)] = 0

    exclude(box, padding + 2)
    if protection is not None:
        x, y, width, height = protection
        # A positive candidate shift samples from the right/bottom, so
        # expand the forbidden area in the opposite direction.
        exclude(Box(x-right, y-bottom, width+left+right, height+top+bottom), 0)
    if np.count_nonzero(ring) < 128:
        return None
    template = cv2.cvtColor(rgb[y0:y1, x0:x1], cv2.COLOR_RGB2GRAY)
    pixels = template[ring != 0]
    if pixels.std() < 5:
        return None
    region = cv2.cvtColor(plate[y0-top:y1+bottom, x0-left:x1+right], cv2.COLOR_RGB2GRAY)
    scores = cv2.matchTemplate(region, template, cv2.TM_CCOEFF_NORMED, mask=ring)
    scores[~np.isfinite(scores)] = -np.inf
    return scores, ring, (y0, y1, x0, x1)


def match_plate(rgb, plate, box: Box, *, padding=2, protection=None, radius=32):
    """Return (dx, dy), or a reason for rejecting the best local match.

    Exclude the subject, and exclude protected pixels both in the current
    frame and at every displacement in the plate's search area. Only visible
    surroundings can support a match. Never clamp a poor or unsafe match.
    """
    _check_frames(rgb, plate)
    if plate is None or type(radius) is not int or not 4 <= radius <= 64:
        raise ValueError("빈 배경과 4~64픽셀의 탐색 범위가 필요합니다.")
    if type(padding) is not int or padding < 0:
        raise ValueError("제거 여백을 확인하세요.")
    h, w = size = rgb.shape[:2]
    r = radius
    result = _scores(rgb, plate, box, padding, protection, r)
    if result is None:
        return "texture"
    scores, ring, (y0, y1, x0, x1) = result
    _, peak, _, (x, y) = cv2.minMaxLoc(scores)
    # A loose cutoff matched displaced copies of repeated patterns, even
    # when the true displacement was outside the search. Prefer a rejection.
    if not .88 <= peak <= 1.001:
        return "weak"
    dx, dy = x - r, y - r
    if max(abs(dx), abs(dy)) == r:
        return "boundary"
    scores[max(0, y-2):y+3, max(0, x-2):x+3] = -np.inf
    if peak - float(scores.max()) < .04:
        return "ambiguous"
    # Similar luminance can hide a large tint change. Check all three
    # channels in the same visible ring before copying any pixels.
    current = rgb[y0:y1, x0:x1][ring != 0]
    candidate = plate[y0+dy:y1+dy, x0+dx:x1+dx][ring != 0]
    delta = candidate.astype(np.int16) - current
    if np.max(np.abs(delta.mean(axis=0))) > 24 or np.mean(np.abs(delta)) > 35:
        return "weak"
    # Test the entire padded bounding rectangle, independent of the current
    # silhouette. A later change from ellipse to rectangle must also be safe.
    ys, xs = _region(box, size, padding)
    if xs.start + dx < 0 or xs.stop + dx > w or ys.start + dy < 0 or ys.stop + dy > h:
        return "outside"
    if protection:
        px, py, pw, ph = protection
        if xs.start+dx < px+pw and xs.stop+dx > px and ys.start+dy < py+ph and ys.stop+dy > py:
            return "protected"

    def other_peak(left, top, right, bottom):
        # Compare only distinct maxima on one common set of visible pixels.
        # A broad maximum may extend past the primary search limit.
        check = _scores(rgb, plate, box, padding, protection, left, top, right, bottom)
        if check is None:
            return None
        wide = check[0]
        x, y = left + dx, top + dy
        rivals = (wide >= max(.88, float(wide[y, x]) - .04)) & (wide == cv2.dilate(wide, None))
        rivals[top-r:top+r+1, left-r:left+r+1] = False
        rivals[max(0, y-2):y+3, max(0, x-2):x+3] = False
        # At an image boundary the wide comparison can shrink to a few
        # repetitive rows. Confirm isolated rivals on the larger support
        # shared by the primary window and that particular displacement.
        if np.count_nonzero(rivals) > 8:
            return True
        for row, col in zip(*np.nonzero(rivals)):
            u, v = int(col) - left, int(row) - top
            x0, y0 = max(r, -u), max(r, -v)
            pair = _scores(rgb, plate, box, padding, protection, x0, y0, max(r, u), max(r, v))
            if pair is None:
                return True
            comparison = pair[0]
            if comparison[y0+v, x0+u] >= max(.88, float(comparison[y0+dy, x0+dx]) - .04):
                return True
        return False

    # Only veto aliases. Never return a displacement beyond the chosen range.
    # Look for repeats across at least the full span of the largest supported
    # search (128 px), when there is room in the image.
    base = max(r, min(2*r, (min(h, w) - 20)//2))
    span = max(3*r, 128)
    rx, ry = max(base, min(span, w//3)), max(base, min(span, h//3))
    if max(rx, ry) > r:
        ambiguous = other_peak(rx, ry, rx, ry)
        if ambiguous is None:
            # Occlusion may leave no common pixels. Restrict two sides at a
            # time, keeping the primary search and one complete quadrant.
            quadrants = {(x, y, u, v) for x, u in ((rx, r), (r, rx))
                         for y, v in ((ry, r), (r, ry))}
            ambiguous = any(other_peak(*bounds) for bounds in sorted(quadrants))
        if ambiguous:
            return "ambiguous"
    return dx, dy
