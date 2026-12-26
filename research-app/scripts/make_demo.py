"""Generate the local VisualReflex practice project from a checkout."""
import argparse
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from visualreflex.demo import create_demo


def main():
    parser = argparse.ArgumentParser(description="모의 영상과 자동 검수 예제가 담긴 새 프로젝트를 만듭니다.")
    parser.add_argument("target", type=Path, metavar="새폴더", help="기존 폴더 안에 만들 새 경로")
    args = parser.parse_args()
    try:
        project = create_demo(args.target)
    except KeyboardInterrupt:
        parser.exit(130, "모의 프로젝트 생성을 중단했습니다.\n")
    except (OSError, ValueError) as exc:
        parser.exit(1, f"모의 프로젝트를 만들지 못했습니다. {exc}\n")
    print(f"모의 연습 프로젝트를 만들었습니다. {project.root}")


if __name__ == "__main__":
    main()
