import tkinter as tk
from tkinter import filedialog, messagebox
import subprocess
import os
import threading
import sys
from PIL import Image
import tempfile
import shutil

def get_lottie_convert_path():
    """가상 환경 내의 lottie_convert.py 경로를 찾습니다."""
    # py2app으로 빌드된 앱 내부에서는 Python 실행 파일과 같은 디렉토리에 스크립트가 위치할 수 있습니다.
    if hasattr(sys, 'frozen'):
        # 앱으로 실행될 때
        base_path = os.path.dirname(sys.executable)
        lottie_path = os.path.join(base_path, 'lottie_convert.py')
        if os.path.exists(lottie_path):
            return lottie_path
    
    # 일반적인 가상환경 (venv/bin/lottie_convert.py)
    # 현재 스크립트의 위치를 기준으로 가상환경 경로를 추정
    script_dir = os.path.dirname(os.path.abspath(__file__))
    venv_path = os.path.join(script_dir, 'venv', 'bin', 'lottie_convert.py')
    if os.path.exists(venv_path):
        return venv_path
        
    # PATH에서 직접 찾기
    return "lottie_convert.py"


def run_conversion_in_thread(input_path, status_label, convert_button, width, colors, fps):
    """
    gifsicle로 GIF를 최적화(크기/색상/FPS 조정)한 후 변환합니다.
    """
    if not shutil.which("gifsicle"):
        status_label.config(text="오류 발생")
        messagebox.showerror("오류", "'gifsicle'을 찾을 수 없습니다.\nHomebrew를 통해 설치해주세요: brew install gifsicle")
        return
        
    temp_gif_path = None
    output_path = os.path.splitext(input_path)[0] + ".json"

    try:
        # --- 1단계: Gifsicle 최적화 ---
        status_label.config(text="1/2: Gifsicle로 GIF 최적화 중...")
        convert_button.config(state="disabled")
        
        with tempfile.NamedTemporaryFile(suffix=".gif", delete=False) as temp_f:
            temp_gif_path = temp_f.name

        gifsicle_command = ["gifsicle", "-O3", "-o", temp_gif_path, input_path]
        
        if width:
            gifsicle_command.extend(["--resize-width", str(width)])
        if colors:
            gifsicle_command.extend(["--colors", str(colors)])
        else:
            # 기본적으로 색상 수를 128로 제한하여 용량 감소
            gifsicle_command.extend(["--colors", "128"])
        if fps:
            delay = 100 // fps # FPS를 1/100초 단위의 딜레이로 변환
            gifsicle_command.extend(["--delay", str(delay)])

        subprocess.run(gifsicle_command, check=True, capture_output=True)

        # --- 2단계: Lottie 변환 ---
        status_label.config(text="2/2: Lottie로 변환 중...")
        lottie_convert_script = get_lottie_convert_path()
        lottie_command = [
            sys.executable, lottie_convert_script, temp_gif_path, output_path,
            "--bmp-mode", "polygon"  # embed 대신 polygon 모드로 용량 대폭 감소
        ]
        subprocess.run(lottie_command, check=True, capture_output=True, text=True, encoding='utf-8')
        
        # 파일 크기 비교
        original_size = os.path.getsize(input_path)
        lottie_size = os.path.getsize(output_path)
        
        status_label.config(text="변환 완료!")
        
        # 크기 비교 메시지 추가
        size_info = f"원본 GIF: {original_size:,} bytes\nLottie JSON: {lottie_size:,} bytes\n"
        if lottie_size < original_size:
            reduction = (1 - lottie_size / original_size) * 100
            size_info += f"용량 감소: {reduction:.1f}%"
        else:
            increase = (lottie_size / original_size - 1) * 100
            size_info += f"용량 증가: {increase:.1f}%"
            
        messagebox.showinfo("성공", f"'{os.path.basename(output_path)}' 파일이 생성되었습니다.\n\n저장 위치: {os.path.dirname(output_path)}\n\n{size_info}")

    except subprocess.CalledProcessError as e:
        status_label.config(text="오류 발생")
        error_message = e.stderr or "알 수 없는 오류가 발생했습니다."
        messagebox.showerror("변환 오류", error_message)
    except Exception as e:
        status_label.config(text="오류 발생")
        messagebox.showerror("오류", f"알 수 없는 오류가 발생했습니다: {e}")
    finally:
        convert_button.config(state="normal")
        if temp_gif_path and os.path.exists(temp_gif_path):
            os.remove(temp_gif_path)
        if "변환 완료" not in status_label.cget("text"):
            status_label.config(text="다른 GIF 파일을 선택하세요.")


class ConverterApp:
    def __init__(self, root):
        self.root = root
        self.root.title("GIF to Lottie 변환기 v0.3")
        self.root.geometry("400x320")

        self.input_file_path = None

        # --- Main Frame ---
        main_frame = tk.Frame(root, padx=15, pady=10)
        main_frame.pack(fill="both", expand=True)

        self.select_button = tk.Button(main_frame, text="1. GIF 파일 선택", command=self.select_file, height=2)
        self.select_button.pack(pady=5, fill='x')
        
        self.file_label = tk.Label(main_frame, text="선택된 파일이 없습니다.", wraplength=380, justify='center')
        self.file_label.pack(pady=(5, 10))

        # --- Options Frame ---
        options_frame = tk.Frame(main_frame, pady=5)
        options_frame.pack(fill="x")
        
        tk.Label(options_frame, text="고급 최적화 옵션 (선택 사항)").pack(anchor='w')

        # Width
        tk.Label(options_frame, text="가로 크기 (px):").pack(side='left', padx=(0, 5))
        self.width_entry = tk.Entry(options_frame, width=6)
        self.width_entry.pack(side='left', padx=5)

        # Colors
        tk.Label(options_frame, text="색상 수:").pack(side='left', padx=(10, 5))
        self.colors_entry = tk.Entry(options_frame, width=5)
        self.colors_entry.pack(side='left', padx=5)

        # FPS
        tk.Label(options_frame, text="FPS:").pack(side='left', padx=(10, 5))
        self.fps_entry = tk.Entry(options_frame, width=4)
        self.fps_entry.pack(side='left', padx=5)
        
        # --- Convert Button ---
        self.convert_button = tk.Button(main_frame, text="2. 변환 시작", command=self.start_conversion, state="disabled", height=2)
        self.convert_button.pack(pady=20, fill='x')
        
    def select_file(self):
        file_path = filedialog.askopenfilename(
            title="GIF 파일 선택",
            filetypes=(("GIF 파일", "*.gif"),)
        )
        if file_path:
            self.input_file_path = file_path
            self.file_label.config(text=f"선택됨: {os.path.basename(file_path)}")
            self.convert_button.config(state="normal")

    def start_conversion(self):
        if not self.input_file_path:
            messagebox.showwarning("파일 없음", "먼저 GIF 파일을 선택해주세요.")
            return
            
        try:
            width = int(self.width_entry.get()) if self.width_entry.get() else None
            colors = int(self.colors_entry.get()) if self.colors_entry.get() else None
            fps = int(self.fps_entry.get()) if self.fps_entry.get() else None
        except ValueError:
            messagebox.showerror("입력 오류", "옵션 값은 숫자만 입력 가능합니다.")
            return
        
        conversion_thread = threading.Thread(
            target=run_conversion_in_thread,
            args=(self.input_file_path, self.file_label, self.convert_button, width, colors, fps)
        )
        conversion_thread.start()

if __name__ == "__main__":
    root = tk.Tk()
    app = ConverterApp(root)
    root.mainloop() 