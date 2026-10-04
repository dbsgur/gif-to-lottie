"""GIF → Lottie 변환 GUI (PySide6 / Qt).

- GIF를 창에 끌어다 놓거나 클릭해서 선택하면 미리보기가 재생된다.
- 변환은 QThread에서 실행하고, 진행 상황은 시그널로 메인 스레드에 전달한다
  (Qt 위젯은 메인 스레드에서만 건드린다).
- 변환 중에는 취소할 수 있고, 창을 닫으면 확인 후 취소하고 임시 파일을 정리한다.
"""

import os
import subprocess
import sys
import threading

from PySide6.QtCore import QObject, QSize, Qt, QThread, Signal
from PySide6.QtGui import QIcon, QImageReader, QMovie
from PySide6.QtWidgets import (
    QApplication, QComboBox, QFileDialog, QFormLayout, QFrame, QGroupBox, QHBoxLayout, QLabel,
    QMainWindow, QMessageBox, QProgressBar, QPushButton, QSizePolicy, QSpinBox, QVBoxLayout,
    QWidget,
)

from gif2lottie import (
    MAX_DIMENSION, ConversionCancelled, ConversionError, convert_gif_to_lottie,
    default_output_path,
)

APP_NAME = "GIF to Lottie"
APP_VERSION = "0.5"
PREVIEW_SIZE = QSize(220, 180)
# 개발 환경에선 레포의 assets/, py2app 번들에선 Contents/Resources/assets/ (메인 스크립트 옆)
ICON_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "assets", "icon.png")

FORMATS = [("PNG · 호환성 최고", "png"), ("WebP · 더 작은 용량", "webp")]

STYLE = """
QMainWindow { background: #f5f6f8; }
#dropZone {
    background: #ffffff; border: 2px dashed #c3c8d1; border-radius: 12px;
}
#dropZone[hover="true"] { border-color: #3b82f6; background: #eff6ff; }
#dropHint { color: #6b7280; font-size: 13px; }
#fileName { font-weight: 600; font-size: 13px; }
#fileInfo, #outputPath { color: #6b7280; font-size: 12px; }
QGroupBox { font-weight: 600; border: 1px solid #e2e5ea; border-radius: 10px;
            margin-top: 14px; padding: 14px 12px 10px 12px; background: #ffffff; }
QGroupBox::title { subcontrol-origin: margin; left: 12px; padding: 0 4px; }
#convertButton { background: #2563eb; color: white; border: none; border-radius: 8px;
                 padding: 9px 18px; font-weight: 600; font-size: 14px; }
#convertButton:hover { background: #1d4ed8; }
#convertButton:disabled { background: #a5b4d4; }
#resultPanel { background: #ecfdf5; border: 1px solid #a7f3d0; border-radius: 10px; }
#resultPanel[error="true"] { background: #fef2f2; border-color: #fecaca; }
#resultTitle { font-weight: 600; }
QProgressBar { border: none; background: #e5e7eb; border-radius: 4px; height: 8px; }
QProgressBar::chunk { background: #2563eb; border-radius: 4px; }
"""


def display_dir(path: str) -> str:
    """저장 폴더를 보기 좋게: 홈 폴더 아래면 ~로 줄인다."""
    folder = os.path.dirname(os.path.abspath(path))
    home = os.path.expanduser("~")
    if folder == home or folder.startswith(home + os.sep):
        return "~" + folder[len(home):]
    return folder


def display_path(path: str) -> str:
    return os.path.join(display_dir(path), os.path.basename(path))


def human_size(n: int) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:,.0f} {unit}" if unit == "B" else f"{n:,.1f} {unit}"
        n /= 1024


def is_gif_path(path: str) -> bool:
    return path.lower().endswith(".gif") and os.path.isfile(path)


class ElidedLabel(QLabel):
    """폭이 모자라면 가운데를 …로 줄여 보여주는 라벨(긴 경로용)."""

    def __init__(self):
        super().__init__()
        self._full = ""
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)

    def setText(self, text):
        self._full = text
        self._refresh()

    def fullText(self):
        return self._full

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._refresh()

    def _refresh(self):
        elided = self.fontMetrics().elidedText(self._full, Qt.ElideMiddle, max(self.width(), 10))
        super().setText(elided)


