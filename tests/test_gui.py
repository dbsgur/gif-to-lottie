"""GUI를 실제 Tk 이벤트 루프로 구동해 검증한다(대화상자는 주입한 함수로 대체)."""
import json
import os
import threading
import time

import pytest

tk = pytest.importorskip("tkinter")

from gui_converter import ConverterApp  # noqa: E402
from test_gif2lottie import make_gif  # noqa: E402


@pytest.fixture
def app():
    try:
        root = tk.Tk()
    except tk.TclError as e:
        pytest.skip(f"디스플레이 없음: {e}")
    root.withdraw()
    calls = {"info": [], "error": [], "overwrite": []}
    answer = {"overwrite": True}

    def ask(path):
        calls["overwrite"].append(path)
        return answer["overwrite"]

    a = ConverterApp(root, ask_overwrite=ask,
                     show_info=lambda t, m: calls["info"].append((t, m)),
                     show_error=lambda t, m: calls["error"].append((t, m)))
    a.calls, a.answer = calls, answer
    yield a
    try:
        root.destroy()
    except tk.TclError:
        pass  # 테스트에서 이미 창을 닫은 경우


def pump(app, timeout=30):
    """작업 스레드가 끝나고 결과가 UI에 반영될 때까지 Tk 이벤트를 처리한다."""
    deadline = time.time() + timeout
    while time.time() < deadline:
        app.root.update()
        if app.calls["info"] or app.calls["error"]:
            if not (app.worker and app.worker.is_alive()):
                app.root.update()
                return
        time.sleep(0.01)
    raise AssertionError("변환이 끝나지 않음")


def test_initial_state(app):
    assert str(app.convert_button["state"]) == "disabled"


def test_successful_conversion_with_options(app, tmp_path):
    gif = make_gif(tmp_path / "g.gif", n=6, durations=50)
    app.set_input(str(gif))
    assert str(app.convert_button["state"]) == "normal"
    app.width_entry.insert(0, "20")
    app.colors_entry.insert(0, "16")
    app.fps_entry.insert(0, "10")
    app.format_var.set("webp")
    app.start_conversion()
    # 변환 중에는 버튼이 비활성화되어 중복 실행을 막는다
    assert str(app.convert_button["state"]) == "disabled"
    pump(app)
    assert not app.calls["error"], app.calls["error"]
    title, msg = app.calls["info"][0]
    assert title == "성공" and "g.json" in msg and "용량" in msg
    data = json.load(open(tmp_path / "g.json"))
    assert (data["w"], data["fr"]) == (20, 10)
    assert data["assets"][0]["p"].startswith("data:image/webp")
    assert app.status_label["text"] == "변환 완료!"
    assert str(app.convert_button["state"]) == "normal"
    assert str(app.select_button["state"]) == "normal"


def test_worker_never_touches_tk(app, tmp_path, monkeypatch):
    """작업 스레드에서 위젯 메서드가 호출되면 실패시킨다."""
    main_thread = threading.current_thread()
    original = app.status_label.config

    def guarded(*a, **kw):
        assert threading.current_thread() is main_thread, "Tk 위젯을 작업 스레드에서 호출함"
        return original(*a, **kw)

    monkeypatch.setattr(app.status_label, "config", guarded)
    app.set_input(str(make_gif(tmp_path / "th.gif")))
    app.start_conversion()
    pump(app)
    assert app.calls["info"]


def test_non_numeric_option_shows_error(app, tmp_path):
    app.set_input(str(make_gif(tmp_path / "n.gif")))
    app.width_entry.insert(0, "abc")
    app.start_conversion()
    assert app.calls["error"] and app.calls["error"][0][0] == "입력 오류"
    assert app.worker is None
    assert not os.path.exists(tmp_path / "n.json")


def test_out_of_range_option_shows_error(app, tmp_path):
    app.set_input(str(make_gif(tmp_path / "r.gif")))
    app.colors_entry.insert(0, "999")
    app.start_conversion()
    pump(app)
    assert "색상 수" in app.calls["error"][0][1]
    assert str(app.convert_button["state"]) == "normal"


