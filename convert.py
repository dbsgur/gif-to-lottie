"""GIF → Lottie 변환 CLI.

사용법: python convert.py animation.gif [-o result.json] [--width 300] [--colors 64] [--fps 15]
"""

import argparse
import sys

from gif2lottie import ConversionError, EMBED_FORMATS, convert_gif_to_lottie, default_output_path


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="GIF를 Lottie(JSON)로 변환합니다.")
    parser.add_argument("input", help="입력 GIF 파일 경로")
    parser.add_argument("-o", "--output", help="출력 Lottie JSON 경로 (기본: 입력파일명.json)")
    parser.add_argument("--width", type=int, help="가로 크기(px), 세로는 비율 유지")
    parser.add_argument("--colors", type=int, help="프레임당 색상 수 (2~256, 투명 영역이 있으면 투명색 1개 포함)")
    parser.add_argument("--fps", type=int, help="출력 FPS (1~60, 기본: 원본 속도)")
    parser.add_argument("--format", choices=EMBED_FORMATS, default="png",
                        help="임베드 이미지 형식 (기본: png, webp는 더 작지만 일부 플레이어 미지원)")
    parser.add_argument("-q", "--quiet", action="store_true", help="진행 메시지 숨김")
    args = parser.parse_args(argv)

    output = args.output or default_output_path(args.input)
    try:
        result = convert_gif_to_lottie(
            args.input, output,
            width=args.width, colors=args.colors, fps=args.fps,
            embed_format=args.format,
            progress=None if args.quiet else print,
        )
    except ConversionError as e:
        print(f"오류: {e}", file=sys.stderr)
        return 1
    except Exception as e:  # 예상 못한 오류도 traceback 대신 메시지로
        print(f"알 수 없는 오류: {e}", file=sys.stderr)
        return 1

    print(f"변환 완료! '{result.output_path}' 파일이 생성되었습니다.")
    print(result.summary())
    return 0  # 손상된 GIF 일부만 변환한 경우에도 성공(요약에 경고 표시)


if __name__ == "__main__":
    sys.exit(main())
