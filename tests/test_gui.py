"""PySide6 GUI를 실제 Qt 이벤트 루프로 구동해 검증한다(화면 없이 offscreen 플랫폼, 대화상자는 주입).
"""
import json
import os
import threading
import time

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
QtCore = pytest.importorskip("PySide6.QtCore")
from PySide6.QtCore import QMimeData, QPointF, Qt, QUrl  # noqa: E402
from PySide6.QtGui import QDropEvent  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

import gui_converter  # noqa: E402
from gui_converter import MainWindow, display_dir, display_path, human_size  # noqa: E402
from test_gif2lottie import make_gif  # noqa: E402


@pytest.fixture(scope="session")
def qapp():
    return QApplication.instance() or QApplication([])


def make_settings(path):
    from PySide6.QtCore import QSettings
    return QSettings(str(path), QSettings.IniFormat)  # 사용자 실제 설정과 분리


@pytest.fixture
def win(qapp, tmp_path):
    calls = {"error": [], "overwrite": [], "quit": [], "reveal": [], "preview": []}
    answers = {"overwrite": True, "quit": True, "input": None, "output": None, "output_dir": None}

    def record(key, value):
        def f(*args):
            calls[key].append(args)
            return value() if callable(value) else value
        return f

    w = MainWindow(dialogs=dict(
        ask_overwrite=record("overwrite", lambda: answers["overwrite"]),
        ask_quit=record("quit", lambda: answers["quit"]),
        show_error=record("error", None),
        pick_input=lambda: answers["input"],
        pick_output=lambda suggested: answers["output"],
        pick_output_dir=lambda suggested: answers["output_dir"],
        reveal=record("reveal", None),
        open_preview=record("preview", None),
    ), settings=make_settings(tmp_path / "settings.ini"))
    w.calls, w.answers = calls, answers
    w.show()
    yield w
    if w.is_busy():
        w.cancel_event.set()
        wait_until(lambda: not w.is_busy())
    w._close_after_cancel = False
    w.close()


def wait_until(cond, timeout=30):
    deadline = time.time() + timeout
    while time.time() < deadline:
        QApplication.processEvents()
        if cond():
            QApplication.processEvents()
            return
        time.sleep(0.01)
    raise AssertionError("시간 초과")


def run_to_end(w):
    w.start_conversion()
    wait_until(lambda: not w.is_busy())


# --- 기본 흐름 ----------------------------------------------------------------

def test_initial_state(win):
    assert not win.convert_button.isEnabled()
    assert not win.output_button.isEnabled()
    assert win.cancel_button.isHidden() and win.result_panel.isHidden()
    assert win.options() == dict(width=None, colors=None, fps=None, embed_format="png",
                                 container="json", delta=True)
    assert win.width_spin.text() == "원본 크기"  # 최솟값 = 옵션 안 씀


def test_select_file_shows_preview_and_output_path(win, tmp_path):
    gif = make_gif(tmp_path / "pick.gif", n=5)
    win.answers["input"] = str(gif)
    win.drop_zone.clicked.emit()
    assert win.input_path == str(gif)
    assert win.output_path == str(tmp_path / "pick.json")
    assert win.convert_button.isEnabled()
    assert win.drop_zone.name.text() == "pick.gif"
    assert "40×30" in win.drop_zone.info.text() and "5프레임" in win.drop_zone.info.text()
    assert win.drop_zone.movie.isValid()


def test_select_cancelled_keeps_state(win):
    win.answers["input"] = ""
    win.drop_zone.clicked.emit()
    assert win.input_path is None and not win.convert_button.isEnabled()


