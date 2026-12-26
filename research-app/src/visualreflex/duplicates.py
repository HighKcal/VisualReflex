"""Read-only duplicate discovery and explicit pair reviews in a project catalog.

A file identity, a run of frame signatures and a visual suggestion have
different meanings. Only an explicit review writes to duplicate_links.
"""
from __future__ import annotations

from bisect import bisect_left
from dataclasses import dataclass, replace
from itertools import combinations
from math import ceil, sqrt

import cv2
import numpy as np

from .media import Progress, Reader, quiet
from .project import Project, now


@dataclass(frozen=True, slots=True)
class Candidate:
    a: str
    b: str
    kind: str = "manual"  # file, frames, visual, manual
    samples: tuple[tuple[int, int], ...] = ()  # display ordinals, not a time calibration
    mirrored: bool = False
    score: float | None = None
    rms: float | None = None
    agreement: float | None = None
    decision: str | None = None
    note: str = ""
    updated: str | None = None

    @property
    def key(self):
        return _key(self.a, self.b)

    @property
    def locked(self):
        return self.kind == "file"


def _key(a, b):
    if not isinstance(a, str) or not isinstance(b, str) or not a or not b or a == b:
        raise ValueError("서로 다른 영상 두 편을 선택하세요.")
    return (a, b) if a < b else (b, a)


def _pair(db, a, b):
    a, b = _key(a, b)
    rows = db.execute("SELECT sha256 FROM assets WHERE id IN (?,?)", (a, b)).fetchall()
    if len(rows) != 2:
        raise ValueError("프로젝트에 없는 영상입니다.")
    link = db.execute("SELECT * FROM duplicate_links WHERE a=? AND b=?", (a, b)).fetchone()
    return _review(a, b, rows[0][0].lower() == rows[1][0].lower(), link)


def _review(a, b, exact, link):
    return Candidate(a, b, "file" if exact else "manual",
                     decision="together" if exact else link["decision"] if link else None,
                     note=link["note"] if link else "", updated=link["updated"] if link else None)


_UNCHECKED = object()


def save_decision(project: Project, a: str, b: str, decision: str | None, note: str = "",
                  *, expected_updated=_UNCHECKED) -> Candidate:
    """Persist one undirected edge. None removes the review including its note."""
    if decision not in (None, "together", "separate"):
        raise ValueError("확인 결과를 선택하세요.")
    if type(note) is not str or "\x00" in note or len(note) > 16384:
        raise ValueError("검수 메모를 확인하세요. 최대 16,384자입니다.")
    if decision is None and note.strip():
        raise ValueError("미결 상태에는 메모를 저장할 수 없습니다.")
    with project.db(True) as db:
        pair = _pair(db, a, b)
        if pair.locked and decision != "together":
            raise ValueError("등록한 파일의 SHA-256이 같습니다. 같은 묶음을 해제할 수 없습니다.")
        if expected_updated is not _UNCHECKED and expected_updated != pair.updated:
            raise ValueError("다른 화면에서 확인 결과가 바뀌었습니다. 목록을 다시 불러오세요.")
        if decision is None:
            db.execute("DELETE FROM duplicate_links WHERE a=? AND b=?", pair.key)
        else:
            db.execute("""
                INSERT INTO duplicate_links(a,b,decision,note,updated) VALUES(?,?,?,?,?)
                ON CONFLICT(a,b) DO UPDATE SET decision=excluded.decision,
                    note=excluded.note, updated=excluded.updated
            """, (*pair.key, decision, note, now()))
        return _pair(db, *pair.key)


def known_pairs(project: Project, *, cross_split=None) -> list[Candidate]:
    """List file identities and all saved reviews without opening the video files."""
    with project.db() as db:
        links = {(r["a"], r["b"]): r for r in db.execute("SELECT * FROM duplicate_links")}
        exact = {tuple(r) for r in db.execute("""
            SELECT a.id,b.id FROM assets a JOIN assets b ON a.sha256=b.sha256 COLLATE NOCASE AND a.id<b.id
        """)}
    pairs = exact | links.keys()
    if cross_split is not None:
        pairs = {(a, b) for a, b in pairs if a in cross_split and b in cross_split
                 and cross_split[a] != cross_split[b]}
    return [_review(a, b, (a, b) in exact, links.get((a, b)))
            for a, b in sorted(pairs, key=lambda p: (p not in exact, p))]


@dataclass(slots=True)
class _Clip:
    size: tuple[int, int]
    signatures: bytes
    varied: bool
    ordinals: tuple[int, ...]
    images: np.ndarray
    bounds: np.ndarray