class ConversionWorker(QObject):
    """QThread 안에서 변환을 실행하고 결과를 시그널로 알린다."""

    progress = Signal(str, float)  # 메시지, 진행률(0~1)
    succeeded = Signal(object)  # ConversionResult
    failed = Signal(str)
    cancelled = Signal()
    finished = Signal()

    def __init__(self, input_path, output_path, options, cancel_event):
        super().__init__()
        self.input_path, self.output_path = input_path, output_path
        self.options, self.cancel_event = options, cancel_event

    def run(self):
        try:
            result = convert_gif_to_lottie(
                self.input_path, self.output_path, cancel_event=self.cancel_event,
                progress=lambda p: self.progress.emit(str(p), getattr(p, "fraction", 0.0)),
                **self.options)
            self.succeeded.emit(result)
        except ConversionCancelled:
            self.cancelled.emit()
        except ConversionError as e:
            self.failed.emit(str(e))
        except Exception as e:  # 예상 못한 오류도 사용자에게 보여준다
            self.failed.emit(f"알 수 없는 오류가 발생했습니다: {e}")
        finally:
            self.finished.emit()


class DropZone(QFrame):
    """GIF를 끌어다 놓거나 클릭해서 고르는 영역. 선택된 GIF는 미리보기로 재생한다."""

    file_dropped = Signal(str)
    clicked = Signal()

    def __init__(self):
        super().__init__()
        self.setObjectName("dropZone")
        self.setAcceptDrops(True)
        self.setCursor(Qt.PointingHandCursor)
        self.setMinimumHeight(PREVIEW_SIZE.height() + 70)
        self.movie = None

        layout = QVBoxLayout(self)
        layout.setAlignment(Qt.AlignCenter)
        self.preview = QLabel()
        self.preview.setAlignment(Qt.AlignCenter)
        self.preview.setFixedSize(PREVIEW_SIZE)
        self.preview.hide()
        self.hint = QLabel("GIF 파일을 여기로 끌어다 놓거나\n클릭해서 선택하세요")
        self.hint.setObjectName("dropHint")
        self.hint.setAlignment(Qt.AlignCenter)
        self.name = QLabel()
        self.name.setObjectName("fileName")
        self.name.setAlignment(Qt.AlignCenter)
        self.info = QLabel()
        self.info.setObjectName("fileInfo")
        self.info.setAlignment(Qt.AlignCenter)
        for w in (self.preview, self.hint, self.name, self.info):
            layout.addWidget(w, alignment=Qt.AlignCenter)
        self.name.hide()
        self.info.hide()

    def show_file(self, path: str):
        if self.movie:
            self.movie.stop()
        self.movie = QMovie(path)
        if self.movie.isValid():
            size = QImageReader(path).size()
            size.scale(PREVIEW_SIZE, Qt.KeepAspectRatio)
            if size.width() > 0:
                self.movie.setScaledSize(size)
            self.preview.setMovie(self.movie)
            self.movie.start()
            original = QImageReader(path).size()
            self.info.setText(f"{original.width()}×{original.height()} · "
                              f"{self.movie.frameCount()}프레임 · {human_size(os.path.getsize(path))}")
            self.preview.show()
        else:
            self.preview.hide()
            self.info.setText(human_size(os.path.getsize(path)))
        self.hint.hide()
        self.name.setText(os.path.basename(path))
        self.name.show()
        self.info.show()

    # --- 드래그 앤 드롭 -------------------------------------------------------
    def _gif_from(self, event):
        urls = event.mimeData().urls() if event.mimeData().hasUrls() else []
        for url in urls:
            if url.isLocalFile() and is_gif_path(url.toLocalFile()):
                return url.toLocalFile()
        return None

    def _set_hover(self, on: bool):
        self.setProperty("hover", on)
        self.style().unpolish(self)
        self.style().polish(self)

    def dragEnterEvent(self, event):
        if self._gif_from(event):
            self._set_hover(True)
            event.acceptProposedAction()
        else:
            event.ignore()

    def dragLeaveEvent(self, event):
        self._set_hover(False)

    def dropEvent(self, event):
        self._set_hover(False)
        path = self._gif_from(event)
        if path:
            event.acceptProposedAction()
            self.file_dropped.emit(path)

    # 영역 안에서 누르고 놓았을 때만 클릭으로 본다. (창이 뜨는 순간 다른 곳에서 시작된 클릭의
    # release만 들어와 파일 선택창이 저절로 열리는 것을 막는다)
    def mousePressEvent(self, event):
        self._pressed = event.button() == Qt.LeftButton

    def mouseReleaseEvent(self, event):
        pressed, self._pressed = getattr(self, "_pressed", False), False
        if pressed and event.button() == Qt.LeftButton and self.rect().contains(event.position().toPoint()):
            self.clicked.emit()


