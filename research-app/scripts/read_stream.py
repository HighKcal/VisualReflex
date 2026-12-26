"""Example single-frame consumer. Uses neither Studio projects nor private evidence."""
import argparse
from pathlib import Path

from visualreflex.stream_reader import SPLITS, replay


def begin():
    """Replace this function with a trusted consumer factory. One instance per video."""
    def consume(frame):
        if frame.ordinal == 0:
            print(f"첫 RGB 배열 {frame.rgb.shape}, {frame.rgb.dtype} · PTS {frame.pts_status}")

    return consume


def main():
    parser = argparse.ArgumentParser(description="분할 지문을 대조하고 한 장씩 순방향으로 읽습니다.")
    parser.add_argument("folder", type=Path, help="연속 입력 폴더")
    parser.add_argument("--split", choices=SPLITS, required=True)
    parser.add_argument("--sha256", required=True, help="내보낼 때 보관한 manifest_sha256")
    args = parser.parse_args()
    try:
        count = replay(args.folder, args.split, args.sha256, begin)
    except KeyboardInterrupt:
        parser.exit(130, "읽기를 중단했습니다.\n")
    except (OSError, ValueError, RecursionError) as exc:
        parser.exit(1, f"연속 입력을 읽지 못했습니다. {exc}\n")
    print(f"{args.split} 분할 {count}장 읽음")


if __name__ == "__main__":
    main()
