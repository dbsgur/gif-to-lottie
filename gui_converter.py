"""GIF → Lottie 변환 GUI (PySide6 / Qt).

- GIF를 창에 끌어다 놓거나 클릭해서 선택하면 미리보기가 재생된다. 여러 파일이나 폴더도 된다.
- 옵션을 바꾸면 결과 용량을 백그라운드에서 미리 추정해 보여준다.
- 변환은 QThread에서 실행하고, 진행 상황은 시그널로 메인 스레드에 전달한다
  (Qt 위젯은 메인 스레드에서만 건드린다).
- 변환 중에는 취소할 수 있고, 창을 닫으면 확인 후 취소하고 임시 파일을 정리한다.
- 옵션과 마지막으로 연 폴더는 다음 실행 때도 유지된다(QSettings).
"""

import os
import subprocess
import sys
import threading

from PySide6.QtCore import QObject, QSettings, QSize, Qt, QThread, QTimer, Signal
from PySide6.QtGui import QIcon, QImageReader, QMovie
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QComboBox, QFileDialog, QFormLayout, QFrame, QGroupBox, QHBoxLayout,
    QLabel, QMainWindow, QMessageBox, QProgressBar, QPushButton, QSizePolicy, QSpinBox,
    QVBoxLayout, QWidget,
)

from gif2lottie import (
    MAX_DIMENSION, ConversionCancelled, ConversionError, container_for_path,
    convert_gif_to_lottie, default_output_path, estimate_output_size,
)

APP_NAME = "GIF to Lottie"
APP_VERSION = "0.6"
PREVIEW_SIZE = QSize(220, 180)
ESTIMATE_DELAY_MS = 300  # 옵션을 연달아 바꿀 때 마지막 변경 후 이만큼 기다렸다가 추정
# 개발 환경에선 레포의 assets/, py2app 번들에선 Contents/Resources/assets/ (메인 스크립트 옆)
ICON_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "assets", "icon.png")

FORMATS = [("PNG · 호환성 최고", "png"), ("WebP · 더 작은 용량", "webp")]
CONTAINERS = [("Lottie JSON (.json)", "json"), ("dotLottie (.lottie) · 더 작음", "lottie")]