class MainWindow(QMainWindow):
    def __init__(self, dialogs=None):
        super().__init__()
        # 테스트에서 대화상자를 대체할 수 있도록 주입 가능하게 둔다.
        d = dialogs or {}
        self.ask_overwrite = d.get("ask_overwrite", self._ask_overwrite)
        self.ask_quit = d.get("ask_quit", self._ask_quit)
        self.show_error = d.get("show_error", lambda title, msg: QMessageBox.critical(self, title, msg))
        self.pick_input = d.get("pick_input", self._pick_input)
        self.pick_output = d.get("pick_output", self._pick_output)
        self.reveal = d.get("reveal", self._reveal_in_finder)

        self.input_path = None
        self.output_path = None
        self.thread = None
        self.worker = None
        self.cancel_event = threading.Event()
        self.last_result = None
        self._close_after_cancel = False

        self.setWindowTitle(f"{APP_NAME} 변환기 v{APP_VERSION}")
        self.setStyleSheet(STYLE)
        self._build_ui()
        self.setFixedWidth(440)
        self._update_state()

    # --- UI 구성 --------------------------------------------------------------
    def _build_ui(self):
        root = QWidget()
        layout = QVBoxLayout(root)
        layout.setContentsMargins(18, 18, 18, 18)
        layout.setSpacing(12)

        self.drop_zone = DropZone()
        self.drop_zone.file_dropped.connect(self.set_input)
        self.drop_zone.clicked.connect(self._on_drop_zone_clicked)
        layout.addWidget(self.drop_zone)

        options = QGroupBox("최적화 옵션")
        form = QFormLayout(options)
        form.setLabelAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self.width_spin = self._spin(0, MAX_DIMENSION, " px", "원본 크기")
        self.colors_spin = self._spin(1, 256, " 색", "원본 색상")  # 1 = 원본(유효 범위 2~256)
        self.fps_spin = self._spin(0, 60, " fps", "원본 속도")
        self.format_combo = QComboBox()
        for label, value in FORMATS:
            self.format_combo.addItem(label, value)
        form.addRow("가로 크기", self.width_spin)
        form.addRow("색상 수", self.colors_spin)
        form.addRow("FPS", self.fps_spin)
        form.addRow("이미지 형식", self.format_combo)
        layout.addWidget(options)

        out_row = QHBoxLayout()
        self.output_label = ElidedLabel()
        self.output_label.setObjectName("outputPath")
        self.output_button = QPushButton("변경…")
        self.output_button.clicked.connect(self._on_change_output)
        out_row.addWidget(QLabel("저장 위치"))
        out_row.addWidget(self.output_label, 1)
        out_row.addWidget(self.output_button)
        layout.addLayout(out_row)

        self.progress = QProgressBar()
        self.progress.setRange(0, 1000)
        self.progress.setTextVisible(False)
        self.progress.setFixedHeight(8)
        self.status_label = QLabel()
        self.status_label.setObjectName("fileInfo")
        layout.addWidget(self.progress)
        layout.addWidget(self.status_label)

        self.result_panel = QFrame()
        self.result_panel.setObjectName("resultPanel")
        rp = QVBoxLayout(self.result_panel)
        self.result_title = QLabel()
        self.result_title.setObjectName("resultTitle")
        self.result_body = QLabel()
        self.result_body.setWordWrap(True)
        self.result_body.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.reveal_button = QPushButton("Finder에서 보기")
        self.reveal_button.clicked.connect(lambda: self.reveal(self.last_result.output_path))
        rp.addWidget(self.result_title)
        rp.addWidget(self.result_body)
        rp.addWidget(self.reveal_button, alignment=Qt.AlignLeft)
        layout.addWidget(self.result_panel)

        buttons = QHBoxLayout()
        self.cancel_button = QPushButton("취소")
        self.cancel_button.clicked.connect(self.cancel_conversion)
        self.convert_button = QPushButton("변환 시작")
        self.convert_button.setObjectName("convertButton")
        self.convert_button.clicked.connect(self.start_conversion)
        buttons.addStretch(1)
        buttons.addWidget(self.cancel_button)
        buttons.addWidget(self.convert_button)
        layout.addLayout(buttons)

        self.setCentralWidget(root)

    @staticmethod
    def _spin(minimum, maximum, suffix, special):
        spin = QSpinBox()
        spin.setRange(minimum, maximum)
        spin.setSuffix(suffix)
        spin.setSpecialValueText(special)  # 최솟값일 때 표시 = 옵션 사용 안 함
        spin.setValue(minimum)
        spin.setMinimumWidth(130)
        return spin

    # --- 상태 -----------------------------------------------------------------
    def is_busy(self) -> bool:
        return self.thread is not None

    def _update_state(self):
        busy = self.is_busy()
        self.convert_button.setEnabled(bool(self.input_path) and not busy)
        self.cancel_button.setVisible(busy)
        self.cancel_button.setEnabled(busy and not self.cancel_event.is_set())
        self.output_button.setEnabled(bool(self.input_path) and not busy)
        self.drop_zone.setEnabled(not busy)
        for w in (self.width_spin, self.colors_spin, self.fps_spin, self.format_combo):
            w.setEnabled(not busy)
        self.progress.setVisible(busy)
        self.output_label.setText(display_path(self.output_path) if self.output_path else "-")
        self.output_label.setToolTip(self.output_path or "")
        if not busy and not self.result_title.text():
            self.result_panel.hide()

    def options(self) -> dict:
        return dict(
            width=self.width_spin.value() or None,
            colors=self.colors_spin.value() if self.colors_spin.value() >= 2 else None,
            fps=self.fps_spin.value() or None,
            embed_format=self.format_combo.currentData(),
        )

    # --- 입력/출력 선택 --------------------------------------------------------
    def _on_drop_zone_clicked(self):
        path = self.pick_input()
        if path:
            self.set_input(path)

    def _pick_input(self):
        path, _ = QFileDialog.getOpenFileName(self, "GIF 파일 선택", "", "GIF 파일 (*.gif);;모든 파일 (*)")
        return path

    def _pick_output(self, suggested):
        path, _ = QFileDialog.getSaveFileName(self, "저장 위치", suggested, "Lottie JSON (*.json)")
        return path

    def set_input(self, path: str):
        if self.is_busy():
            return
        self.input_path = path
        self.output_path = default_output_path(path)
        self.drop_zone.show_file(path)
        self._clear_result()
        self.status_label.setText("")
        self._update_state()

    def _on_change_output(self):
        path = self.pick_output(self.output_path)
        if path:
            if not path.lower().endswith(".json"):
                path += ".json"
            self.output_path = path
            self._update_state()

    # --- 변환 -----------------------------------------------------------------
    def start_conversion(self):
        if self.is_busy() or not self.input_path:
            return
        if os.path.exists(self.output_path) and not self.ask_overwrite(self.output_path):
            return
        self._clear_result()
        self.cancel_event = threading.Event()
        self.thread = QThread(self)
        self.worker = ConversionWorker(self.input_path, self.output_path, self.options(), self.cancel_event)
        self.worker.moveToThread(self.thread)
        self.thread.started.connect(self.worker.run)
        self.worker.progress.connect(self._on_progress)
        self.worker.succeeded.connect(self._on_succeeded)
        self.worker.failed.connect(self._on_failed)
        self.worker.cancelled.connect(self._on_cancelled)
        self.worker.finished.connect(self.thread.quit)
        self.thread.finished.connect(self._on_thread_finished)
        self.progress.setValue(0)
        self.status_label.setText("변환 준비 중...")
        self.thread.start()
        self._update_state()

    def cancel_conversion(self):
        if self.is_busy():
            self.cancel_event.set()
            self.status_label.setText("취소하는 중...")
            self._update_state()

    def _on_progress(self, message: str, fraction: float):
        self.status_label.setText(message)
        self.progress.setValue(int(fraction * 1000))

    def _on_succeeded(self, result):
        self.last_result = result
        self.progress.setValue(1000)
        self.status_label.setText("변환 완료!")
        change = result.output_size / result.input_size - 1 if result.input_size else 0
        change_text = f"{-change * 100:.1f}% 감소" if change < 0 else f"{change * 100:.1f}% 증가"
        self._show_result(
            f"✓ {os.path.basename(result.output_path)} 생성 완료",
            f"{result.width}×{result.height} · {result.fps}fps · {result.duration_ms / 1000:.2f}초 · "
            f"프레임 {result.source_frames} → {result.output_frames}\n"
            f"{human_size(result.input_size)} → {human_size(result.output_size)} ({change_text})\n"
            f"{display_path(result.output_path)}"
            + ("\n⚠ GIF 끝부분이 손상되어 일부 프레임만 변환했습니다." if result.truncated else ""),
            error=False)

    def _on_failed(self, message: str):
        self.status_label.setText("오류 발생")
        self._show_result("변환하지 못했습니다", message, error=True)
        self.show_error("변환 오류", message)

    def _on_cancelled(self):
        self.status_label.setText("취소됨")

    def _on_thread_finished(self):
        self.thread.deleteLater()
        self.worker.deleteLater()
        self.thread = None
        self.worker = None
        self._update_state()
        if self._close_after_cancel:
            self.close()

    def _show_result(self, title, body, error):
        self.result_title.setText(title)
        self.result_body.setText(body)
        self.reveal_button.setVisible(not error)
        self.result_panel.setProperty("error", error)
        self.result_panel.style().unpolish(self.result_panel)
        self.result_panel.style().polish(self.result_panel)
        self.result_panel.show()

    def _clear_result(self):
        self.last_result = None
        self.result_title.setText("")
        self.result_panel.hide()

    # --- 대화상자 / 종료 --------------------------------------------------------
    def _ask_overwrite(self, path):
        return QMessageBox.question(
            self, "덮어쓰기 확인", f"'{os.path.basename(path)}' 파일이 이미 있습니다.\n덮어쓸까요?",
        ) == QMessageBox.Yes

    def _ask_quit(self):
        return QMessageBox.question(self, "종료 확인", "변환 중입니다. 취소하고 종료할까요?") == QMessageBox.Yes

    @staticmethod
    def _reveal_in_finder(path):
        if sys.platform == "darwin":
            subprocess.run(["open", "-R", path], check=False)
        else:
            subprocess.run(["xdg-open", os.path.dirname(os.path.abspath(path))], check=False)

    def closeEvent(self, event):
        if not self.is_busy():
            event.accept()
            return
        # 변환 중: 확인 후 취소하고, 작업 스레드가 임시 파일을 정리하고 끝나면 창을 닫는다.
        if self._close_after_cancel or self.ask_quit():
            self._close_after_cancel = True
            self.cancel_conversion()
        event.ignore()


def main():
    app = QApplication.instance() or QApplication(sys.argv)
    app.setApplicationName(APP_NAME)
    if os.path.exists(ICON_PATH):
        app.setWindowIcon(QIcon(ICON_PATH))  # 개발 실행 시 Dock 아이콘 (.app은 icns 사용)
    window = MainWindow()
    window.show()
    if len(sys.argv) > 1 and is_gif_path(sys.argv[1]):
        window.set_input(sys.argv[1])
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