def test_successful_conversion_with_options(win, tmp_path):
    gif = make_gif(tmp_path / "g.gif", n=6, durations=50)
    win.set_input(str(gif))
    win.width_spin.setValue(20)
    win.colors_spin.setValue(16)
    win.fps_spin.setValue(10)
    win.format_combo.setCurrentIndex(1)
    assert win.options() == dict(width=20, colors=16, fps=10, embed_format="webp",
                                 container="json", delta=True)
    win.start_conversion()
    assert win.is_busy()
    assert not win.convert_button.isEnabled() and not win.drop_zone.isEnabled()
    assert win.cancel_button.isVisible()
    wait_until(lambda: not win.is_busy())
    assert not win.calls["error"]
    data = json.load(open(tmp_path / "g.json"))
    assert (data["w"], data["fr"]) == (20, 10)
    assert data["assets"][0]["p"].startswith("data:image/webp")
    assert win.status_label.text() == "변환 완료!"
    assert win.result_panel.isVisible() and "g.json" in win.result_title.text()
    assert "20×15" in win.result_body.text()
    assert win.convert_button.isEnabled() and win.cancel_button.isHidden()
    win.reveal_button.click()
    assert win.calls["reveal"] == [(str(tmp_path / "g.json"),)]


def test_progress_updates_reach_ui(win, tmp_path):
    seen = []
    win.set_input(str(make_gif(tmp_path / "p.gif", n=30)))
    win.start_conversion()
    win.worker.progress.connect(lambda m, f: seen.append((m, f)))
    wait_until(lambda: not win.is_busy())
    assert seen and seen[-1][0].startswith("3/3")
    fractions = [f for _, f in seen]
    assert fractions == sorted(fractions) and fractions[-1] == pytest.approx(0.95)
    assert len([m for m, _ in seen if m.startswith("2/3")]) >= 10  # 진행률 바가 부드럽게 움직임


def test_spinbox_minimum_means_original(win):
    win.colors_spin.setValue(1)
    assert win.colors_spin.text() == "원본 색상" and win.options()["colors"] is None
    win.colors_spin.setValue(2)
    assert win.options()["colors"] == 2
    win.width_spin.setValue(99999)
    assert win.width_spin.value() == 4096  # 범위 제한


def test_change_output_path(win, tmp_path):
    win.set_input(str(make_gif(tmp_path / "o.gif")))
    win.answers["output"] = str(tmp_path / "custom")  # 확장자 없으면 .json 추가
    win.output_button.click()
    assert win.output_path == str(tmp_path / "custom.json")
    assert win.output_label.toolTip() == str(tmp_path / "custom.json")
    run_to_end(win)
    assert json.load(open(tmp_path / "custom.json"))["op"] == 4
    assert not (tmp_path / "o.json").exists()


# --- 드래그 앤 드롭 --------------------------------------------------------------

def drop(win, paths):
    mime = QMimeData()
    mime.setUrls([QUrl.fromLocalFile(str(p)) for p in paths])
    event = QDropEvent(QPointF(10, 10), Qt.CopyAction, mime, Qt.LeftButton, Qt.NoModifier)
    win.drop_zone.dropEvent(event)
    return event


def test_drop_gif(win, tmp_path):
    gif = make_gif(tmp_path / "dropped.gif")
    drop(win, [tmp_path / "x.txt", gif])
    assert win.input_path == str(gif)


def test_drop_non_gif_ignored(win, tmp_path):
    txt = tmp_path / "x.txt"
    txt.write_text("x")
    drop(win, [txt])
    assert win.input_path is None


# --- 오류 / 덮어쓰기 ---------------------------------------------------------------

def test_broken_gif_shows_error_and_recovers(win, tmp_path):
    bad = tmp_path / "bad.gif"
    bad.write_bytes(b"garbage")
    win.set_input(str(bad))
    assert "B" in win.drop_zone.info.text()  # 미리보기 불가해도 크기는 표시
    run_to_end(win)
    assert win.calls["error"] and win.calls["error"][0][0] == "변환 오류"
    assert win.status_label.text() == "오류 발생"
    assert win.result_panel.isVisible() and win.result_panel.property("error") is True
    assert win.reveal_button.isHidden()
    assert win.convert_button.isEnabled()


def test_overwrite_declined_keeps_existing_file(win, tmp_path):
    gif = make_gif(tmp_path / "ow.gif")
    (tmp_path / "ow.json").write_text("keep")
    win.answers["overwrite"] = False
    win.set_input(str(gif))
    win.start_conversion()
    assert win.calls["overwrite"] and not win.is_busy()
    assert (tmp_path / "ow.json").read_text() == "keep"


