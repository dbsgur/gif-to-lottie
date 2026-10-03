"""GIF → Lottie 변환 GUI (Tkinter).

변환은 작업 스레드에서 실행하고, 위젯 갱신은 반드시 메인(Tk) 스레드에서
root.after 폴링으로 처리한다. (Tk는 스레드 안전하지 않아 macOS에서 크래시 원인이 됨)
"""

import os
import queue
import threading
import tkinter as tk
from tkinter import filedialog, messagebox

from gif2lottie import ConversionCancelled, ConversionError, EMBED_FORMATS, convert_gif_to_lottie, default_output_path

APP_TITLE = "GIF to Lottie 변환기 v0.4"
POLL_MS = 50


def parse_optional_int(text: str, name: str):
    text = text.strip()
    if not text:
        return None
    try:
        return int(text)
    except ValueError:
        raise ConversionError(f"{name}에는 정수만 입력할 수 있습니다: '{text}'")


def display_dir(path: str) -> str:
    """저장 폴더를 보기 좋게: 홈 폴더 아래면 ~로 줄인다."""
    folder = os.path.dirname(os.path.abspath(path))
    home = os.path.expanduser("~")
    if folder == home or folder.startswith(home + os.sep):
        return "~" + folder[len(home):]
    return folder


class ConverterApp:
    def __init__(self, root: tk.Tk, ask_overwrite=None, show_info=None, show_error=None, ask_quit=None):
        self.root = root
        # 테스트에서 대화상자를 대체할 수 있도록 주입 가능하게 둔다.
        self.ask_overwrite = ask_overwrite or (
            lambda path: messagebox.askyesno("덮어쓰기 확인", f"'{os.path.basename(path)}' 파일이 이미 있습니다.\n덮어쓸까요?"))
        self.show_info = show_info or (lambda title, msg: messagebox.showinfo(title, msg))
        self.show_error = show_error or (lambda title, msg: messagebox.showerror(title, msg))
        self.ask_quit = ask_quit or (
            lambda: messagebox.askyesno("종료 확인", "변환 중입니다. 취소하고 종료할까요?"))

        self.root.title(APP_TITLE)
        self.root.resizable(False, False)
        self.root.minsize(360, 0)  # 너무 좁으면 창 제목이 잘린다
        self.input_file_path = None
        self.worker = None
        self.cancel_event = threading.Event()
        self.events = queue.Queue()
        root.protocol("WM_DELETE_WINDOW", self.on_close)

        main = tk.Frame(root, padx=15, pady=10)
        main.pack(fill="both", expand=True)

        self.select_button = tk.Button(main, text="1. GIF 파일 선택", command=self.select_file, height=2)
        self.select_button.pack(pady=5, fill="x")

        self.file_label = tk.Label(main, text="선택된 파일이 없습니다.", wraplength=380, justify="center")
        self.file_label.pack(pady=(5, 10))

        tk.Label(main, text="최적화 옵션 (비워두면 원본 그대로)").pack(anchor="w")
        opts = tk.Frame(main, pady=5)
        opts.pack(fill="x")
        self.width_entry = self._labeled_entry(opts, "가로 크기(px)", 0, 6)
        self.colors_entry = self._labeled_entry(opts, "색상 수(2~256)", 1, 6)
        self.fps_entry = self._labeled_entry(opts, "FPS(1~60)", 2, 6)
        tk.Label(opts, text="이미지 형식").grid(row=3, column=0, sticky="w", pady=2)
        self.format_var = tk.StringVar(value=EMBED_FORMATS[0])
        tk.OptionMenu(opts, self.format_var, *EMBED_FORMATS).grid(row=3, column=1, sticky="w")

        self.convert_button = tk.Button(main, text="2. 변환 시작", command=self.start_conversion,
                                        state="disabled", height=2)
        self.convert_button.pack(pady=(15, 5), fill="x")

        self.status_label = tk.Label(main, text="", fg="#555")
        self.status_label.pack()

    @staticmethod
    def _labeled_entry(parent, label, row, width):
        tk.Label(parent, text=label).grid(row=row, column=0, sticky="w", pady=2)
        entry = tk.Entry(parent, width=width)
        entry.grid(row=row, column=1, sticky="w", padx=5)
        return entry

    # --- 파일 선택 -------------------------------------------------------------
    def select_file(self):
        path = filedialog.askopenfilename(title="GIF 파일 선택", filetypes=(("GIF 파일", "*.gif"), ("모든 파일", "*.*")))
        if path:
            self.set_input(path)

    def set_input(self, path: str):
        self.input_file_path = path
        self.file_label.config(text=f"선택됨: {os.path.basename(path)}")
        self.convert_button.config(state="normal")
        self.status_label.config(text="")

    # --- 변환 -----------------------------------------------------------------
    def start_conversion(self):
        if self.is_busy():
            return
        if not self.input_file_path:
            self.show_error("파일 없음", "먼저 GIF 파일을 선택해주세요.")
            return
        try:
            options = dict(
                width=parse_optional_int(self.width_entry.get(), "가로 크기"),
                colors=parse_optional_int(self.colors_entry.get(), "색상 수"),
                fps=parse_optional_int(self.fps_entry.get(), "FPS"),
                embed_format=self.format_var.get(),
            )
        except ConversionError as e:
            self.show_error("입력 오류", str(e))
            return

        output_path = default_output_path(self.input_file_path)
        if os.path.exists(output_path) and not self.ask_overwrite(output_path):
            return

        self._set_busy(True)
        self.cancel_event = threading.Event()
        # daemon이 아닌 스레드: 창을 닫아도 취소 처리(임시 파일 정리)를 마치고 끝난다.
        self.worker = threading.Thread(
            target=self._run, args=(self.input_file_path, output_path, options, self.cancel_event))
        self.worker.start()
        self.root.after(POLL_MS, self._poll)

    def _run(self, input_path, output_path, options, cancel_event):
        """작업 스레드: Tk 위젯을 직접 건드리지 않고 큐로만 결과를 전달한다."""
        try:
            result = convert_gif_to_lottie(
                input_path, output_path, cancel_event=cancel_event,
                progress=lambda msg: self.events.put(("progress", msg)), **options)
            self.events.put(("done", result))
        except ConversionCancelled:
            self.events.put(("cancelled", None))
        except ConversionError as e:
            self.events.put(("error", str(e)))
        except Exception as e:  # 예상 못한 오류도 사용자에게 보여준다
            self.events.put(("error", f"알 수 없는 오류가 발생했습니다: {e}"))

    def _poll(self):
        finished = False
        while True:
            try:
                kind, payload = self.events.get_nowait()
            except queue.Empty:
                break
            if kind == "progress":
                self.status_label.config(text=payload)
            elif kind == "done":
                finished = True
                self._set_busy(False)
                self.status_label.config(text="변환 완료!")
                self.show_info("성공", f"'{os.path.basename(payload.output_path)}' 파일이 생성되었습니다.\n\n"
                                      f"저장 위치:\n{display_dir(payload.output_path)}\n\n"
                                      f"{payload.summary()}")
            elif kind == "cancelled":
                finished = True
                self._set_busy(False)
                self.status_label.config(text="취소됨")
            elif kind == "error":
                finished = True
                self._set_busy(False)
                self.status_label.config(text="오류 발생")
                self.show_error("변환 오류", payload)
        if not finished:
            self.root.after(POLL_MS, self._poll)

    def is_busy(self) -> bool:
        return bool(self.worker and self.worker.is_alive())

    def on_close(self):
        if getattr(self, "_closing", False):  # 확인 대화상자 중 닫기가 또 눌린 경우
            return
        self._closing = True
        try:
            if self.is_busy():
                if not self.ask_quit():
                    return
                self.cancel_event.set()  # 작업 스레드가 임시 파일을 지우고 스스로 끝난다
            self.root.destroy()
        finally:
            self._closing = False

    def _set_busy(self, busy: bool):
        state = "disabled" if busy else "normal"
        self.convert_button.config(state=state)
        self.select_button.config(state=state)


def main():
    root = tk.Tk()
    ConverterApp(root)
    root.mainloop()


if __name__ == "__main__":
    main()
