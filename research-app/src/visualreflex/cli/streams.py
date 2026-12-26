"""Continuous-input publication and verification use the same checks as Studio."""
from pathlib import Path

from .dataset_release import verification


def _export(ctx, args):
    from ..streams import export_stream

    version, out = ctx.version(args.version), ctx.output(args.out)
    with verification("stream_export_failed", "연속 입력 판본과 현재 사용권·승인·근거를 확인하세요."):
        result = export_stream(ctx.project, version, out, ctx.progress)
    return dict(out=out, files_valid=True, eligible=True, **result)


def _verify(ctx, args):
    from ..streams import verify_stream

    version, folder = ctx.version(args.version), Path(args.folder).expanduser().absolute()
    with verification("stream_invalid", "고정 판본과 원본, 연속 입력 폴더 전체와 보관한 기준 지문을 대조하세요."):
        result = verify_stream(ctx.project, version, folder, ctx.progress, expected=args.sha256)
    return dict(folder=folder, files_valid=True, eligible=True, pinned=args.sha256 is not None, **result)


def register(add):
    p = add("stream export", "원본 전체의 연속 RGB와 별도 검수 기록을 저장하고 검증", _export,
            mode="file", example="-p DIR stream export VERSION --out NEW.vrstream")
    p.add_argument("version", help="연속 입력 과제로 고정한 판본 ID 또는 이름")
    p.add_argument("--out", required=True, help="비공개 검수 자료를 포함할 새 출력 폴더")
    p = add("stream verify", "연속 입력의 전체 분할·원본·시각·검수 기록과 사용 자격 검사", _verify,
            example="-p DIR stream verify VERSION DIR.vrstream --sha256 PIN")
    p.add_argument("version", help="연속 입력 과제로 고정한 판본 ID 또는 이름")
    p.add_argument("folder", help="manifest.json이 있는 연속 입력 폴더")
    p.add_argument("--sha256", metavar="PIN", help="처음 내보낸 응답의 manifest_sha256")
