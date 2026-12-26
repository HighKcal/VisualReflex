"""Deterministic RGB8 operations in display coordinates, independent of video I/O."""
from __future__ import annotations

from dataclasses import asdict, dataclass
import math

import cv2
import numpy as np


# Name, parameter and editable range (min, max, default, step, decimals).
# The single-condition editor and batch entry use the same precision.
COLOR_FIELDS = (
    ("밝기", "brightness", (-255, 255, 0, 5, 2)),
    ("대비", "contrast", (0, 5, 1, .1, 3)),
    ("감마", "gamma", (.05, 10, 1, .05, 2)),
    ("채도", "saturation", (0, 5, 1, .1, 2)),
    ("색조 (°)", "hue", (-180, 180, 0, 2, 2)),
    ("흐림 σ (px)", "blur", (0, 50, 0, .25, 2)),
    ("잡음 σ", "noise", (0, 255, 0, 1, 2)),
)


@dataclass(frozen=True, slots=True)
class Look:
    """Crop → mirror → resize → colour → blur → noise → cover.

    Geometry is in pixels, with continuous half-open box edges. Brightness
    and noise sigma use an 8-bit code scale. Noise is per output sample.
    """
    crop: tuple[int, int, int, int] | None = None
    mirror: bool = False
    size: tuple[int, int] | None = None
    brightness: float = 0
    contrast: float = 1
    gamma: float = 1
    saturation: float = 1
    hue: float = 0
    blur: float = 0
    noise: float = 0
    fixed_noise: bool = False
    seed: int = 0
    cover: tuple[int, int, int, int] | None = None

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, params: dict) -> Look:
        obj = dict(params)
        for field in ("crop", "size", "cover"):
            if obj.get(field) is not None:
                obj[field] = tuple(obj[field])
        return cls(**obj)

    def resolve(self, width: int, height: int) -> Geometry:
        for _, field, bounds in COLOR_FIELDS:
            low, high = bounds[:2]
            value = getattr(self, field)
            if type(value) not in (int, float) or not math.isfinite(value) or not low <= value <= high:
                raise ValueError(f"{field} 값은 {low}~{high} 범위여야 합니다.")
        if type(self.seed) is not int or not 0 <= self.seed < 2**63:
            raise ValueError("시드는 0 이상의 63비트 정수여야 합니다.")
        if type(self.mirror) is not bool or type(self.fixed_noise) is not bool:
            raise ValueError("반전·고정 잡음의 값이 잘못되었습니다.")
        x, y, w, h = _region(self.crop, width, height)
        out_w, out_h = self.size if self.size is not None else (w, h)
        if (type(out_w) is not int or type(out_h) is not int or
                not 1 <= out_w <= 16384 or not 1 <= out_h <= 16384 or out_w * out_h > 40_000_000):
            raise ValueError("출력 크기가 잘못되었거나 처리 한도(40 MP)를 초과합니다.")
        _region(self.cover, out_w, out_h)
        return Geometry(x, y, w, h, self.mirror, out_w, out_h)


def _region(box, width, height):
    if box is None:
        return 0, 0, width, height
    if len(box) != 4 or any(type(v) is not int for v in box):
        raise ValueError("영역은 x, y, 너비, 높이 정수 네 개로 지정하세요.")
    x, y, w, h = box
    if w <= 0 or h <= 0 or x < 0 or y < 0 or x + w > width or y + h > height:
        raise ValueError(f"영역이 {width} × {height} 화면을 벗어납니다.")
    return x, y, w, h