def test_overwrite_accepted(win, tmp_path):
    gif = make_gif(tmp_path / "ow2.gif")
    (tmp_path / "ow2.json").write_text("old")
    win.set_input(str(gif))
    run_to_end(win)
    assert json.load(open(tmp_path / "ow2.json"))["op"] == 4


# --- 취소 / 종료 --------------------------------------------------------------------

@pytest.fixture
def slow_convert(monkeypatch):
    """취소 신호가 올 때까지 기다리는 가짜 변환 (스레드 동작만 검증)."""
    state = {"started": threading.Event(), "event": None}

    def fake(inp, out, cancel_event=None, progress=None, **kw):
        state["event"] = cancel_event
        state["started"].set()
        assert cancel_event.wait(10), "취소 신호가 오지 않음"
        raise gui_converter.ConversionCancelled("취소")
    monkeypatch.setattr(gui_converter, "convert_gif_to_lottie", fake)
    return state


def test_cancel_button(win, tmp_path, slow_convert):
    win.set_input(str(make_gif(tmp_path / "c.gif")))
    win.start_conversion()
    assert slow_convert["started"].wait(5)
    win.cancel_button.click()
    assert not win.cancel_button.isEnabled()  # 중복 취소 방지
    wait_until(lambda: not win.is_busy())
    assert slow_convert["event"].is_set()
    assert win.status_label.text() == "취소됨"
    assert win.convert_button.isEnabled()


def test_real_cancel_leaves_no_files(win, tmp_path):
    from PIL import Image
    gif = tmp_path / "big.gif"
    frames = [Image.new("RGB", (600, 600), (i * 3 % 256, 0, 0)) for i in range(60)]
    frames[0].save(gif, save_all=True, append_images=frames[1:], duration=50)
    win.set_input(str(gif))
    win.start_conversion()
    wait_until(lambda: win.status_label.text().startswith("2/3"))
    win.cancel_conversion()
    wait_until(lambda: not win.is_busy())
    assert win.status_label.text() == "취소됨"
    assert sorted(os.listdir(tmp_path)) == ["big.gif"]


def test_close_while_busy_cancels_then_closes(win, tmp_path, slow_convert):
    win.set_input(str(make_gif(tmp_path / "q.gif")))
    win.start_conversion()
    assert slow_convert["started"].wait(5)
    win.close()  # 확인 → 취소 → 스레드 종료 후 창 닫힘
    assert win.calls["quit"] and win.isVisible()
    win.close()  # 취소 진행 중 다시 닫기를 눌러도 다시 묻지 않음
    assert len(win.calls["quit"]) == 1
    wait_until(lambda: not win.isVisible())
    assert slow_convert["event"].is_set() and not win.is_busy()


def test_close_declined_keeps_running(win, tmp_path, slow_convert):
    win.answers["quit"] = False
    win.set_input(str(make_gif(tmp_path / "q2.gif")))
    win.start_conversion()
    assert slow_convert["started"].wait(5)
    win.close()
    assert win.isVisible() and not win.cancel_event.is_set() and win.is_busy()
    win.cancel_conversion()
    wait_until(lambda: not win.is_busy())


def test_close_when_idle(win):
    win.close()
    assert not win.isVisible() and not win.calls["quit"]


def test_set_input_ignored_while_busy(win, tmp_path, slow_convert):
    first = make_gif(tmp_path / "first.gif")
    win.set_input(str(first))
    win.start_conversion()
    assert slow_convert["started"].wait(5)
    win.set_input(str(make_gif(tmp_path / "second.gif")))
    assert win.input_path == str(first)
    win.cancel_conversion()
    wait_until(lambda: not win.is_busy())


# --- 보조 함수 ---------------------------------------------------------------------

def test_display_helpers():
    home = os.path.expanduser("~")
    assert display_dir(os.path.join(home, "a", "b.json")) == os.path.join("~", "a")
    assert display_dir(os.path.join(home, "b.json")) == "~"
    assert display_dir("/opt/x/b.json") == "/opt/x"
    assert display_dir(home + "x/b.json") == home + "x"  # 이름만 비슷한 폴더는 그대로
    assert display_path(os.path.join(home, "a", "b.json")) == os.path.join("~", "a", "b.json")
    assert human_size(500) == "500 B" and human_size(2048) == "2.0 KB"
    assert human_size(5 * 1024 * 1024) == "5.0 MB"