def test_overwrite_declined_keeps_existing_file(app, tmp_path):
    gif = make_gif(tmp_path / "o.gif")
    (tmp_path / "o.json").write_text("keep")
    app.answer["overwrite"] = False
    app.set_input(str(gif))
    app.start_conversion()
    assert app.calls["overwrite"]
    assert app.worker is None
    assert (tmp_path / "o.json").read_text() == "keep"


def test_overwrite_accepted(app, tmp_path):
    gif = make_gif(tmp_path / "o2.gif")
    (tmp_path / "o2.json").write_text("old")
    app.set_input(str(gif))
    app.start_conversion()
    pump(app)
    assert json.load(open(tmp_path / "o2.json"))["op"] == 4


def test_broken_gif_shows_error_and_recovers(app, tmp_path):
    bad = tmp_path / "bad.gif"
    bad.write_bytes(b"garbage")
    app.set_input(str(bad))
    app.start_conversion()
    pump(app)
    assert app.calls["error"][0][0] == "변환 오류"
    assert app.status_label["text"] == "오류 발생"
    assert str(app.convert_button["state"]) == "normal"


def test_close_during_conversion_cancels(app, tmp_path, monkeypatch):
    import gui_converter
    from gif2lottie import ConversionCancelled
    started = threading.Event()
    seen = {}

    def slow_convert(inp, out, cancel_event=None, progress=None, **kw):
        seen["event"] = cancel_event
        started.set()
        assert cancel_event.wait(10), "취소 신호가 오지 않음"
        raise ConversionCancelled("취소")
    monkeypatch.setattr(gui_converter, "convert_gif_to_lottie", slow_convert)
    app.ask_quit = lambda: True
    app.set_input(str(make_gif(tmp_path / "q.gif")))
    app.start_conversion()
    assert started.wait(5)
    worker = app.worker
    assert not worker.daemon
    app.on_close()  # 창 닫기 → 취소 후 종료
    worker.join(5)
    assert not worker.is_alive() and seen["event"].is_set()


def test_close_declined_keeps_running(app, tmp_path, monkeypatch):
    import gui_converter
    release = threading.Event()

    def slow_convert(inp, out, cancel_event=None, progress=None, **kw):
        release.wait(10)
        raise gui_converter.ConversionError("stop")
    monkeypatch.setattr(gui_converter, "convert_gif_to_lottie", slow_convert)
    app.ask_quit = lambda: False
    app.set_input(str(make_gif(tmp_path / "q2.gif")))
    app.start_conversion()
    app.on_close()
    assert not app.cancel_event.is_set()
    assert app.root.winfo_exists()
    release.set()
    pump(app)


def test_reentrant_close_is_harmless(app, tmp_path, monkeypatch):
    import gui_converter
    release = threading.Event()

    def slow_convert(inp, out, cancel_event=None, progress=None, **kw):
        cancel_event.wait(10)
        raise gui_converter.ConversionCancelled("x")
    monkeypatch.setattr(gui_converter, "convert_gif_to_lottie", slow_convert)

    def ask_quit_and_click_close_again():
        app.on_close()  # 대화상자 표시 중 닫기 버튼이 또 눌림
        return True
    app.ask_quit = ask_quit_and_click_close_again
    app.set_input(str(make_gif(tmp_path / "rc.gif")))
    app.start_conversion()
    worker = app.worker
    app.on_close()  # TclError 없이 한 번만 닫혀야 한다
    worker.join(5)
    assert not worker.is_alive()


def test_display_dir_abbreviates_home(tmp_path):
    from gui_converter import display_dir
    home = os.path.expanduser("~")
    assert display_dir(os.path.join(home, "a", "b.json")) == os.path.join("~", "a")
    assert display_dir(os.path.join(home, "b.json")) == "~"
    assert display_dir("/opt/x/b.json") == "/opt/x"
    assert display_dir(home + "x/b.json") == home + "x"  # 이름만 비슷한 폴더는 그대로
