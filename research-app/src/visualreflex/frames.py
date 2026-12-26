"""Unlabelled observation frames. Never recover a path from external metadata."""
from __future__ import annotations

from hashlib import sha256
import json
from pathlib import Path

import cv2
import numpy as np

from .audit import identifier, require, same, verify_lineage
from .exchange import _ledger_hash, _live_proofs
from .labels import _Context
from .media import Reader, check_files, file_hash, file_identity, quiet
from .project import IntegrityError, Project, dumps, new_folder
from .releases import parse_json

FORMAT = "visualreflex.frames/1"


def filename(n):
    return f"frame-{n+1:08}.png"


class _Selection:
    def __init__(self, project, asset, start, stop, progress, stamps):
        self.index = index = project.index(asset)
        t, meta = index.timeline, index.meta
        require(type(start) is int and type(stop) is int, "추출 구간이 정수가 아닙니다.")
        t.check(start, stop)
        self.path = project.verify_file(asset, progress, file_stamps=stamps)
        info = project.asset(asset)
        recipe = json.loads(info["recipe"] or "{}")
        self.inferred = bool(recipe.get("estimated_time"))
        try:
            self.mapping = verify_lineage(project, asset, progress, index=index)
        except (ValueError, TypeError, KeyError, IndexError) as error:
            raise IntegrityError(f"프레임 계보를 확인하세요. {error}") from error
        with project.db() as db:
            ctx = _Context(db)
            if self.mapping is not None:
                ctx.maps[asset] = self.mapping
            lineage = _live_proofs(ctx, edits_only=True)(asset, None)
            invalid = asset in ctx.detached or recipe.get("physical_truth") == "invalid"
        self.header = dict(
            format=FORMAT, usage="observation_only", asset=asset, source_sha256=info["sha256"],
            stream=meta["stream"], width=meta["width"], height=meta["height"], sar=meta["sar"],
            turns=meta["turns"], mirror=meta["mirror"], time_base=str(t.base), start=start, stop=stop,
            timeline_sha256=_ledger_hash(index.records(), meta), lineage_sha256=lineage,
            edit_kind=info["kind"], parents=recipe.get("parents", {}),
            physical_truth="invalid" if invalid else recipe.get("physical_truth", "not_assessed"),
            future_dependency=invalid or bool(recipe.get("future_dependency")))

    def describe(self, n, checksum):
        t = self.index.timeline
        source, obj = self.mapping[n] if self.mapping else (None, None)
        return dict(ordinal=n, pts=t.stamps[n].pts, duration_ticks=t.stamps[n].duration,
                    file=filename(n), elapsed=str(t.times[n]), sha256=checksum,
                    display_duration_s=str(t.boundary(n+1) - t.times[n]),
                    estimated_time=self.inferred or t.estimated(n),
                    source_parent_ordinal=source, object_parent_ordinal=obj)


def extract(project: Project, asset: str, start: int, stop: int, folder: Path, progress=quiet) -> list[Path]:
    """Create a new PNG directory with a frame-to-PTS manifest and no overlays."""
    stamps, rows = {}, []
    selection = _Selection(project, asset, start, stop, progress, stamps)
    folder = Path(folder).expanduser()
    with new_folder(folder) as output:
        with Reader(selection.path, selection.index) as reader:
            for n in range(start, stop):
                progress("프레임 추출", n - start + 1, stop - start)
                rgb = reader.frame(n)
                ok, data = cv2.imencode(".png", cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR))
                require(ok, "PNG를 만들 수 없습니다.")
                target = output / filename(n)
                with target.open("xb") as out:
                    out.write(data)
                stamps[target] = file_identity(target)
                checksum = sha256(data).hexdigest()
                require(file_hash(target) == checksum, f"{n+1}번 PNG가 추출한 결과와 다릅니다.")
                rows.append(selection.describe(n, checksum))
        manifest = output / "frames.json"
        with manifest.open("x", encoding="utf-8") as out:
            out.write(dumps({**selection.header, "frames": rows}) + "\n")
        stamps[manifest] = file_identity(manifest)
        progress("추출 확인", len(rows), len(rows))
        check_files(stamps)
        require(sum(1 for _ in output.iterdir()) == len(rows) + 1, "추출 폴더에 알 수 없는 파일이 있습니다.")
    return [folder / row["file"] for row in rows]


def verify_extraction(project: Project, asset: str, manifest: Path, progress=quiet, *, file_stamps=None):
    """Compare every PNG against its actual video, independent of stored PNG checksums."""
    manifest = Path(manifest).expanduser().absolute()
    root = manifest.parent
    require(manifest.name == "frames.json" and not root.is_symlink()
            and not manifest.is_symlink() and manifest.is_file(), "추출한 폴더의 frames.json을 선택하세요.")
    stamps = file_stamps if file_stamps is not None else {}
    # Keep the directory membership stable until a caller finishes saving drafts.
    stamps[root] = file_identity(root)
    stamps[manifest] = file_identity(manifest)
    raw = manifest.read_bytes()
    data = parse_json(raw.decode("utf-8"))
    require(isinstance(data, dict) and data.get("format") == FORMAT,
            "출처를 확인할 수 없는 추출 목록입니다. 현재 앱에서 다시 추출하세요.")
    old = identifier(data.get("asset"))
    if old != asset:
        require(not project.rows("SELECT id FROM assets WHERE id=?", (old,)),
                "이 프로젝트의 다른 영상에서 추출한 장입니다.")
    start, stop = data.get("start"), data.get("stop")
    selection = _Selection(project, asset, start, stop, progress, stamps)
    rows = data.pop("frames", None)
    require(same(data, {**selection.header, "asset": old}),
            "추출한 영상의 내용·스트림·시각·편집 계보가 현재 영상과 다릅니다.")
    require(isinstance(rows, list) and len(rows) == stop-start, "추출 목록의 장수가 다릅니다.")
    with Reader(selection.path, selection.index) as reader:
        for n, row in enumerate(rows, start):
            progress("추출 PNG와 영상 대조", n-start+1, stop-start)
            path = root / filename(n)
            require(path.is_file() and not path.is_symlink(), f"추출 PNG를 확인하세요. {path.name}")
            stamps[path] = file_identity(path)
            png = path.read_bytes()
            require(png.startswith(b"\x89PNG\r\n\x1a\n") and same(row, selection.describe(n, sha256(png).hexdigest())),
                    f"{n+1}번 장의 PNG 지문·순번·시각 또는 입력 대응이 다릅니다.")
            bgr = cv2.imdecode(np.frombuffer(png, np.uint8), cv2.IMREAD_UNCHANGED)
            require(bgr is not None and bgr.dtype == np.uint8 and bgr.ndim == 3 and bgr.shape[2] == 3
                    and np.array_equal(bgr[:, :, ::-1], reader.frame(n)), f"{n+1}번 PNG의 RGB 화소가 영상과 다릅니다.")
    require(sum(1 for _ in root.glob("frame-*.png")) == len(rows), "목록 밖의 프레임 PNG가 있습니다.")
    check_files(stamps)
    return dict(start=start, stop=stop, count=len(rows), manifest_sha256=sha256(raw).hexdigest(),
                physical_truth=data["physical_truth"])