def test_drop_zone_click_requires_press_inside(win):
    from PySide6.QtCore import QPoint
    from PySide6.QtTest import QTest
    clicks = []
    win.drop_zone.clicked.connect(lambda: clicks.append(1))
    center = win.drop_zone.rect().center()
    QTest.mouseRelease(win.drop_zone, Qt.LeftButton, Qt.NoModifier, center)  # release만 → 무시
    assert clicks == []
    QTest.mouseClick(win.drop_zone, Qt.LeftButton, Qt.NoModifier, center)  # 정상 클릭
    assert clicks == [1]
    QTest.mousePress(win.drop_zone, Qt.LeftButton, Qt.NoModifier, center)
    QTest.mouseRelease(win.drop_zone, Qt.LeftButton, Qt.NoModifier, QPoint(-50, -50))  # 밖에서 놓음
    assert clicks == [1]


def test_long_output_path_is_elided(win, tmp_path):
    deep = tmp_path / ("very_long_folder_name_" * 6)
    deep.mkdir()
    win.set_input(str(make_gif(deep / "clip.gif")))
    label = win.output_label
    assert label.fullText().endswith("clip.json")
    assert "…" in label.text() and label.text().endswith("clip.json")  # 파일명은 보이게
    assert label.toolTip() == str(deep / "clip.json")


def test_app_icon_assets_exist():
    from PySide6.QtGui import QIcon
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    assert os.path.exists(gui_converter.ICON_PATH)
    assert not QIcon(gui_converter.ICON_PATH).isNull()
    assert os.path.exists(os.path.join(root, "assets", "icon.icns"))  # setup.py iconfile


# --- 여러 파일 / 폴더 ----------------------------------------------------------------

def test_drop_folder_and_files_converts_all(win, tmp_path):
    folder = tmp_path / "gifs"
    folder.mkdir()
    a, b = make_gif(folder / "a.gif"), make_gif(folder / "b.gif", n=6)
    (folder / "readme.txt").write_text("x")
    c = make_gif(tmp_path / "c.gif")
    drop(win, [folder, c, a])  # 폴더 + 파일, a는 중복
    assert win.inputs == [str(a), str(b), str(c)]
    assert win.drop_zone.name.text() == "a.gif 외 2개" and "GIF 3개" in win.drop_zone.info.text()
    assert win.output_caption.text() == "저장 폴더" and win.output_label.fullText() == "각 GIF와 같은 폴더"
    assert win.convert_button.text() == "3개 변환"
    seen = []
    win.start_conversion()
    win.worker.progress.connect(lambda m, f: seen.append((m, f)))
    wait_until(lambda: not win.is_busy())
    assert (folder / "a.json").exists() and (folder / "b.json").exists() and (tmp_path / "c.json").exists()
    assert "3개 중 3개 변환 완료" in win.result_title.text() and "합계" in win.result_body.text()
    assert any(m.startswith("[2/3] b.gif") for m, _ in seen)
    fractions = [f for _, f in seen]
    assert fractions == sorted(fractions)
    win.preview_button.click()
    assert win.calls["preview"] == [(str(folder / "a.json"), str(a))]


def test_batch_output_folder_and_dotlottie(win, tmp_path):
    a, b = make_gif(tmp_path / "a.gif"), make_gif(tmp_path / "b.gif")
    out = tmp_path / "out"
    out.mkdir()
    win.set_inputs([str(a), str(b)])
    win.container_combo.setCurrentIndex(1)
    win.answers["output_dir"] = str(out)
    win.output_button.click()
    assert win.output_dir == str(out)
    run_to_end(win)
    assert sorted(os.listdir(out)) == ["a.lottie", "b.lottie"]


