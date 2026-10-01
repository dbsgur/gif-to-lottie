import subprocess
import os
import argparse
import tempfile
import shutil
from PIL import Image

def convert_gif_to_lottie(input_gif_path, output_lottie_path, width=None, colors=None):
    """
    gifsicle로 GIF를 최적화(크기/색상 조정)한 후 Lottie로 변환합니다.
    """
    if not os.path.exists(input_gif_path):
        print(f"오류: 입력 파일 '{input_gif_path}'을(를) 찾을 수 없습니다.")
        return
    
    if not shutil.which("gifsicle"):
        print("오류: 'gifsicle'을 찾을 수 없습니다. (brew install gifsicle)")
        return

    temp_gif_path = None
    try:
        print("1/2: Gifsicle로 GIF 최적화 중...")
        with tempfile.NamedTemporaryFile(suffix=".gif", delete=False) as temp_f:
            temp_gif_path = temp_f.name

        gifsicle_command = ["gifsicle", "-O3", "-o", temp_gif_path, input_gif_path]
        
        # 사용자가 입력한 옵션 추가
        if width:
            gifsicle_command.extend(["--resize-width", str(width)])
        if colors:
            gifsicle_command.extend(["--colors", str(colors)])
        else:
            # 극단적으로 색상 수를 32색으로 제한하여 용량 감소
            gifsicle_command.extend(["--colors", "32"])
        
        # 기본적으로 크기도 줄여서 용량 감소
        if not width:
            gifsicle_command.extend(["--resize-width", "300"])

        subprocess.run(gifsicle_command, check=True, capture_output=True)

        print("2/2: Lottie로 변환 중...")
        lottie_command = [
            "lottie_convert.py", temp_gif_path, output_lottie_path,
            "--bmp-mode", "external",  # external 모드로 시도
            "--optimize", "2",  # 최대 최적화
            "--fps", "10",  # 더 낮은 프레임레이트
            "--bmp-n-colors", "16"  # 비트맵 색상 수 제한
        ]
        
        subprocess.run(lottie_command, check=True, capture_output=True, text=True, encoding='utf-8')
        
        # 파일 크기 비교 출력
        original_size = os.path.getsize(input_gif_path)
        lottie_size = os.path.getsize(output_lottie_path)
        print(f"변환 완료! '{output_lottie_path}' 파일이 생성되었습니다.")
        print(f"원본 GIF: {original_size:,} bytes")
        print(f"Lottie JSON: {lottie_size:,} bytes")
        if lottie_size < original_size:
            reduction = (1 - lottie_size / original_size) * 100
            print(f"용량 감소: {reduction:.1f}%")
        else:
            increase = (lottie_size / original_size - 1) * 100
            print(f"용량 증가: {increase:.1f}%")

    except subprocess.CalledProcessError as e:
        error_output = e.stderr or e.stdout or "알 수 없는 오류"
        print(f"변환 중 오류가 발생했습니다: {error_output}")
    except Exception as e:
        print(f"알 수 없는 오류가 발생했습니다: {e}")
    finally:
        if temp_gif_path and os.path.exists(temp_gif_path):
            os.remove(temp_gif_path)

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Optimize and convert GIF to Lottie.")
    parser.add_argument("input", help="Input GIF file path.")
    parser.add_argument("-o", "--output", help="Output Lottie file path.")
    parser.add_argument("--width", type=int, help="Resize width (optional).")
    parser.add_argument("--colors", type=int, help="Number of colors (e.g., 256, 128, 64) (optional).")
    
    args = parser.parse_args()
    
    output_file = args.output
    if not output_file:
        base, _ = os.path.splitext(args.input)
        output_file = base + ".json"

    convert_gif_to_lottie(args.input, output_file, args.width, args.colors) 