"""Forward projection of an assumed, constant-velocity sphere.

Nothing in this module estimates the camera, depth or a collision from video.
The silhouette's tangent bounds drive a 2-D texture transform, not a 3-D render.
"""
from __future__ import annotations

from dataclasses import astuple, dataclass
from math import dist, isfinite, sqrt

from .motion import Box
from .timing import Timeline


@dataclass(frozen=True)
class SphereProjection:
    # Principal point in edge coordinates. Camera X right, Y down, Z forward.
    fx: float
    fy: float
    cx: float
    cy: float
    radius: float
    x0: float
    y0: float
    z0: float
    x1: float
    y1: float
    z1: float
    seconds: float

    def __post_init__(self):
        if any(type(v) not in (float, int) or not isfinite(v) or abs(v) > 1e7 for v in astuple(self)):
            raise ValueError("가정값은 절댓값 1천만 이내의 유한한 숫자여야 합니다.")
        if min(self.fx, self.fy, self.radius, self.seconds) < 1e-6:
            raise ValueError("초점거리·반지름·소요 시간은 0보다 커야 합니다.")
        if min(self.z0, self.z1) <= self.radius:
            raise ValueError("공 전체가 카메라 앞에 있도록 양 끝의 Z를 반지름보다 크게 하세요.")

    @property
    def speed(self) -> float:
        return dist((self.x0, self.y0, self.z0), (self.x1, self.y1, self.z1)) / self.seconds

    def box(self, u: float) -> Box:
        if not 0 <= u <= 1:
            raise ValueError("실험 구간 밖으로 외삽하지 않습니다.")
        x = self.x0 + u * (self.x1 - self.x0)
        y = self.y0 + u * (self.y1 - self.y0)
        z = self.z0 + u * (self.z1 - self.z0)
        r = self.radius
        d = (z - r) * (z + r)
        # At a silhouette edge, the plane X - mZ = 0 (or Y - mZ = 0)
        # is tangent: (x - mz)^2 = r^2 (1 + m^2). Solve for both slopes.
        def extent(s, focal_length, centre):
            mid = centre + focal_length * s * z / d
            half = focal_length * r * sqrt(s * s + d) / d
            if abs(mid) + half > 1e6 or half < .005:
                raise ValueError("투영 영역이 지나치게 작거나 큽니다. 가정값을 확인하세요.")
            return mid - half, 2 * half

        left, w = extent(x, self.fx, self.cx)
        top, h = extent(y, self.fy, self.cy)
        return Box(left, top, w, h)

    def track(self, t: Timeline, start: int, stop: int) -> dict[int, Box]:
        t.check(start, stop)
        if stop - start < 2:
            raise ValueError("투영에는 두 장 이상이 필요합니다.")
        if stop - start > 5000:
            raise ValueError("장마다 키를 만드는 투영은 5,000장 이내의 구간을 선택하세요.")
        t0 = t.times[start]
        span = t.times[stop - 1] - t0
        return {i: self.box(float((t.times[i] - t0) / span)) for i in range(start, stop)}