class _MissingPreview(ValueError):
    """The original can still be inspected manually."""


def _decode(data):
    try:
        img = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR) if data else None
    except cv2.error as exc:
        raise _MissingPreview("저장 표본이 손상되었습니다. 원본을 확인하세요.") from exc
    if img is None:
        raise _MissingPreview("프로젝트의 미리보기 표본을 읽을 수 없습니다.")
    return img


def _clip(project, asset):
    index = project.index(asset)
    ordinals = tuple(sorted(index.thumbnails))
    if not ordinals:
        raise _MissingPreview(f"미리보기 표본이 없습니다. {project.asset(asset)['name']}")
    # Saved ranges add thumbnails beyond the normal scan budget.
    if len(ordinals) > 41:
        ordinals = tuple(ordinals[i] for i in np.linspace(0, len(ordinals) - 1, 41, dtype=int))
    images = np.stack([cv2.resize(_decode(index.thumbnails[n]), (24, 12), interpolation=cv2.INTER_AREA)
                       for n in ordinals])
    # Min/max of RGB block means is a lower bound on pairwise frame RMS.
    cells = images.reshape(len(images), 2, 6, 4, 6, 3).mean((2, 4), dtype=np.float32)
    bounds = np.stack((cells.min(0), cells.max(0)))
    varied = set()
    for code in index.signatures:
        varied.add(code)
        if len(varied) >= 4:
            break
    return _Clip((index.meta["width"], index.meta["height"]),
                 np.asarray(index.signatures, dtype="<u4").tobytes(), len(varied) >= 4,
                 ordinals, images, bounds)


def _run(pair, a, b):
    """Look for all decoded frames of a shorter clip inside the other, in order."""
    if a.size != b.size or not (a.varied and b.varied):
        return None
    swap = len(a.signatures) < len(b.signatures)
    long, short = (b, a) if swap else (a, b)
    start = long.signatures.find(short.signatures)
    while start >= 0 and start % 4:
        start = long.signatures.find(short.signatures, start + 1)
    if start < 0:
        return None
    offset, length = start // 4, len(short.signatures) // 4
    steps = np.linspace(0, length - 1, min(17, length), dtype=int).tolist()
    samples = tuple((i, i + offset) if swap else (i + offset, i) for i in steps)
    return replace(pair, kind="frames", samples=samples)


def _ordered(matches):
    """Longest strictly increasing chain of mutual nearest neighbours."""
    tails, ends, previous = [], [], []
    for i, (_, right) in enumerate(matches):
        k = bisect_left(tails, right)
        previous.append(ends[k - 1] if k else -1)
        if k == len(tails):
            tails.append(right)
            ends.append(i)
        else:
            ends[k], tails[k] = i, right
    chain = []
    j = ends[-1] if ends else -1
    while j != -1:
        chain.append(matches[j])
        j = previous[j]
    return chain[::-1]


_MAX_RMS = 14.


def _visual(pair, a, b, mirror):
    bounds = b.bounds[:, :, ::-1] if mirror else b.bounds
    gap = np.maximum(a.bounds[0] - bounds[1], bounds[0] - a.bounds[1])
    if np.mean(np.maximum(gap, 0) ** 2) > _MAX_RMS ** 2:
        return None
    p = a.images.reshape(len(a.images), -1).astype(np.float32)
    right = b.images[:, :, ::-1] if mirror else b.images
    q = right.reshape(len(right), -1).astype(np.float32)
    # Use a small distance matrix instead of a tensor of every pixel difference.
    d2 = np.sum(p * p, axis=1)[:, None] + np.sum(q * q, axis=1) - 2 * (p @ q.T)
    left, right = d2.argmin(1), d2.argmin(0)
    limit = _MAX_RMS ** 2 * p.shape[1]
    matches = [(i, int(j)) for i, j in enumerate(left) if right[j] == i and d2[i, j] <= limit]
    chain = _ordered(matches)
    if len(chain) < max(4, ceil(.20 * min(len(p), len(q)))):
        return None
    ia, ib = np.asarray(chain).T
    x, y = p[ia], q[ib]
    rms = float(np.sqrt(np.mean((x - y) ** 2)))
    # Centre each pixel over time to suppress a shared static background.
    x -= x.mean(0)
    y -= y.mean(0)
    energy = float(np.mean(x * x) + np.mean(y * y))
    if sqrt(energy / 2) < 2.5:
        return None
    agreement = min(1., 2 * float(np.mean(x * y)) / energy)
    if agreement < .70:
        return None
    score = 100 * (.55 * (1 - rms / 36) + .45 * agreement)
    samples = tuple((a.ordinals[i], b.ordinals[j]) for i, j in chain)
    return replace(pair, kind="visual", samples=samples, mirrored=mirror,
                   score=score, rms=rms, agreement=agreement)