STYLE = """
QMainWindow { background: #f5f6f8; }
#dropZone {
    background: #ffffff; border: 2px dashed #c3c8d1; border-radius: 12px;
}
#dropZone[hover="true"] { border-color: #3b82f6; background: #eff6ff; }
#dropHint { color: #6b7280; font-size: 13px; }
#fileName { font-weight: 600; font-size: 13px; }
#fileInfo, #outputPath, #estimate { color: #6b7280; font-size: 12px; }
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


def size_change(before: int, after: int) -> str:
    if not before:
        return ""
    change = after / before - 1
    return f"{-change * 100:.1f}% 감소" if change < 0 else f"{change * 100:.1f}% 증가"


def is_gif_path(path: str) -> bool:
    return path.lower().endswith(".gif") and os.path.isfile(path)


def expand_inputs(paths):
    """파일/폴더 목록 → GIF 파일 목록(폴더는 바로 아래의 .gif, 이름순). 중복 제거."""
    out, seen = [], set()
    for path in paths:
        if os.path.isdir(path):
            found = sorted(os.path.join(path, f) for f in os.listdir(path)
                           if is_gif_path(os.path.join(path, f)))
        else:
            found = [path] if is_gif_path(path) else []
        for f in found:
            key = os.path.realpath(f)
            if key not in seen:
                seen.add(key)
                out.append(f)
    return out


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
    """QThread 안에서 파일들을 차례로 변환하고 결과를 시그널로 알린다."""

    progress = Signal(str, float)  # 메시지, 전체 진행률(0~1)
    completed = Signal(list)  # [(입력, ConversionResult 또는 None, 오류 메시지 또는 None)]
    cancelled = Signal(list)  # 취소 전까지 끝난 결과
    finished = Signal()

    def __init__(self, jobs, options, cancel_event):
        super().__init__()
        self.jobs, self.options, self.cancel_event = jobs, options, cancel_event

    def run(self):
        results = []
        n = len(self.jobs)
        try:
            for i, (src, dst) in enumerate(self.jobs):
                prefix = f"[{i + 1}/{n}] {os.path.basename(src)} · " if n > 1 else ""

                def report(p, i=i, prefix=prefix):
                    fraction = getattr(p, "fraction", 0.0)
                    self.progress.emit(prefix + str(p), (i + fraction) / n)
                try:
                    result = convert_gif_to_lottie(src, dst, cancel_event=self.cancel_event,
                                                   progress=report, **self.options)
                    results.append((src, result, None))
                except ConversionCancelled:
                    raise
                except ConversionError as e:
                    results.append((src, None, str(e)))
                except Exception as e:  # 예상 못한 오류도 사용자에게 보여준다
                    results.append((src, None, f"알 수 없는 오류가 발생했습니다: {e}"))
            self.completed.emit(results)
        except ConversionCancelled:
            self.cancelled.emit(results)
        finally:
            self.finished.emit()


class EstimateBridge(QObject):
    """백그라운드 스레드의 추정 결과를 메인 스레드로 넘기는 시그널."""

    done = Signal(int, object)  # 요청 번호, (예상 크기, 원본 크기, 정확한지) 또는 오류 문자열


class DropZone(QFrame):
    """GIF를 끌어다 놓거나 클릭해서 고르는 영역. 선택된 GIF는 미리보기로 재생한다."""

    files_dropped = Signal(list)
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
        self.hint = QLabel("GIF 파일이나 폴더를 여기로 끌어다 놓거나\n클릭해서 선택하세요 (여러 개 가능)")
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

    def show_files(self, paths):
        path = paths[0]
        if self.movie:
            self.movie.stop()
        self.movie = QMovie(path)
        total = sum(os.path.getsize(p) for p in paths)
        if self.movie.isValid():
            size = QImageReader(path).size()
            size.scale(PREVIEW_SIZE, Qt.KeepAspectRatio)
            if size.width() > 0:
                self.movie.setScaledSize(size)
            self.preview.setMovie(self.movie)
            self.movie.start()
            original = QImageReader(path).size()
            detail = f"{original.width()}×{original.height()} · {self.movie.frameCount()}프레임"
            self.preview.show()
        else:
            self.preview.hide()
            detail = ""
        if len(paths) == 1:
            self.name.setText(os.path.basename(path))
            self.info.setText(" · ".join(filter(None, [detail, human_size(total)])))
        else:
            self.name.setText(f"{os.path.basename(path)} 외 {len(paths) - 1}개")
            self.info.setText(f"GIF {len(paths)}개 · 합계 {human_size(total)}")
        self.hint.hide()
        self.name.show()
        self.info.show()

    # --- 드래그 앤 드롭 -------------------------------------------------------
    @staticmethod
    def _paths_from(event):
        urls = event.mimeData().urls() if event.mimeData().hasUrls() else []
        return expand_inputs([u.toLocalFile() for u in urls if u.isLocalFile()])

    def _set_hover(self, on: bool):
        self.setProperty("hover", on)
        self.style().unpolish(self)
        self.style().polish(self)

    def dragEnterEvent(self, event):
        if self._paths_from(event):
            self._set_hover(True)
            event.acceptProposedAction()
        else:
            event.ignore()

    def dragLeaveEvent(self, event):
        self._set_hover(False)

    def dropEvent(self, event):
        self._set_hover(False)
        paths = self._paths_from(event)
        if paths:
            event.acceptProposedAction()
            self.files_dropped.emit(paths)

    # 영역 안에서 누르고 놓았을 때만 클릭으로 본다. (창이 뜨는 순간 다른 곳에서 시작된 클릭의
    # release만 들어와 파일 선택창이 저절로 열리는 것을 막는다)
    def mousePressEvent(self, event):
        self._pressed = event.button() == Qt.LeftButton

    def mouseReleaseEvent(self, event):
        pressed, self._pressed = getattr(self, "_pressed", False), False
        if pressed and event.button() == Qt.LeftButton and self.rect().contains(event.position().toPoint()):
            self.clicked.emit()


class MainWindow(QMainWindow):
    def __init__(self, dialogs=None, settings=None):
        super().__init__()
        # 테스트에서 대화상자를 대체할 수 있도록 주입 가능하게 둔다.
        d = dialogs or {}
        self.ask_overwrite = d.get("ask_overwrite", self._ask_overwrite)
        self.ask_quit = d.get("ask_quit", self._ask_quit)
        self.show_error = d.get("show_error", lambda title, msg: QMessageBox.critical(self, title, msg))
        self.pick_input = d.get("pick_input", self._pick_input)
        self.pick_output = d.get("pick_output", self._pick_output)
        self.pick_output_dir = d.get("pick_output_dir", self._pick_output_dir)
        self.reveal = d.get("reveal", self._reveal_in_finder)
        self.open_preview = d.get("open_preview", self._open_preview)
        self.settings = settings if settings is not None else QSettings("dbsgur", APP_NAME)

        self.inputs = []
        self.output_path = None  # 파일 1개일 때 저장 경로
        self.output_dir = None  # 여러 개일 때 저장 폴더 (None이면 각 GIF 옆)
        self.thread = None
        self.worker = None
        self.cancel_event = threading.Event()
        self.last_results = []
        self._close_after_cancel = False
        self._restoring = False

        self.estimate_bridge = EstimateBridge()
        self.estimate_bridge.done.connect(self._on_estimate_done)
        self.estimate_cancel = threading.Event()
        self.estimate_request = 0
        self.estimate_thread = None
        self.estimate_timer = QTimer(self)
        self.estimate_timer.setSingleShot(True)
        self.estimate_timer.setInterval(ESTIMATE_DELAY_MS)
        self.estimate_timer.timeout.connect(self._start_estimate)

        self.setWindowTitle(f"{APP_NAME} 변환기 v{APP_VERSION}")
        self.setStyleSheet(STYLE)
        self._build_ui()
        self._load_settings()
        self.setFixedWidth(440)
        self._update_state()

    # --- UI 구성 --------------------------------------------------------------
    def _build_ui(self):
        root = QWidget()
        layout = QVBoxLayout(root)
        layout.setContentsMargins(18, 18, 18, 18)
        layout.setSpacing(12)

        self.drop_zone = DropZone()
        self.drop_zone.files_dropped.connect(self.set_inputs)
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
        self.container_combo = QComboBox()
        for label, value in CONTAINERS:
            self.container_combo.addItem(label, value)
        self.delta_check = QCheckBox("바뀐 부분만 저장 (용량 절약)")
        self.delta_check.setChecked(True)
        self.delta_check.setToolTip("끄면 모든 프레임을 전체 이미지로 저장합니다(용량 증가).")
        form.addRow("가로 크기", self.width_spin)
        form.addRow("색상 수", self.colors_spin)
        form.addRow("FPS", self.fps_spin)
        form.addRow("이미지 형식", self.format_combo)
        form.addRow("저장 형식", self.container_combo)
        form.addRow("", self.delta_check)
        self.estimate_label = QLabel()
        self.estimate_label.setObjectName("estimate")
        form.addRow("예상 크기", self.estimate_label)
        layout.addWidget(options)
        for spin in (self.width_spin, self.colors_spin, self.fps_spin):
            spin.valueChanged.connect(self._on_options_changed)
        self.format_combo.currentIndexChanged.connect(self._on_options_changed)
        self.container_combo.currentIndexChanged.connect(self._on_container_changed)
        self.delta_check.toggled.connect(self._on_options_changed)

        out_row = QHBoxLayout()
        self.output_caption = QLabel("저장 위치")
        self.output_label = ElidedLabel()
        self.output_label.setObjectName("outputPath")
        self.output_button = QPushButton("변경…")
        self.output_button.clicked.connect(self._on_change_output)
        out_row.addWidget(self.output_caption)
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
        result_buttons = QHBoxLayout()
        self.preview_button = QPushButton("미리보기")
        self.preview_button.setToolTip("브라우저에서 원본 GIF와 변환 결과를 나란히 재생합니다.")
        self.preview_button.clicked.connect(self._on_preview)
        self.reveal_button = QPushButton("Finder에서 보기")
        self.reveal_button.clicked.connect(self._on_reveal)
        result_buttons.addWidget(self.preview_button)
        result_buttons.addWidget(self.reveal_button)
        result_buttons.addStretch(1)
        rp.addWidget(self.result_title)
        rp.addWidget(self.result_body)
        rp.addLayout(result_buttons)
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

    # --- 설정 저장/복원 ---------------------------------------------------------
    def _load_settings(self):
        s = self.settings
        self._restoring = True
        try:
            for key, spin in (("width", self.width_spin), ("colors", self.colors_spin),
                              ("fps", self.fps_spin)):
                spin.setValue(int(s.value(f"options/{key}", spin.minimum())))
            for key, combo in (("embed_format", self.format_combo),
                               ("container", self.container_combo)):
                index = combo.findData(s.value(f"options/{key}", combo.itemData(0)))
                combo.setCurrentIndex(max(0, index))
            self.delta_check.setChecked(str(s.value("options/delta", "true")).lower() == "true")
        except (TypeError, ValueError):  # 손상된 설정 파일: 기본값 사용
            pass
        finally:
            self._restoring = False

    def _save_settings(self):
        if self._restoring:
            return
        s = self.settings
        s.setValue("options/width", self.width_spin.value())
        s.setValue("options/colors", self.colors_spin.value())
        s.setValue("options/fps", self.fps_spin.value())
        s.setValue("options/embed_format", self.format_combo.currentData())
        s.setValue("options/container", self.container_combo.currentData())
        s.setValue("options/delta", "true" if self.delta_check.isChecked() else "false")
        s.sync()

    def _last_dir(self, key):
        folder = self.settings.value(f"dirs/{key}", "")
        return folder if folder and os.path.isdir(folder) else ""

    def _remember_dir(self, key, path):
        self.settings.setValue(f"dirs/{key}", path if os.path.isdir(path) else os.path.dirname(path))

    # --- 상태 -----------------------------------------------------------------
    @property
    def input_path(self):
        return self.inputs[0] if self.inputs else None

    def is_batch(self) -> bool:
        return len(self.inputs) > 1

    def is_busy(self) -> bool:
        return self.thread is not None

    def _update_state(self):
        busy = self.is_busy()
        self.convert_button.setEnabled(bool(self.inputs) and not busy)
        self.convert_button.setText(f"{len(self.inputs)}개 변환" if self.is_batch() else "변환 시작")
        self.cancel_button.setVisible(busy)
        self.cancel_button.setEnabled(busy and not self.cancel_event.is_set())
        self.output_button.setEnabled(bool(self.inputs) and not busy)
        self.drop_zone.setEnabled(not busy)
        for w in (self.width_spin, self.colors_spin, self.fps_spin, self.format_combo,
                  self.container_combo, self.delta_check):
            w.setEnabled(not busy)
        self.progress.setVisible(busy)
        if self.is_batch():
            self.output_caption.setText("저장 폴더")
            text = display_path(os.path.join(self.output_dir, "")) if self.output_dir \
                else "각 GIF와 같은 폴더"
            self.output_label.setText(text)
            self.output_label.setToolTip(self.output_dir or "")
        else:
            self.output_caption.setText("저장 위치")
            self.output_label.setText(display_path(self.output_path) if self.output_path else "-")
            self.output_label.setToolTip(self.output_path or "")
        if not self.inputs:
            self.estimate_label.setText("-")
        if not busy and not self.result_title.text():
            self.result_panel.hide()

    def container(self) -> str:
        return self.container_combo.currentData()

    def options(self) -> dict:
        return dict(
            width=self.width_spin.value() or None,
            colors=self.colors_spin.value() if self.colors_spin.value() >= 2 else None,
            fps=self.fps_spin.value() or None,
            embed_format=self.format_combo.currentData(),
            container=self.container(),
            delta=self.delta_check.isChecked(),
        )

    def jobs(self):
        """[(입력, 출력)]"""
        if not self.is_batch():
            return [(self.inputs[0], self.output_path)] if self.inputs else []
        jobs = []
        for path in self.inputs:
            out = default_output_path(path, self.container())
            if self.output_dir:
                out = os.path.join(self.output_dir, os.path.basename(out))
            jobs.append((path, out))
        return jobs

    def _on_options_changed(self, *_):
        self._save_settings()
        self._schedule_estimate()

    def _on_container_changed(self, *_):
        # 저장 형식에 맞게 단일 파일의 출력 확장자도 바꾼다.
        if self.output_path:
            self.output_path = os.path.splitext(self.output_path)[0] + "." + self.container()
        self._update_state()
        self._on_options_changed()

    # --- 입력/출력 선택 --------------------------------------------------------
    def _on_drop_zone_clicked(self):
        picked = self.pick_input()
        if isinstance(picked, str):
            picked = [picked] if picked else []
        paths = expand_inputs(picked or [])
        if paths:
            self._remember_dir("input", paths[0])
            self.set_inputs(paths)

    def _pick_input(self):
        paths, _ = QFileDialog.getOpenFileNames(self, "GIF 파일 선택 (여러 개 가능)", self._last_dir("input"),
                                                "GIF 파일 (*.gif);;모든 파일 (*)")
        return paths

    def _pick_output(self, suggested):
        filters = "Lottie JSON (*.json)" if self.container() == "json" else "dotLottie (*.lottie)"
        path, _ = QFileDialog.getSaveFileName(self, "저장 위치", suggested, filters)
        return path

    def _pick_output_dir(self, suggested):
        return QFileDialog.getExistingDirectory(self, "저장 폴더", suggested or self._last_dir("output"))

    def set_input(self, path: str):
        self.set_inputs([path])

    def set_inputs(self, paths):
        if self.is_busy() or not paths:
            return
        self.inputs = list(paths)
        self.output_path = None if self.is_batch() else default_output_path(paths[0], self.container())
        self.drop_zone.show_files(self.inputs)
        self._clear_result()
        self.status_label.setText("")
        self._update_state()
        self._schedule_estimate(immediately=True)

    def _on_change_output(self):
        if self.is_batch():
            folder = self.pick_output_dir(self.output_dir or os.path.dirname(self.inputs[0]))
            if folder:
                self.output_dir = folder
                self._remember_dir("output", folder)
        else:
            path = self.pick_output(self.output_path)
            if path:
                ext = "." + self.container()
                if container_for_path(path) != self.container() or not path.lower().endswith(ext):
                    path += ext
                self.output_path = path
                self._remember_dir("output", path)
        self._update_state()

    # --- 예상 크기 ---------------------------------------------------------------
    def _schedule_estimate(self, immediately=False):
        if not self.inputs:
            return
        self.estimate_cancel.set()  # 진행 중인 이전 추정은 버린다
        self.estimate_request += 1  # 이미 계산을 끝내 가는 이전 추정의 결과도 무시되게 한다
        self.estimate_label.setText("계산 중…")
        if immediately:
            self.estimate_timer.stop()
            self._start_estimate()
        else:
            self.estimate_timer.start()

    def _start_estimate(self):
        if not self.inputs:
            return
        self.estimate_request += 1
        request = self.estimate_request
        cancel = self.estimate_cancel = threading.Event()
        inputs, options = list(self.inputs), self.options()
        bridge = self.estimate_bridge

        def work():
            total = original = 0
            exact = True
            try:
                for path in inputs:
                    est = estimate_output_size(path, cancel_event=cancel, **options)
                    total += est.size
                    original += est.input_size
                    exact = exact and est.exact
                bridge.done.emit(request, (total, original, exact))
            except ConversionCancelled:
                pass
            except Exception as e:  # 깨진 GIF 등
                bridge.done.emit(request, str(e))

        self.estimate_thread = threading.Thread(target=work, daemon=True)
        self.estimate_thread.start()

    def _on_estimate_done(self, request, outcome):
        if request != self.estimate_request:
            return  # 옵션이 그사이 바뀜
        if isinstance(outcome, str):
            self.estimate_label.setText("계산할 수 없음")
            self.estimate_label.setToolTip(outcome)
            return
        size, original, exact = outcome
        self.estimate_label.setText(
            f"{'' if exact else '약 '}{human_size(size)} (원본 대비 {size_change(original, size)})")
        self.estimate_label.setToolTip(
            "모든 프레임을 실제로 인코딩한 크기입니다." if exact
            else "앞부분 프레임만 인코딩해 추정한 크기입니다. 실제 결과와 다를 수 있습니다.")

    # --- 변환 -----------------------------------------------------------------
    def start_conversion(self):
        if self.is_busy() or not self.inputs:
            return
        jobs = self.jobs()
        if self.is_batch():
            seen = {}
            for src, dst in jobs:
                key = os.path.normcase(os.path.abspath(dst)).casefold()  # 대소문자 무시 디스크 대비
                if key in seen:
                    self.show_error("출력 이름 충돌",
                                    f"출력 파일 이름이 겹칩니다:\n{seen[key]}\n{src}\n→ {dst}")
                    return
                seen[key] = src
        existing = [dst for _, dst in jobs if os.path.exists(dst)]
        if existing and not self.ask_overwrite(existing[0] if len(existing) == 1 else existing):
            return
        self._clear_result()
        self.cancel_event = threading.Event()
        self.thread = QThread(self)
        options = self.options()
        self.worker = ConversionWorker(jobs, options, self.cancel_event)
        self.worker.moveToThread(self.thread)
        self.thread.started.connect(self.worker.run)
        self.worker.progress.connect(self._on_progress)
        self.worker.completed.connect(self._on_completed)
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

    def _on_completed(self, results):
        self.last_results = results
        ok = [(src, r) for src, r, _ in results if r is not None]
        failed = [(src, err) for src, _, err in results if err is not None]
        if len(results) == 1:
            if ok:
                self._show_single_success(ok[0][1])
            else:
                self.status_label.setText("오류 발생")
                self._show_result("변환하지 못했습니다", failed[0][1], error=True)
                self.show_error("변환 오류", failed[0][1])
            return
        self.progress.setValue(1000)
        self.status_label.setText("변환 완료!" if not failed else f"완료 (실패 {len(failed)}개)")
        lines = []
        for src, r in ok[:6]:
            lines.append(f"✓ {os.path.basename(r.output_path)} · {human_size(r.input_size)} → "
                         f"{human_size(r.output_size)}" + (" ⚠" if r.truncated else ""))
        if len(ok) > 6:
            lines.append(f"… 외 {len(ok) - 6}개")
        for src, err in failed:
            lines.append(f"✗ {os.path.basename(src)}: {err}")
        if ok:
            before = sum(r.input_size for _, r in ok)
            after = sum(r.output_size for _, r in ok)
            lines.append(f"합계 {human_size(before)} → {human_size(after)} ({size_change(before, after)})")
        title = f"✓ {len(results)}개 중 {len(ok)}개 변환 완료" if ok else "모두 변환하지 못했습니다"
        self._show_result(title, "\n".join(lines), error=not ok)

    def _show_single_success(self, result):
        self.progress.setValue(1000)
        self.status_label.setText("변환 완료!")
        self._show_result(
            f"✓ {os.path.basename(result.output_path)} 생성 완료",
            f"{result.width}×{result.height} · {result.fps}fps · {result.duration_ms / 1000:.2f}초 · "
            f"프레임 {result.source_frames} → {result.output_frames}\n"
            f"{human_size(result.input_size)} → {human_size(result.output_size)} "
            f"({size_change(result.input_size, result.output_size)})\n"
            f"{display_path(result.output_path)}"
            + ("\n⚠ GIF 끝부분이 손상되어 일부 프레임만 변환했습니다." if result.truncated else ""),
            error=False)

    def _on_cancelled(self, results):
        self.last_results = results
        done = [r for _, r, _ in results if r is not None]
        self.status_label.setText(f"취소됨 ({len(done)}개는 변환 완료)" if done else "취소됨")

    def _on_thread_finished(self):
        self.thread.deleteLater()
        self.worker.deleteLater()
        self.thread = None
        self.worker = None
        self._update_state()
        if self._close_after_cancel:
            self.close()

    def _first_success(self):
        return next(((src, r) for src, r, _ in self.last_results if r is not None), None)

    def _on_preview(self):
        first = self._first_success()
        if first:
            try:
                self.open_preview(first[1].output_path, first[0])
            except Exception as e:  # 결과 파일이 그새 지워진 경우 등
                self.show_error("미리보기 오류", f"미리보기를 열 수 없습니다: {e}")

    def _on_reveal(self):
        first = self._first_success()
        if first:
            self.reveal(first[1].output_path)

    def _show_result(self, title, body, error):
        self.result_title.setText(title)
        self.result_body.setText(body)
        self.reveal_button.setVisible(not error)
        self.preview_button.setVisible(not error)
        self.result_panel.setProperty("error", error)
        self.result_panel.style().unpolish(self.result_panel)
        self.result_panel.style().polish(self.result_panel)
        self.result_panel.show()

    def _clear_result(self):
        self.last_results = []
        self.result_title.setText("")
        self.result_panel.hide()

    # --- 대화상자 / 종료 --------------------------------------------------------
    def _ask_overwrite(self, path):
        if isinstance(path, list):
            names = "\n".join(os.path.basename(p) for p in path[:5])
            more = f"\n… 외 {len(path) - 5}개" if len(path) > 5 else ""
            text = f"이미 있는 파일 {len(path)}개를 덮어씁니다.\n{names}{more}\n계속할까요?"
        else:
            text = f"'{os.path.basename(path)}' 파일이 이미 있습니다.\n덮어쓸까요?"
        return QMessageBox.question(self, "덮어쓰기 확인", text) == QMessageBox.Yes

    def _ask_quit(self):
        return QMessageBox.question(self, "종료 확인", "변환 중입니다. 취소하고 종료할까요?") == QMessageBox.Yes

    @staticmethod
    def _open_preview(lottie_path, gif_path):
        from preview import open_preview
        open_preview(lottie_path, gif_path)

    @staticmethod
    def _reveal_in_finder(path):
        if sys.platform == "darwin":
            subprocess.run(["open", "-R", path], check=False)
        else:
            subprocess.run(["xdg-open", os.path.dirname(os.path.abspath(path))], check=False)

    def closeEvent(self, event):
        if not self.is_busy():
            self.estimate_cancel.set()
            self._save_settings()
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
    paths = expand_inputs(sys.argv[1:])
    if paths:
        window.set_inputs(paths)
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