def test_batch_reports_failures_without_stopping(win, tmp_path):
    bad = tmp_path / "bad.gif"
    bad.write_bytes(b"garbage")
    good = make_gif(tmp_path / "good.gif")
    win.set_inputs([str(bad), str(good)])
    run_to_end(win)
    assert (tmp_path / "good.json").exists()
    assert "2개 중 1개" in win.result_title.text() and "✗ bad.gif" in win.result_body.text()
    assert win.status_label.text() == "완료 (실패 1개)"
    assert not win.calls["error"]  # 여러 개일 때는 오류마다 대화상자를 띄우지 않는다


def test_batch_name_collision_blocked(win, tmp_path):
    (tmp_path / "d1").mkdir()
    (tmp_path / "d2").mkdir()
    a, b = make_gif(tmp_path / "d1" / "x.gif"), make_gif(tmp_path / "d2" / "x.gif")
    win.set_inputs([str(a), str(b)])
    win.answers["output_dir"] = str(tmp_path)
    win.output_button.click()
    win.start_conversion()
    assert not win.is_busy() and win.calls["error"][0][0] == "출력 이름 충돌"


def test_batch_overwrite_asks_once(win, tmp_path):
    a, b = make_gif(tmp_path / "a.gif"), make_gif(tmp_path / "b.gif")
    (tmp_path / "a.json").write_text("old")
    (tmp_path / "b.json").write_text("old")
    win.answers["overwrite"] = False
    win.set_inputs([str(a), str(b)])
    win.start_conversion()
    assert len(win.calls["overwrite"]) == 1 and isinstance(win.calls["overwrite"][0][0], list)
    assert (tmp_path / "a.json").read_text() == "old"


def test_batch_cancel_keeps_finished_files(win, tmp_path, monkeypatch):
    real = gui_converter.convert_gif_to_lottie
    names = []

    def convert_then_cancel(src, dst, cancel_event=None, **kw):
        names.append(os.path.basename(src))
        if len(names) == 2:
            cancel_event.set()  # 두 번째 파일 도중 취소
        return real(src, dst, cancel_event=cancel_event, **kw)
    monkeypatch.setattr(gui_converter, "convert_gif_to_lottie", convert_then_cancel)
    gifs = [make_gif(tmp_path / f"{n}.gif") for n in "abc"]
    win.set_inputs([str(g) for g in gifs])
    run_to_end(win)
    assert win.status_label.text() == "취소됨 (1개는 변환 완료)"
    assert (tmp_path / "a.json").exists() and not (tmp_path / "b.json").exists()
    assert names == ["a.gif", "b.gif"]


# --- 저장 형식 / 미리보기 -----------------------------------------------------------

def test_container_switch_changes_extension(win, tmp_path):
    import zipfile
    gif = make_gif(tmp_path / "k.gif")
    win.set_input(str(gif))
    win.container_combo.setCurrentIndex(1)
    assert win.output_path == str(tmp_path / "k.lottie")
    win.answers["output"] = str(tmp_path / "named")
    win.output_button.click()
    assert win.output_path == str(tmp_path / "named.lottie")
    run_to_end(win)
    assert zipfile.is_zipfile(tmp_path / "named.lottie")
    assert "named.lottie" in win.result_title.text()
    win.container_combo.setCurrentIndex(0)
    assert win.output_path == str(tmp_path / "named.json")


def test_preview_button(win, tmp_path):
    gif = make_gif(tmp_path / "pv.gif")
    win.set_input(str(gif))
    run_to_end(win)
    assert win.preview_button.isVisible()
    win.preview_button.click()
    assert win.calls["preview"] == [(str(tmp_path / "pv.json"), str(gif))]


def test_preview_error_is_reported(win, tmp_path):
    def boom(*a):
        raise OSError("gone")
    win.open_preview = boom
    win.set_input(str(make_gif(tmp_path / "pe.gif")))
    run_to_end(win)
    win.preview_button.click()
    assert win.calls["error"][-1][0] == "미리보기 오류"


def test_real_preview_page_written(tmp_path, monkeypatch):
    import preview
    opened = []
    monkeypatch.setattr(preview, "PREVIEW_DIR", str(tmp_path / "pv"))
    monkeypatch.setattr(preview.webbrowser, "open", opened.append)
    gif = make_gif(tmp_path / "r.gif")
    out = tmp_path / "r.lottie"
    gui_converter.convert_gif_to_lottie(str(gif), str(out))
    MainWindow._open_preview(str(out), str(gif))
    assert opened and os.listdir(tmp_path / "pv")