@dataclass(frozen=True, slots=True)
class Geometry:
    x: int
    y: int
    w: int
    h: int
    mirror: bool
    width: int
    height: int

    def edge(self, x: float, y: float) -> tuple[float, float]:
        left = x - self.x
        if self.mirror:
            left = self.w - left
        return left * self.width / self.w, (y - self.y) * self.height / self.h

    def pixel(self, x: float, y: float) -> tuple[float, float]:
        """Integer pixel centres are distinct from continuous box edges."""
        u, v = self.edge(x + .5, y + .5)
        return u - .5, v - .5

    def bounds(self, x: float, y: float, w: float, h: float) -> tuple[float, ...] | None:
        """Clipped output edges. Keep coincident edges equal at fractional scales."""
        a, b = self.edge(x, y)
        c, d = self.edge(x + w, y + h)
        x0, x1 = max(0, min(a, c)), min(self.width, max(a, c))
        y0, y1 = max(0, b), min(self.height, d)
        if x0 >= x1 or y0 >= y1:
            return None
        return x0, y0, x1, y1

    def box(self, x: float, y: float, w: float, h: float) -> tuple[float, ...] | None:
        edges = self.bounds(x, y, w, h)
        if edges is None:
            return None
        x0, y0, x1, y1 = edges
        return x0, y0, x1 - x0, y1 - y0


def _uint8(values):
    return np.clip(np.rint(values), 0, 255).astype(np.uint8)


class Filter:
    """Compile once per clip. Applying a frame never writes into the input."""

    def __init__(self, look: Look, width: int, height: int):
        self.look = look
        self.source_shape = height, width, 3
        self.geometry = look.resolve(width, height)
        self.lut = None
        if (look.brightness, look.contrast, look.gamma) != (0, 1, 1):
            values = np.arange(256, dtype=np.float32)
            values = (values - 127.5) * look.contrast + 127.5 + look.brightness
            self.lut = _uint8(255 * (np.clip(values, 0, 255) / 255) ** (1 / look.gamma))

    def __call__(self, rgb: np.ndarray, ordinal: int) -> np.ndarray:
        if rgb.dtype != np.uint8 or rgb.shape != self.source_shape:
            raise ValueError("영상 크기 또는 RGB8 형식이 일치하지 않습니다.")
        g = self.geometry
        look = self.look
        out = rgb[g.y:g.y + g.h, g.x:g.x + g.w]
        if g.mirror:
            out = cv2.flip(out, 1)
        if (g.w, g.h) != (g.width, g.height):
            method = cv2.INTER_AREA if g.width <= g.w and g.height <= g.h else cv2.INTER_CUBIC
            out = cv2.resize(out, (g.width, g.height), interpolation=method)
        if self.lut is not None:
            out = cv2.LUT(out, self.lut)
        if look.saturation != 1 or look.hue:
            hsv = cv2.cvtColor(out, cv2.COLOR_RGB2HSV)
            if look.saturation != 1:
                hsv[:, :, 1] = _uint8(hsv[:, :, 1].astype(np.float32) * look.saturation)
            if look.hue:
                hsv[:, :, 0] = (hsv[:, :, 0].astype(np.int16) + round(look.hue / 2)) % 180
            out = cv2.cvtColor(hsv, cv2.COLOR_HSV2RGB)
        if look.blur:
            out = cv2.GaussianBlur(out, (0, 0), sigmaX=look.blur)
        if look.noise:
            rng = np.random.Generator(np.random.PCG64([look.seed, 0 if look.fixed_noise else ordinal]))
            pixels = rng.standard_normal(out.shape, dtype=np.float32)
            pixels *= look.noise
            pixels += out
            out = _uint8(pixels)
        if look.cover is not None:
            x, y, w, h = look.cover
            if np.shares_memory(rgb, out):
                out = out.copy()
            out[y:y+h, x:x+w] = 0
        return np.ascontiguousarray(out)


def measurements(rgb: np.ndarray) -> dict:
    """Display-domain diagnostics. No inference of exposure or physical range."""
    gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
    hist = np.bincount(gray.ravel(), minlength=256)
    n = int(gray.size)
    return {
        "luma_mean": float(gray.mean()),
        "luma_std": float(gray.std()),
        "black": int(hist[0]) / n,
        "white": int(hist[-1]) / n,
        "histogram": hist.tolist(),
    }
