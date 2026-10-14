"""GIF → Lottie 변환 CLI.

사용법:
  python convert.py animation.gif [-o result.json] [--width 300] [--colors 64] [--fps 15]
  python convert.py a.gif b.gif gifs/ -o out/ --dotlottie     # 여러 파일/폴더 한 번에
"""

import argparse
import os
import sys

from gif2lottie import (
    EMBED_FORMATS, ConversionError, container_for_path, convert_gif_to_lottie, default_output_path,
)


def collect_inputs(paths):
    """입력 경로 목록을 GIF 파일 목록으로 펼친다(폴더는 바로 아래의 .gif 파일들, 이름순)."""
    files = []
    for path in paths:
        if os.path.isdir(path):
            found = sorted(os.path.join(path, f) for f in os.listdir(path)
                           if f.lower().endswith(".gif") and os.path.isfile(os.path.join(path, f)))
            if not found:
                print(f"경고: 폴더에 GIF 파일이 없습니다: {path}", file=sys.stderr)
            files.extend(found)
        else:
            files.append(path)
    seen = set()
    unique = []
    for f in files:  # 같은 파일을 두 번 지정한 경우 한 번만
        key = os.path.realpath(f)
        if key not in seen:
            seen.add(key)
            unique.append(f)
    return unique


def plan_outputs(inputs, output, container):
    """[(입력, 출력)] 목록. output은 파일 경로(입력 1개일 때) 또는 폴더."""
    if output and (len(inputs) > 1 or os.path.isdir(output) or output.endswith(os.sep)):
        if not os.path.isdir(output):
            raise ConversionError(f"여러 파일을 변환할 때 -o는 이미 있는 폴더여야 합니다: {output}")
        jobs = [(f, os.path.join(output, os.path.basename(default_output_path(f, container))))
                for f in inputs]
    elif output:
        jobs = [(inputs[0], output)]
    else:
        jobs = [(f, default_output_path(f, container)) for f in inputs]
    targets = {}
    for src, dst in jobs:
        # macOS 기본 디스크는 대소문자를 구분하지 않으므로 Cat.json과 cat.json은 같은 파일이다.
        key = os.path.normcase(os.path.abspath(dst)).casefold()
        if key in targets:
            raise ConversionError(
                f"출력 파일 이름이 겹칩니다: {targets[key]} 와 {src} → {dst}")
        targets[key] = src
    return jobs


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="GIF를 Lottie(JSON) 또는 dotLottie(.lottie)로 변환합니다.")
    parser.add_argument("inputs", nargs="+", metavar="input",
                        help="입력 GIF 파일 또는 GIF가 든 폴더 (여러 개 가능)")
    parser.add_argument("-o", "--output",
                        help="출력 파일 경로(입력 1개) 또는 출력 폴더 (기본: 입력 파일 옆)")
    parser.add_argument("--width", type=int, help="가로 크기(px), 세로는 비율 유지")
    parser.add_argument("--colors", type=int, help="프레임당 색상 수 (2~256, 투명 영역이 있으면 투명색 1개 포함)")
    parser.add_argument("--fps", type=int, help="출력 FPS (1~60, 기본: 원본 속도)")
    parser.add_argument("--format", choices=EMBED_FORMATS, default="png",
                        help="임베드 이미지 형식 (기본: png, webp는 더 작지만 일부 플레이어 미지원)")
    parser.add_argument("--dotlottie", action="store_true",
                        help="dotLottie(.lottie)로 저장 (-o 파일 확장자가 .lottie여도 자동 적용)")
    parser.add_argument("--no-delta", action="store_true",
                        help="모든 프레임을 전체 화면 이미지로 저장 (용량 증가, 디버깅/호환용)")
    parser.add_argument("--preview", action="store_true",
                        help="변환 후 브라우저에서 원본과 결과를 나란히 재생")
    parser.add_argument("-q", "--quiet", action="store_true", help="진행 메시지 숨김")
    args = parser.parse_args(argv)

    output_is_lottie_file = bool(args.output) and not os.path.isdir(args.output) \
        and container_for_path(args.output) == "lottie"
    if args.dotlottie or output_is_lottie_file:
        container = "lottie"
    else:
        container = "json"
    try:
        inputs = collect_inputs(args.inputs)
        if not inputs:
            raise ConversionError("변환할 GIF 파일이 없습니다.")
        jobs = plan_outputs(inputs, args.output, container)
    except ConversionError as e:
        print(f"오류: {e}", file=sys.stderr)
        return 1

    batch = len(jobs) > 1
    failures = []
    results = []
    for n, (src, dst) in enumerate(jobs, start=1):
        prefix = f"[{n}/{len(jobs)}] " if batch else ""
        if batch and not args.quiet:
            print(f"{prefix}{src}")
        try:
            result = convert_gif_to_lottie(
                src, dst, width=args.width, colors=args.colors, fps=args.fps,
                embed_format=args.format, container=container, delta=not args.no_delta,
                progress=None if args.quiet else (lambda m: print(f"  {m}" if batch else m)),
            )
        except KeyboardInterrupt:
            print("\n중단되었습니다.", file=sys.stderr)
            return 130
        except ConversionError as e:
            print(f"{prefix}오류: {e}", file=sys.stderr)
            failures.append(src)
            continue
        except Exception as e:  # 예상 못한 오류도 traceback 대신 메시지로
            print(f"{prefix}알 수 없는 오류: {e}", file=sys.stderr)
            failures.append(src)
            continue
        results.append((src, result))
        print(f"{prefix}변환 완료! '{result.output_path}' 파일이 생성되었습니다.")
        if not batch or not args.quiet:
            print(result.summary())

    if batch:
        total_in = sum(r.input_size for _, r in results)
        total_out = sum(r.output_size for _, r in results)
        print(f"\n{len(jobs)}개 중 {len(results)}개 성공"
              + (f", {len(failures)}개 실패: {', '.join(failures)}" if failures else "")
              + (f" · 합계 {total_in:,} → {total_out:,} bytes" if results else ""))

    if args.preview and results:
        from preview import open_preview
        if batch:
            print("미리보기는 첫 번째 결과만 엽니다.")
        src, result = results[0]
        print(f"미리보기: {open_preview(result.output_path, src)}")
    # 손상된 GIF 일부만 변환한 경우에도 성공(요약에 경고 표시). 실패한 파일이 있으면 1.
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