# --- 설정 기억 ------------------------------------------------------------------------

def test_options_are_remembered(qapp, tmp_path):
    settings_path = tmp_path / "remember.ini"
    w = MainWindow(settings=make_settings(settings_path))
    w.width_spin.setValue(120)
    w.colors_spin.setValue(32)
    w.fps_spin.setValue(15)
    w.format_combo.setCurrentIndex(1)
    w.container_combo.setCurrentIndex(1)
    w.delta_check.setChecked(False)
    w.close()
    w2 = MainWindow(settings=make_settings(settings_path))
    assert w2.options() == dict(width=120, colors=32, fps=15, embed_format="webp",
                                container="lottie", delta=False)
    w2.close()


def test_corrupt_settings_fall_back_to_defaults(qapp, tmp_path):
    path = tmp_path / "bad.ini"
    path.write_text("[options]\nwidth=abc\ncontainer=zip\n")
    w = MainWindow(settings=make_settings(path))
    assert w.options()["width"] is None and w.options()["container"] == "json"
    w.close()


def test_input_dialog_starts_in_last_folder(win, tmp_path):
    sub = tmp_path / "last"
    sub.mkdir()
    gif = make_gif(sub / "x.gif")
    win.answers["input"] = [str(gif)]  # 여러 개 선택 대화상자 형태
    win.drop_zone.clicked.emit()
    assert win.inputs == [str(gif)] and win._last_dir("input") == str(sub)


# --- 예상 크기 ------------------------------------------------------------------------

def test_estimate_matches_actual_size(win, tmp_path):
    gif = make_gif(tmp_path / "es.gif", n=6)
    win.set_input(str(gif))
    wait_until(lambda: win.estimate_label.text() not in ("계산 중…", "-"))
    assert "약" not in win.estimate_label.text()  # 작은 GIF는 전부 인코딩 = 정확한 값
    run_to_end(win)
    size = os.path.getsize(tmp_path / "es.json")
    assert human_size(size) in win.estimate_label.text()


def test_estimate_updates_when_options_change(win, tmp_path):
    win.set_input(str(make_gif(tmp_path / "eo.gif", n=6)))
    wait_until(lambda: win.estimate_label.text() not in ("계산 중…", "-"))
    before = win.estimate_label.text()
    win.container_combo.setCurrentIndex(1)  # dotLottie는 base64가 없어 더 작다
    assert win.estimate_label.text() == "계산 중…"
    wait_until(lambda: win.estimate_label.text() not in ("계산 중…", before))
    assert win.estimate_label.text() != before


def test_estimate_for_broken_gif(win, tmp_path):
    bad = tmp_path / "eb.gif"
    bad.write_bytes(b"garbage")
    win.set_input(str(bad))
    wait_until(lambda: win.estimate_label.text() == "계산할 수 없음")


def test_stale_estimate_ignored(win, tmp_path):
    win.set_input(str(make_gif(tmp_path / "st.gif")))
    old = win.estimate_request
    win.estimate_request += 1  # 새 요청이 들어온 상황
    win._on_estimate_done(old, (1, 1, True))
    assert win.estimate_label.text() != "1 B (원본 대비 0.0% 증가)"


def test_estimate_finishing_during_debounce_is_ignored(win, tmp_path, monkeypatch):
    # 옵션을 바꾼 직후(디바운스 대기 중) 이전 옵션의 추정이 끝나도 표시하지 않는다
    win.set_input(str(make_gif(tmp_path / "db.gif")))
    wait_until(lambda: win.estimate_label.text() not in ("계산 중…", "-"))
    old_request = win.estimate_request
    win.width_spin.setValue(20)  # 디바운스 시작
    win._on_estimate_done(old_request, (1000, 1000, True))  # 이전 요청의 늦은 결과
    assert win.estimate_label.text() == "계산 중…"
    wait_until(lambda: win.estimate_label.text() != "계산 중…")