def _compare(pair, a, b):
    exact_run = _run(pair, a, b)
    if exact_run:
        return exact_run
    options = (_visual(pair, a, b, mirror) for mirror in (False, True))
    return max((p for p in options if p), key=lambda p: p.score * len(p.samples), default=pair)


def _relative(project, pair):
    na, nb = (project.asset(key)["frames"] for key in (pair.a, pair.b))
    n = min(17, na, nb)
    return tuple(zip(np.linspace(0, na - 1, n, dtype=int).tolist(),
                     np.linspace(0, nb - 1, n, dtype=int).tolist()))


def compare_pair(project: Project, a: str, b: str, progress: Progress = quiet) -> Candidate:
    """Inspect any pair, including a pair below the automatic search thresholds."""
    with project.db() as db:
        pair = _pair(db, a, b)
    if not pair.locked:
        try:
            progress("두 영상 대조", 0, 2)
            left = _clip(project, pair.a)
            progress("두 영상 대조", 1, 2)
            pair = _compare(pair, left, _clip(project, pair.b))
        except _MissingPreview:
            # Keep the independent full-resolution and review controls available.
            pass
        progress("두 영상 대조", 2, 2)
    if a != pair.a:
        pair = replace(pair, a=a, b=b, samples=tuple((j, i) for i, j in pair.samples))
    return pair if pair.samples else replace(pair, samples=_relative(project, pair))


def find_duplicates(project: Project, progress: Progress = quiet, *, cross_split=None) -> list[Candidate]:
    """Search all indexed assets or only pairs across the requested input splits."""
    rows = project.rows("SELECT id,sha256 FROM assets ORDER BY id")
    if cross_split is not None:
        rows = [r for r in rows if r["id"] in cross_split]
        if len(set(cross_split.values())) < 2:
            return []
    progress("등록 지문 대조", 0, len(rows))
    known = {p.key: p for p in known_pairs(project, cross_split=cross_split)}
    if len({a["sha256"].lower() for a in rows}) <= 1:
        return list(known.values())
    clips = {}
    for i, row in enumerate(rows, 1):
        progress("미리보기와 프레임 지문", i - 1, len(rows))
        clips[row["id"]] = _clip(project, row["id"])
    total = len(rows) * (len(rows) - 1) // 2
    found = []
    for i, (a, b) in enumerate(combinations(clips, 2)):
        progress("시간순 표본 대조", i, total)
        if cross_split is not None and cross_split[a] == cross_split[b]:
            continue
        pair = known.get((a, b)) or Candidate(a, b)
        if not pair.locked:
            pair = _compare(pair, clips[a], clips[b])
        if pair.kind != "manual" or pair.decision:
            found.append(pair)
    progress("시간순 표본 대조", total, total)
    order = {"file": 0, "frames": 1, "visual": 2, "manual": 3}
    return sorted(found, key=lambda p: (order[p.kind], -(p.score or 0), p.key))


def sample_pairs(project: Project, pair: Candidate):
    return pair.samples or _relative(project, pair)


def preview(project: Project, asset: str, index: int) -> tuple[int, np.ndarray]:
    """Nearest cached JPEG and its actual ordinal. Never imply it is the requested frame."""
    rows = project.rows("SELECT ordinal,jpeg FROM previews WHERE asset=? "
                        "ORDER BY abs(ordinal-?),ordinal LIMIT 1", (asset, index))
    if not rows:
        raise ValueError("저장된 미리보기가 없습니다. 원본을 열어 확인하세요.")
    row = rows[0]
    return row["ordinal"], cv2.cvtColor(_decode(row["jpeg"]), cv2.COLOR_BGR2RGB)


def original_pair(project, pair, ordinals, progress=quiet):
    """Hash-check and decode only when requested, even if the preview exists."""
    images = []
    for key, n in zip((pair.a, pair.b), ordinals, strict=True):
        path = project.verify_file(key, progress)
        index = project.index(key)
        with Reader(path, index, cache_bytes=1) as reader:
            if index.meta["codec"] == "theora" or index.timeline.issues:
                for j in range(0, n, 32):
                    progress("지정한 프레임 확인", j, n + 1)
                    reader.frame(j)
            progress("지정한 프레임 확인", n, n + 1)
            images.append(reader.frame(n))
            progress("지정한 프레임 확인", n + 1, n + 1)
    return images
