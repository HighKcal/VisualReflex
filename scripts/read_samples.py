"""Read one split of an existing VisualReflex research export."""
import argparse
from collections import defaultdict
from hashlib import sha256
from pathlib import Path
import sqlite3
import sys

import cv2
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from visualreflex.audit import require
from visualreflex.dataset import digest
from visualreflex.exchange import _file, event_rows, verify_research
from visualreflex.media import file_identity
from visualreflex.project import Project
from visualreflex.releases import parse_json, review_export, snapshot
from visualreflex.split import SPLITS


class Samples:
    """One verified split, with approved event rows indexed separately by asset."""

    def __init__(self, project: Project, folder: Path, split: str):
        require(split in SPLITS, "train, val, test 중 한 분할을 지정하세요.")
        self.folder = Path(folder).expanduser().absolute()
        require(self.folder.is_dir() and not self.folder.is_symlink(), "연구용 출력 폴더를 지정하세요.")
        self.split = split
        descriptor = _file(self.folder, "dataset.json")
        self._ledger = _file(self.folder, "frames.jsonl")
        descriptor_stamp = file_identity(descriptor)
        self._ledger_stamp = file_identity(self._ledger)
        manifest = parse_json(descriptor.read_text(encoding="utf-8"))
        require(isinstance(manifest, dict), "dataset.json 형식이 잘못되었습니다.")
        self._project = project
        self.version = manifest.get("version")
        self._digest = manifest.get("snapshot_sha256")
        self._checked = None
        self.verified = verify_research(project, self.version, self.folder)
        require(file_identity(descriptor) == descriptor_stamp, "검증 중 dataset.json이 변경됐습니다.")
        self._check_ledger()
        value = self._recheck(force=True)
        self._events = defaultdict(list)
        for row in event_rows(value):
            if row["split"] == split:
                self._events[row["asset"]].append(row)

    def _recheck(self, *, force=False):
        # Don't hold a SQLite transaction between samples. A concurrent change
        # must be visible before handing out another frame or approved label.
        stamp = self._project.catalog_stamp()
        if not force and self._checked == stamp:
            return
        value = snapshot(self._project, self.version)
        require(digest(value) == self._digest, "프로젝트의 고정 판본 지문과 다릅니다.")
        _, problems = review_export(self._project, value)
        require(not problems, "\n".join(problems))
        require(self._project.catalog_stamp() == stamp, "사용 조건을 확인하는 중 프로젝트가 바뀌었습니다. 다시 읽으세요.")
        self._checked = stamp
        return value

    def _check_ledger(self):
        require(not self._ledger.is_symlink() and file_identity(self._ledger) == self._ledger_stamp,
                "검증 후 frames.jsonl이 변경됐습니다.")

    def frames(self):
        """Yield (uint8 RGB array, frame metadata) in each asset's display order."""
        self._recheck(force=True)
        self._check_ledger()
        with self._ledger.open(encoding="utf-8") as handle:
            for line in handle:
                self._check_ledger()
                frame = parse_json(line)
                if frame["split"] != self.split:
                    continue
                raw = _file(self.folder, frame["file_name"]).read_bytes()
                require(sha256(raw).hexdigest() == frame["sha256"], "검증 후 PNG가 변경됐습니다.")
                bgr = cv2.imdecode(np.frombuffer(raw, np.uint8), cv2.IMREAD_UNCHANGED)
                require(bgr is not None, "연구용 PNG를 해독할 수 없습니다.")
                rgb = cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB)
                self._check_ledger()
                self._recheck()
                yield rgb, frame
        self._check_ledger()
        self._recheck()

    def labels_for(self, asset: str, ordinal: int):
        """Return every approved event whose half-open interval covers the frame."""
        self._recheck()
        return tuple(row for row in self._events.get(asset, ())
                     if row["data"]["start"] <= ordinal < row["data"]["stop"])


def main():
    parser = argparse.ArgumentParser(description="기존 연구용 출력을 검증하고 선택한 분할의 RGB 프레임을 읽습니다.")
    parser.add_argument("project", type=Path, metavar="프로젝트")
    parser.add_argument("folder", type=Path, metavar="연구용폴더")
    parser.add_argument("--split", required=True, choices=SPLITS)
    args = parser.parse_args()
    try:
        samples = Samples(Project(args.project, read_only=True), args.folder, args.split)
        count = 0
        for count, (rgb, _) in enumerate(samples.frames(), 1):
            if count == 1:
                print(f"첫 RGB 배열 {rgb.shape}, {rgb.dtype}")
    except KeyboardInterrupt:
        parser.exit(130, "읽기를 중단했습니다.\n")
    except (OSError, ValueError, sqlite3.Error, cv2.error) as exc:
        parser.exit(1, f"연구용 입력을 읽지 못했습니다. {exc}\n")
    checked = samples.verified
    print(f"판본 {samples.version} · 전체 {checked['frames']}장과 승인 라벨 {checked['labels']}건 검증")
    print(f"{args.split} 분할 {count}장 읽음")


if __name__ == "__main__":
    main()
