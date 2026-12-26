"""Generate an Ubuntu desktop entry inside this checkout. No desktop settings are modified."""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def entry(root):
    executable = root / "scripts/studio"
    icon = root / "research-app/src/visualreflex/ui/icons/studio.svg"
    if not executable.is_file() or not icon.is_file():
        raise FileNotFoundError("Studio의 실행 파일과 아이콘을 확인하세요.")
    if not str(root).isprintable():
        raise ValueError("경로에 줄바꿈이나 제어 문자를 사용할 수 없습니다.")
    # Desktop entries apply string unescaping before parsing the quoted Exec argument.
    quoted = "".join(("\\" if c in '\\"$`' else "") + c for c in str(executable))
    quoted = quoted.replace("\\", "\\\\").replace("%", "%%")
    return "\n".join((
        "[Desktop Entry]",
        "Type=Application",
        "Name=VisualReflex Studio",
        "Comment=Local video analysis and research datasets",
        "Comment[ko]=촬영 영상 분석과 연구 데이터셋 제작",
        f'Exec="{quoted}"',
        "Icon=" + str(icon).replace("\\", "\\\\"),
        "Terminal=false",
        "Categories=AudioVideo;Video;",
        "StartupNotify=false",
        "",
    ))


def main():
    target = ROOT / "artifacts/VisualReflex-Studio.desktop"
    content = entry(ROOT)
    target.parent.mkdir(exist_ok=True)
    if target.is_symlink():
        raise ValueError("바로가기 경로에 다른 연결이 있습니다.")
    if not target.exists():
        with target.open("x", encoding="utf-8") as out:
            out.write(content)
    elif target.read_text(encoding="utf-8") != content:
        raise FileExistsError("이전 바로가기와 내용이 다릅니다. 이전 파일을 옮긴 뒤 다시 만드세요.")
    target.chmod(0o755)
    print(target)


if __name__ == "__main__":
    main()
