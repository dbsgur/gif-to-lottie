import base64
import io
import json
import os
import stat

import pytest
from PIL import Image, ImageChops, ImageSequence

import convert
from gif2lottie import ConversionError, convert_gif_to_lottie, default_output_path

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SAMPLE_GIF = os.path.join(ROOT, "test.gif")

COLORS = [(255, 0, 0), (0, 200, 0), (0, 0, 255), (255, 255, 0), (0, 255, 255), (128, 0, 128)]


def make_gif(path, n=4, size=(40, 30), durations=100, transparent=False, same=False):
    frames = []
    for i in range(n):
        color = COLORS[0 if same else i % len(COLORS)]
        im = Image.new("RGBA", size, (0, 0, 0, 0) if transparent else (255, 255, 255, 255))
        # 프레임마다 위치가 다른 사각형 (same=True면 모든 프레임 동일)
        x = 0 if same else (i * 5) % (size[0] - 10)
        im.paste(Image.new("RGBA", (10, 10), color + (255,)), (x, 5))
        frames.append(im)
    frames[0].save(path, save_all=True, append_images=frames[1:], duration=durations,
                   loop=0, disposal=2, optimize=False)
    return path


def load(path):
    with open(path) as fp:
        return json.load(fp)


def decode_asset(asset):
    header, b64 = asset["p"].split(",", 1)
    return Image.open(io.BytesIO(base64.b64decode(b64))).convert("RGBA")


def source_frames(path):
    with Image.open(path) as im:
        out = []
        for f in ImageSequence.Iterator(im):
            ms = f.info.get("duration") or 0
            out.append((f.convert("RGBA"), ms if ms > 10 else 100))
        return out


def frame_at(data, k):
    """lottie 프레임 k의 화면: 보이는 레이어를 아래(목록 뒤쪽)부터 위치에 맞춰 덧그린다."""
    visible = [l for l in data["layers"] if l["ip"] <= k < l["op"]]
    assert visible, f"frame {k}: 보이는 레이어가 없음"
    canvas = Image.new("RGBA", (data["w"], data["h"]), (0, 0, 0, 0))
    for layer in reversed(visible):
        asset = next(a for a in data["assets"] if a["id"] == layer["refId"])
        x, y = layer["ks"]["p"]["k"][:2]
        canvas.alpha_composite(decode_asset(asset), dest=(int(x), int(y)))
    return canvas


def expected_at(src, fr, k):
    t = (k + 0.5) * 1000 / fr
    acc = 0
    for im, ms in src:
        acc += ms
        if acc > t:
            return im
    return src[-1][0]


def same_pixels(a, b):
    def norm(im):  # 완전 투명 픽셀의 RGB는 무시
        mask = im.getchannel("A").point(lambda v: 255 if v else 0)
        return Image.composite(im, Image.new("RGBA", im.size, (0, 0, 0, 0)), mask)
    return ImageChops.difference(norm(a), norm(b)).getbbox(alpha_only=False) is None


def assert_valid_timeline(data):
    """모든 프레임에서 맨 아래 레이어가 화면 전체를 덮는 키프레임이고, 레이어가 빈틈없이 이어진다."""
    assert data["ip"] == 0 and data["op"] >= 1
    ids = {a["id"]: a for a in data["assets"]}
    for l in data["layers"]:
        assert l["ty"] == 2 and l["refId"] in ids and 0 <= l["ip"] < l["op"] <= data["op"]
    for k in range(int(data["op"])):
        visible = [l for l in data["layers"] if l["ip"] <= k < l["op"]]
        assert visible, f"frame {k}: 빈 구간"
        bottom = visible[-1]
        asset = ids[bottom["refId"]]
        assert bottom["ks"]["p"]["k"][:2] == [0, 0] and (asset["w"], asset["h"]) == (data["w"], data["h"])
        keys = [l for l in visible if (ids[l["refId"]]["w"], ids[l["refId"]]["h"]) == (data["w"], data["h"])
                and l["ks"]["p"]["k"][:2] == [0, 0] and l["nm"].endswith("key")]
        assert len(keys) == 1, f"frame {k}: 키프레임이 정확히 하나 보여야 한다"
        starts = [l["ip"] for l in visible]
        assert starts == sorted(starts, reverse=True), "나중에 시작한 레이어가 위(목록 앞)에 있어야 한다"
    for a in data["assets"]:
        assert a["p"].startswith("data:image/"), "외부 파일 참조 없이 임베드되어야 한다"
        assert a.get("e") == 1


# --- 정상 변환 ---------------------------------------------------------------

def test_sample_gif_is_lossless_and_timed_correctly(tmp_path):
    out = tmp_path / "out.json"
    res = convert_gif_to_lottie(SAMPLE_GIF, str(out))
    data = load(out)
    src = source_frames(SAMPLE_GIF)
    assert (data["w"], data["h"]) == src[0][0].size
    assert res.source_frames == len(src) == res.output_frames  # 프레임 손실 없음
    assert_valid_timeline(data)
    # 전체 재생 시간 보존 (1프레임 오차 이내)
    assert abs(data["op"] / data["fr"] * 1000 - sum(ms for _, ms in src)) <= 1000 / data["fr"]
    for k in range(int(data["op"])):
        assert same_pixels(frame_at(data, k), expected_at(src, data["fr"], k)), f"frame {k}"


def test_basic_synthetic(tmp_path):
    gif = make_gif(tmp_path / "a.gif", n=5, durations=100)
    res = convert_gif_to_lottie(str(gif), str(tmp_path / "a.json"))
    data = load(tmp_path / "a.json")
    assert data["fr"] == 10 and data["op"] == 5
    assert (data["w"], data["h"]) == (40, 30)
    assert res.output_frames == 5 and res.unique_images == 5
    assert_valid_timeline(data)
    src = source_frames(str(gif))
    for k in range(5):
        assert same_pixels(frame_at(data, k), src[k][0])


def test_transparency_preserved(tmp_path):
    gif = make_gif(tmp_path / "t.gif", n=3, transparent=True)
    convert_gif_to_lottie(str(gif), str(tmp_path / "t.json"))
    data = load(tmp_path / "t.json")
    img = frame_at(data, 0)
    assert img.getpixel((39, 29))[3] == 0  # 배경은 투명
    assert img.getpixel((2, 7)) == (255, 0, 0, 255)  # 사각형은 불투명 빨강
    src = source_frames(str(gif))
    for k in range(3):
        assert same_pixels(frame_at(data, k), src[k][0])


def test_variable_durations(tmp_path):
    gif = make_gif(tmp_path / "v.gif", n=3, durations=[500, 100, 250])
    res = convert_gif_to_lottie(str(gif), str(tmp_path / "v.json"), delta=False)
    data = load(tmp_path / "v.json")
    assert res.duration_ms == 850
    layers = sorted(data["layers"], key=lambda l: l["ip"])
    spans = [(l["op"] - l["ip"]) / data["fr"] for l in layers]
    assert spans == pytest.approx([0.5, 0.1, 0.25], abs=1 / data["fr"])
    # 델타 모드에서도 각 시각에 보이는 화면은 같아야 한다
    convert_gif_to_lottie(str(gif), str(tmp_path / "vd.json"))
    delta = load(tmp_path / "vd.json")
    for k in range(int(data["op"])):
        assert same_pixels(frame_at(delta, k), frame_at(data, k)), k


def test_zero_delay_treated_as_100ms(tmp_path):
    gif = make_gif(tmp_path / "z.gif", n=3, durations=0)
    res = convert_gif_to_lottie(str(gif), str(tmp_path / "z.json"))
    assert res.duration_ms == 300


def test_fps_reduction_keeps_duration(tmp_path):
    gif = make_gif(tmp_path / "f.gif", n=30, durations=20)  # 50fps, 0.6초
    res = convert_gif_to_lottie(str(gif), str(tmp_path / "f.json"), fps=10)
    data = load(tmp_path / "f.json")
    assert data["fr"] == 10 and data["op"] == 6
    assert res.output_frames == 6 < res.source_frames
    assert_valid_timeline(data)


def test_width_resize_keeps_aspect(tmp_path):
    gif = make_gif(tmp_path / "w.gif", size=(40, 30))
    res = convert_gif_to_lottie(str(gif), str(tmp_path / "w.json"), width=20)
    data = load(tmp_path / "w.json")
    assert (data["w"], data["h"]) == (20, 15) == (res.width, res.height)
    assert frame_at(data, 0).size == (20, 15)
    for a in data["assets"]:  # 키프레임은 전체 크기, 델타는 그보다 작다
        assert a["w"] <= 20 and a["h"] <= 15
    assert (data["assets"][0]["w"], data["assets"][0]["h"]) == (20, 15)


def test_colors_option_limits_palette(tmp_path):
    out = tmp_path / "c.json"
    convert_gif_to_lottie(SAMPLE_GIF, str(out), colors=8)
    data = load(out)
    for a in data["assets"][:5]:
        assert len(decode_asset(a).getcolors(1 << 16)) <= 8
    assert os.path.getsize(out) < 400_000


def test_webp_format(tmp_path):
    gif = make_gif(tmp_path / "p.gif", n=3)
    convert_gif_to_lottie(str(gif), str(tmp_path / "p.json"), embed_format="webp")
    data = load(tmp_path / "p.json")
    assert all(a["p"].startswith("data:image/webp;base64,") for a in data["assets"])
    src = source_frames(str(gif))
    for k in range(3):
        assert same_pixels(frame_at(data, k), src[k][0])


def test_identical_frames_are_deduplicated(tmp_path):
    gif = make_gif(tmp_path / "s.gif", n=4, same=True, durations=[100, 200, 300, 400])
    res = convert_gif_to_lottie(str(gif), str(tmp_path / "s.json"))
    data = load(tmp_path / "s.json")
    assert res.unique_images == len(data["assets"]) == 1
    assert_valid_timeline(data)


def test_single_frame_gif(tmp_path):
    gif = tmp_path / "one.gif"
    Image.new("RGB", (8, 8), (10, 20, 30)).save(gif)
    res = convert_gif_to_lottie(str(gif), str(tmp_path / "one.json"))
    data = load(tmp_path / "one.json")
    assert res.source_frames == 1 and len(data["layers"]) == 1
    assert_valid_timeline(data)
    assert frame_at(data, 0).getpixel((0, 0)) == (10, 20, 30, 255)


def test_output_readable_by_lottie_library(tmp_path):
    from lottie.importers.core import import_lottie
    gif = make_gif(tmp_path / "l.gif")
    convert_gif_to_lottie(str(gif), str(tmp_path / "l.json"))
    anim = import_lottie(str(tmp_path / "l.json"))
    assert anim.width == 40 and len(anim.layers) == 4


def test_output_file_permissions_are_normal(tmp_path):
    gif = make_gif(tmp_path / "perm.gif")
    out = tmp_path / "perm.json"
    convert_gif_to_lottie(str(gif), str(out))
    mode = stat.S_IMODE(os.stat(out).st_mode)
    assert mode & stat.S_IRGRP, oct(mode)  # mkstemp 기본값 0600이 아니어야 함


def test_overwrites_existing_output_and_leaves_no_temp_files(tmp_path):
    gif = make_gif(tmp_path / "o.gif")
    out = tmp_path / "o.json"
    out.write_text("old")
    convert_gif_to_lottie(str(gif), str(out))
    assert load(out)["op"] == 4
    assert sorted(os.listdir(tmp_path)) == ["o.gif", "o.json"]


def test_progress_callback(tmp_path):
    msgs = []
    gif = make_gif(tmp_path / "pr.gif")
    convert_gif_to_lottie(str(gif), str(tmp_path / "pr.json"), progress=msgs.append)
    assert msgs[0].startswith("1/3") and msgs[-1].startswith("3/3")


def test_default_output_path():
    assert default_output_path("/a/b/anim.gif") == "/a/b/anim.json"


# --- 오류 처리 ----------------------------------------------------------------

def test_missing_input(tmp_path):
    with pytest.raises(ConversionError, match="찾을 수 없습니다"):
        convert_gif_to_lottie(str(tmp_path / "nope.gif"), str(tmp_path / "x.json"))


def test_non_gif_input(tmp_path):
    png = tmp_path / "x.gif"
    Image.new("RGB", (4, 4)).save(png, format="PNG")
    with pytest.raises(ConversionError, match="GIF 파일이 아닙니다"):
        convert_gif_to_lottie(str(png), str(tmp_path / "x.json"))


def test_garbage_input(tmp_path):
    bad = tmp_path / "bad.gif"
    bad.write_bytes(b"not an image at all")
    with pytest.raises(ConversionError):
        convert_gif_to_lottie(str(bad), str(tmp_path / "bad.json"))
    assert not (tmp_path / "bad.json").exists()


def test_truncated_gif_uses_readable_frames(tmp_path):
    gif = make_gif(tmp_path / "tr.gif", n=6)
    raw = gif.read_bytes()
    gif.write_bytes(raw[: int(len(raw) * 0.7)])
    res = convert_gif_to_lottie(str(gif), str(tmp_path / "tr.json"))
    assert 1 <= res.source_frames < 6
    assert_valid_timeline(load(tmp_path / "tr.json"))


@pytest.mark.parametrize("kwargs", [
    dict(width=0), dict(width=-5), dict(width=5000),
    dict(colors=1), dict(colors=300),
    dict(fps=0), dict(fps=61),
    dict(embed_format="jpg"),
])
def test_invalid_options(tmp_path, kwargs):
    gif = make_gif(tmp_path / "i.gif")
    with pytest.raises(ConversionError):
        convert_gif_to_lottie(str(gif), str(tmp_path / "i.json"), **kwargs)


def test_output_same_as_input_rejected(tmp_path):
    gif = make_gif(tmp_path / "same.gif")
    with pytest.raises(ConversionError, match="같습니다"):
        convert_gif_to_lottie(str(gif), str(gif))
    assert Image.open(gif).format == "GIF"  # 원본 보존


def test_missing_output_dir(tmp_path):
    gif = make_gif(tmp_path / "d.gif")
    with pytest.raises(ConversionError, match="출력 폴더"):
        convert_gif_to_lottie(str(gif), str(tmp_path / "no" / "d.json"))


# --- CLI --------------------------------------------------------------------

def test_cli_default_output(tmp_path, capsys):
    gif = make_gif(tmp_path / "cli.gif")
    assert convert.main([str(gif), "-q"]) == 0
    assert load(tmp_path / "cli.json")["op"] == 4
    assert "변환 완료" in capsys.readouterr().out


def test_cli_options(tmp_path):
    gif = make_gif(tmp_path / "cli2.gif", n=10, durations=20)
    out = tmp_path / "r.json"
    rc = convert.main([str(gif), "-o", str(out), "--width", "20", "--colors", "16",
                       "--fps", "25", "--format", "webp", "-q"])
    assert rc == 0
    data = load(out)
    assert (data["w"], data["fr"]) == (20, 25)


def test_cli_error_exit_code(tmp_path, capsys):
    assert convert.main([str(tmp_path / "missing.gif")]) == 1
    assert "오류" in capsys.readouterr().err


# --- 리뷰에서 발견된 문제의 회귀 테스트 -------------------------------------------

def make_gradient_gif(path, n=3, size=(60, 60)):
    """많은 색 + 투명 배경 원형 GIF (양자화 시 알파가 망가지는지 확인용)"""
    frames = []
    for i in range(n):
        im = Image.new("RGBA", size, (0, 0, 0, 0))
        for y in range(size[1]):
            for x in range(size[0]):
                if (x - 30) ** 2 + (y - 30) ** 2 < 25 ** 2:
                    im.putpixel((x, y), ((x * 4 + i * 20) % 256, (y * 4) % 256, (x + y) % 256, 255))
        frames.append(im)
    frames[0].save(path, save_all=True, append_images=frames[1:], duration=100, loop=0, disposal=2)
    return path


@pytest.mark.parametrize("kwargs", [dict(colors=2), dict(colors=4), dict(width=30), dict(width=90)])
def test_quantize_and_resize_keep_alpha_binary(tmp_path, kwargs):
    gif = make_gradient_gif(tmp_path / "grad.gif")
    convert_gif_to_lottie(str(gif), str(tmp_path / "g.json"), **kwargs)
    data = load(tmp_path / "g.json")
    src = source_frames(str(gif))[0][0]
    img = frame_at(data, 0)
    if img.size != src.size:
        src = src.resize(img.size, Image.LANCZOS)
    alpha_values = {v for _, v in img.getchannel("A").getcolors(256)}
    assert alpha_values <= {0, 255}, alpha_values
    # 원본에서 확실히 불투명한(>=128) 픽셀이 투명해지면 안 되고, 그 반대도 안 된다
    s_a, o_a = src.getchannel("A"), img.getchannel("A")
    w, h = img.size
    flipped = sum(1 for y in range(h) for x in range(w)
                  if (s_a.getpixel((x, y)) >= 128) != (o_a.getpixel((x, y)) == 255))
    assert flipped == 0
    if "colors" in kwargs:
        opaque_colors = {c for _, c in img.getcolors(1 << 16) if c[3] == 255}
        assert len(opaque_colors) <= kwargs["colors"]


def test_symlink_to_input_as_output_rejected(tmp_path):
    gif = make_gif(tmp_path / "real.gif")
    link = tmp_path / "link.json"
    link.symlink_to(gif)
    with pytest.raises(ConversionError, match="같습니다"):
        convert_gif_to_lottie(str(gif), str(link))
    assert Image.open(gif).format == "GIF"


def test_case_insensitive_same_file_rejected(tmp_path):
    gif = make_gif(tmp_path / "case.gif")
    upper = tmp_path / "CASE.GIF"
    if not upper.exists():
        pytest.skip("대소문자 구분 파일시스템")
    with pytest.raises(ConversionError, match="같습니다"):
        convert_gif_to_lottie(str(gif), str(upper))
    assert Image.open(gif).format == "GIF"


def test_symlinked_output_updates_target(tmp_path):
    gif = make_gif(tmp_path / "s.gif")
    target = tmp_path / "target.json"
    target.write_text("old")
    link = tmp_path / "link.json"
    link.symlink_to(target)
    convert_gif_to_lottie(str(gif), str(link))
    assert link.is_symlink()
    assert load(target)["op"] == 4


def test_input_size_reported_correctly(tmp_path):
    gif = make_gif(tmp_path / "sz.gif")
    res = convert_gif_to_lottie(str(gif), str(tmp_path / "sz.json"))
    assert res.input_size == os.path.getsize(gif)


def test_too_large_output_rejected(tmp_path):
    gif = tmp_path / "tall.gif"
    Image.new("RGB", (1, 3000), (1, 2, 3)).save(gif)
    with pytest.raises(ConversionError, match="너무 큽니다"):
        convert_gif_to_lottie(str(gif), str(tmp_path / "tall.json"), width=100)


def test_unexpected_pillow_error_is_wrapped(tmp_path, monkeypatch):
    import gif2lottie

    def boom(*a, **kw):
        raise ValueError("encoder exploded")
    monkeypatch.setattr(gif2lottie, "_encode", boom)
    gif = make_gif(tmp_path / "e.gif")
    with pytest.raises(ConversionError, match="encoder exploded"):
        convert_gif_to_lottie(str(gif), str(tmp_path / "e.json"))
    assert sorted(os.listdir(tmp_path)) == ["e.gif"]


def test_webp_dimension_limit_cli_message(tmp_path, capsys):
    gif = tmp_path / "long.gif"
    Image.new("RGB", (1, 3000)).save(gif)
    # 3000px 세로는 허용 범위지만 width 지정 시 상한 초과 → traceback 없이 오류 메시지
    assert convert.main([str(gif), "--width", "8", "--format", "webp", "-q"]) == 1
    assert "오류" in capsys.readouterr().err


def test_cancel_leaves_no_files(tmp_path):
    import threading
    from gif2lottie import ConversionCancelled
    gif = make_gif(tmp_path / "c.gif")
    out = tmp_path / "c.json"
    out.write_text("keep")
    ev = threading.Event()
    ev.set()
    with pytest.raises(ConversionCancelled):
        convert_gif_to_lottie(str(gif), str(out), cancel_event=ev)
    assert out.read_text() == "keep"
    assert sorted(os.listdir(tmp_path)) == ["c.gif", "c.json"]


def test_cancel_during_save_removes_temp(tmp_path, monkeypatch):
    import threading
    import gif2lottie
    from gif2lottie import ConversionCancelled
    ev = threading.Event()
    real_serialize = gif2lottie._serialize

    def serialize_then_cancel(*args):
        data = real_serialize(*args)
        ev.set()  # 저장 도중 창을 닫은 상황
        return data
    monkeypatch.setattr(gif2lottie, "_serialize", serialize_then_cancel)
    gif = make_gif(tmp_path / "c2.gif")
    with pytest.raises(ConversionCancelled):
        convert_gif_to_lottie(str(gif), str(tmp_path / "c2.json"), cancel_event=ev)
    assert sorted(os.listdir(tmp_path)) == ["c2.gif"]


def test_truncated_flag_and_warning(tmp_path):
    gif = make_gif(tmp_path / "tr2.gif", n=6)
    raw = gif.read_bytes()
    gif.write_bytes(raw[: int(len(raw) * 0.7)])
    res = convert_gif_to_lottie(str(gif), str(tmp_path / "tr2.json"))
    assert res.truncated and "손상" in res.summary()
    ok = convert_gif_to_lottie(str(make_gif(tmp_path / "ok.gif")), str(tmp_path / "ok.json"))
    assert not ok.truncated and "손상" not in ok.summary()


def test_total_duration_rounds_half_up(tmp_path):
    gif = make_gif(tmp_path / "rd.gif", n=2, durations=[110, 20])
    convert_gif_to_lottie(str(gif), str(tmp_path / "rd.json"))
    data = load(tmp_path / "rd.json")
    assert data["fr"] == 50 and data["op"] == 7  # 130ms * 50fps = 6.5 → 7


# --- 2차 리뷰 회귀 테스트 -----------------------------------------------------------

def test_huge_gif_rejected_before_decoding(tmp_path, monkeypatch):
    import gif2lottie
    gif = tmp_path / "huge.gif"
    Image.new("P", (5000, 10)).save(gif)
    called = []
    monkeypatch.setattr(gif2lottie, "_parse_frames", lambda *a, **k: called.append(1))
    with pytest.raises(ConversionError, match="너무 큽니다"):
        convert_gif_to_lottie(str(gif), str(tmp_path / "huge.json"))
    assert not called, "프레임 디코딩 전에 거부해야 한다"


def test_cancel_during_frame_reading(tmp_path, monkeypatch):
    import threading
    import gif2lottie
    from gif2lottie import ConversionCancelled
    ev = threading.Event()
    real = gif2lottie._decode_frame
    decoded = []

    def decode_then_cancel(*args):
        decoded.append(1)
        ev.set()  # 첫 프레임을 디코딩하는 중에 취소
        return real(*args)
    monkeypatch.setattr(gif2lottie, "_decode_frame", decode_then_cancel)
    gif = make_gif(tmp_path / "cr.gif", n=5)
    with pytest.raises(ConversionCancelled):
        convert_gif_to_lottie(str(gif), str(tmp_path / "cr.json"), cancel_event=ev)
    assert len(decoded) == 1, "다음 프레임으로 넘어가기 전에 멈춰야 한다"
    assert sorted(os.listdir(tmp_path)) == ["cr.gif"]


@pytest.mark.parametrize("suffix", ["", "/"])
def test_output_is_directory(tmp_path, suffix):
    gif = make_gif(tmp_path / "d.gif")
    (tmp_path / "outdir").mkdir()
    with pytest.raises(ConversionError, match="폴더입니다"):
        convert_gif_to_lottie(str(gif), str(tmp_path / "outdir") + suffix)


def test_missing_dir_message_names_real_missing_dir(tmp_path):
    gif = make_gif(tmp_path / "m.gif")
    link = tmp_path / "dangling.json"
    link.symlink_to(tmp_path / "nowhere" / "x.json")
    with pytest.raises(ConversionError, match="nowhere"):
        convert_gif_to_lottie(str(gif), str(link))


def test_symlink_loop_output_rejected(tmp_path):
    gif = make_gif(tmp_path / "l.gif")
    a, b = tmp_path / "loop1", tmp_path / "loop2"
    a.symlink_to(b)
    b.symlink_to(a)
    with pytest.raises(ConversionError, match="심볼릭 링크"):
        convert_gif_to_lottie(str(gif), str(a))
    assert a.is_symlink()


def test_lossy_palette_not_wasted_on_transparent_area(tmp_path):
    # 큰 투명 캔버스 위 작은 그라데이션: 팔레트가 그림 색에 쓰여야 한다
    size = (200, 200)
    im = Image.new("RGBA", size, (0, 0, 0, 0))
    for y in range(80, 120):
        for x in range(80, 120):
            im.putpixel((x, y), ((x - 80) * 6, (y - 80) * 6, 128, 255))
    gif = tmp_path / "sp.gif"
    im.save(gif)
    convert_gif_to_lottie(str(gif), str(tmp_path / "sp.json"), colors=4)
    out = frame_at(load(tmp_path / "sp.json"), 0)
    visible = {out.getpixel((x, y))[:3] for y in range(80, 120) for x in range(80, 120)}
    assert len(visible) == 3  # 4색 = 투명 1 + 그림 3


def test_progress_messages_are_strings_with_fraction(tmp_path):
    from gif2lottie import Progress
    msgs = []
    convert_gif_to_lottie(str(make_gif(tmp_path / "pg.gif", n=40)), str(tmp_path / "pg.json"),
                          progress=msgs.append)
    assert all(isinstance(m, Progress) and isinstance(m, str) for m in msgs)
    fractions = [m.fraction for m in msgs]
    assert fractions == sorted(fractions) and 0 <= fractions[0] and fractions[-1] <= 1
    assert [m.stage for m in msgs][0] == 1 and msgs[-1].stage == 3
    assert str(Progress(2, "x", 3, 6)) == "2/3: x"


# --- 브라우저와 같은 프레임 합성 --------------------------------------------------------

def _lzw_block(im):
    """P 모드 이미지를 Pillow로 GIF 인코딩해 (색상표, LZW 데이터 블록)만 꺼낸다."""
    buf = io.BytesIO()
    im.save(buf, "GIF")
    d = buf.getvalue()
    table = d[13:13 + (3 << ((d[10] & 7) + 1))]
    pos = 13 + len(table)
    while d[pos] == 0x21:  # 확장 블록 건너뛰기
        pos += 2
        while d[pos]:
            pos += d[pos] + 1
        pos += 1
    packed = d[pos + 9]
    pos += 10
    if packed & 0x80:
        n = 3 << ((packed & 7) + 1)
        table, pos = d[pos:pos + n], pos + n
    return table, d[pos:-1]


def raw_gif(path, screen, frames):
    """frames: [(x, y, P이미지, disposal, 투명 인덱스 또는 None, delay_cs)] 로 GIF를 직접 만든다."""
    import struct
    parts = [b"GIF89a", struct.pack("<HHBBB", screen[0], screen[1], 0, 0, 0)]
    for x, y, im, disposal, trans, delay in frames:
        table, lzw = _lzw_block(im)
        parts.append(struct.pack("<BBBBHBB", 0x21, 0xF9, 4,
                                 (disposal << 2) | (trans is not None), delay, trans or 0, 0))
        bits = (len(table) // 3).bit_length() - 1
        parts.append(struct.pack("<BHHHHB", 0x2C, x, y, im.width, im.height, 0x80 | (bits - 1)))
        parts += [table, lzw]
    parts.append(b"\x3b")
    path.write_bytes(b"".join(parts))
    return path


def solid(size, rgb):
    im = Image.new("P", size, 0)
    im.putpalette(list(rgb) + [0, 0, 0])
    return im


def test_disposal_2_clears_to_transparent_like_browsers(tmp_path):
    # 투명 인덱스가 없는 GIF의 디스포절 2: Pillow는 배경색으로 채우지만 브라우저는 투명하게 지운다
    gif = raw_gif(tmp_path / "d2.gif", (6, 6), [
        (0, 0, solid((6, 6), (255, 0, 0)), 2, None, 10),
        (0, 0, solid((2, 2), (0, 0, 255)), 1, None, 10),
    ])
    convert_gif_to_lottie(str(gif), str(tmp_path / "d2.json"))
    second = frame_at(load(tmp_path / "d2.json"), 1)
    assert second.getpixel((0, 0)) == (0, 0, 255, 255)
    assert second.getpixel((5, 5))[3] == 0


def test_disposal_3_restores_previous(tmp_path):
    gif = raw_gif(tmp_path / "d3.gif", (6, 6), [
        (0, 0, solid((6, 6), (255, 0, 0)), 1, None, 10),
        (0, 0, solid((3, 3), (0, 255, 0)), 3, None, 10),
        (3, 3, solid((3, 3), (0, 0, 255)), 1, None, 10),
    ])
    convert_gif_to_lottie(str(gif), str(tmp_path / "d3.json"))
    data = load(tmp_path / "d3.json")
    assert frame_at(data, 1).getpixel((0, 0)) == (0, 255, 0, 255)
    third = frame_at(data, 2)
    assert third.getpixel((0, 0)) == (255, 0, 0, 255)  # 2번째 프레임은 되돌려짐
    assert third.getpixel((5, 5)) == (0, 0, 255, 255)


def test_first_frame_larger_than_screen_expands_canvas(tmp_path):
    gif = raw_gif(tmp_path / "big.gif", (4, 4), [(2, 0, solid((6, 3), (9, 9, 9)), 0, None, 10)])
    res = convert_gif_to_lottie(str(gif), str(tmp_path / "big.json"))
    assert (res.width, res.height) == (8, 4)


def test_transparent_index_shows_previous_frame(tmp_path):
    hole = Image.new("P", (4, 4), 1)
    hole.putpalette([0, 0, 0, 0, 200, 0])
    hole.paste(0, (1, 1, 3, 3))  # 가운데는 투명 인덱스 0
    gif = raw_gif(tmp_path / "t.gif", (4, 4), [
        (0, 0, solid((4, 4), (255, 0, 0)), 1, None, 10),
        (0, 0, hole, 1, 0, 10),
    ])
    convert_gif_to_lottie(str(gif), str(tmp_path / "t.json"))
    second = frame_at(load(tmp_path / "t.json"), 1)
    assert second.getpixel((0, 0)) == (0, 200, 0, 255)
    assert second.getpixel((1, 1)) == (255, 0, 0, 255)


# --- 델타 프레임 ------------------------------------------------------------------

def test_delta_frames_are_smaller_and_identical_on_screen(tmp_path):
    full = convert_gif_to_lottie(SAMPLE_GIF, str(tmp_path / "full.json"), delta=False)
    delta = convert_gif_to_lottie(SAMPLE_GIF, str(tmp_path / "delta.json"))
    assert delta.keyframes < full.keyframes == full.unique_images
    assert delta.output_size < full.output_size * 0.85
    a, b = load(tmp_path / "full.json"), load(tmp_path / "delta.json")
    assert_valid_timeline(b)
    for k in range(0, int(a["op"]), 7):
        assert same_pixels(frame_at(a, k), frame_at(b, k)), k


def test_delta_falls_back_to_keyframe_when_pixels_become_transparent(tmp_path):
    gif = make_gif(tmp_path / "tm.gif", n=4, transparent=True)  # 사각형이 움직이며 자리가 투명해짐
    res = convert_gif_to_lottie(str(gif), str(tmp_path / "tm.json"))
    data = load(tmp_path / "tm.json")
    assert res.keyframes == 4
    src = source_frames(str(gif))
    for k in range(4):
        assert same_pixels(frame_at(data, k), src[k][0])


def test_delta_chain_is_limited(tmp_path, monkeypatch):
    import gif2lottie
    monkeypatch.setattr(gif2lottie, "MAX_CHAIN", 3)
    gif = make_gif(tmp_path / "ch.gif", n=12)
    res = convert_gif_to_lottie(str(gif), str(tmp_path / "ch.json"))
    data = load(tmp_path / "ch.json")
    assert res.keyframes == 3  # 키프레임 1 + 델타 3이 한 묶음
    for k in range(int(data["op"])):
        assert len([l for l in data["layers"] if l["ip"] <= k < l["op"]]) <= 4
    src = source_frames(str(gif))
    for k in range(12):
        assert same_pixels(frame_at(data, k), src[k][0])


@pytest.mark.parametrize("kwargs", [dict(colors=8), dict(width=25), dict(fps=5)])
def test_delta_with_lossy_options_matches_keyframe_output(tmp_path, kwargs):
    gif = make_gif(tmp_path / "lo.gif", n=8)
    convert_gif_to_lottie(str(gif), str(tmp_path / "a.json"), delta=False, **kwargs)
    convert_gif_to_lottie(str(gif), str(tmp_path / "b.json"), **kwargs)
    a, b = load(tmp_path / "a.json"), load(tmp_path / "b.json")
    assert_valid_timeline(b)
    for k in range(int(a["op"])):
        diff = ImageChops.difference(frame_at(a, k), frame_at(b, k))
        assert max(e[1] for e in diff.getextrema()) <= 48, k  # 양자화 오차 이내


# --- dotLottie --------------------------------------------------------------------

def test_dotlottie_output(tmp_path):
    import zipfile
    from gif2lottie import read_lottie
    gif = make_gif(tmp_path / "z.gif", n=5)
    res = convert_gif_to_lottie(str(gif), str(tmp_path / "z.lottie"))
    assert res.container == "lottie" and "dotLottie" in res.summary()
    with zipfile.ZipFile(tmp_path / "z.lottie") as zf:
        names = set(zf.namelist())
        manifest = json.loads(zf.read("manifest.json"))
        anim = json.loads(zf.read("animations/animation.json"))
        for asset in anim["assets"]:
            assert asset["e"] == 0 and asset["u"] == "/images/"
            assert "images/" + asset["p"] in names
            assert zf.read("images/" + asset["p"])[:4] == b"\x89PNG"
    assert manifest["animations"][0]["id"] == "animation"
    # JSON 출력과 화면이 같다
    convert_gif_to_lottie(str(gif), str(tmp_path / "z.json"))
    a, b = load(tmp_path / "z.json"), read_lottie(str(tmp_path / "z.lottie"))
    for k in range(int(a["op"])):
        assert same_pixels(frame_at(a, k), frame_at(b, k))
    assert res.output_size < os.path.getsize(tmp_path / "z.json")


def test_container_option_and_default_path(tmp_path):
    from gif2lottie import default_output_path
    assert default_output_path("/a/x.gif", "lottie") == "/a/x.lottie"
    gif = make_gif(tmp_path / "c.gif")
    res = convert_gif_to_lottie(str(gif), container="lottie")
    assert res.output_path == str(tmp_path / "c.lottie") and res.container == "lottie"
    with pytest.raises(ConversionError):
        convert_gif_to_lottie(str(gif), container="zip")


def test_cli_dotlottie(tmp_path):
    import zipfile
    gif = make_gif(tmp_path / "cz.gif")
    assert convert.main([str(gif), "-o", str(tmp_path / "cz.lottie"), "-q"]) == 0
    assert zipfile.is_zipfile(tmp_path / "cz.lottie")


# --- 용량 추정 ---------------------------------------------------------------------

@pytest.mark.parametrize("container", ["json", "lottie"])
def test_estimate_exact_for_small_gif(tmp_path, container):
    from gif2lottie import estimate_output_size
    gif = make_gif(tmp_path / "e.gif", n=6)
    est = estimate_output_size(str(gif), container=container, colors=16)
    res = convert_gif_to_lottie(str(gif), str(tmp_path / f"e.{container}"), colors=16)
    assert est.exact and est.size == res.output_size and est.input_size == res.input_size


@pytest.mark.parametrize("kwargs", [dict(), dict(container="lottie", embed_format="webp"),
                                    dict(delta=False), dict(colors=32, width=100)])
def test_estimate_close_for_sampled_gif(tmp_path, kwargs):
    from gif2lottie import estimate_output_size
    est = estimate_output_size(SAMPLE_GIF, max_pixels=185 * 256 * 10, **kwargs)
    out = tmp_path / ("s." + kwargs.get("container", "json"))
    opts = {k: v for k, v in kwargs.items() if k != "container"}
    res = convert_gif_to_lottie(SAMPLE_GIF, str(out), **opts)
    assert not est.exact
    assert 0.75 < est.size / res.output_size < 1.33, (est.size, res.output_size)


def test_estimate_can_be_cancelled(tmp_path):
    import threading
    from gif2lottie import ConversionCancelled, estimate_output_size
    ev = threading.Event()
    ev.set()
    with pytest.raises(ConversionCancelled):
        estimate_output_size(SAMPLE_GIF, cancel_event=ev)


# --- CLI 일괄 변환 / 미리보기 --------------------------------------------------------

def test_cli_batch_files_and_folder(tmp_path, capsys):
    src = tmp_path / "src"
    src.mkdir()
    make_gif(src / "a.gif")
    make_gif(src / "b.GIF")
    (src / "notes.txt").write_text("x")
    single = make_gif(tmp_path / "c.gif")
    out = tmp_path / "out"
    out.mkdir()
    assert convert.main([str(src), str(single), "-o", str(out), "--dotlottie", "-q"]) == 0
    assert sorted(os.listdir(out)) == ["a.lottie", "b.lottie", "c.lottie"]
    assert "3개 중 3개 성공" in capsys.readouterr().out


def test_cli_batch_default_outputs_next_to_inputs(tmp_path):
    a, b = make_gif(tmp_path / "a.gif"), make_gif(tmp_path / "b.gif")
    assert convert.main([str(a), str(b), str(a), "-q"]) == 0  # 중복 지정은 한 번만
    assert sorted(os.listdir(tmp_path)) == ["a.gif", "a.json", "b.gif", "b.json"]


def test_cli_batch_continues_after_failure(tmp_path, capsys):
    good = make_gif(tmp_path / "good.gif")
    bad = tmp_path / "bad.gif"
    bad.write_bytes(b"nope")
    assert convert.main([str(bad), str(good), "-q"]) == 1
    assert (tmp_path / "good.json").exists()
    captured = capsys.readouterr()
    assert "2개 중 1개 성공, 1개 실패" in captured.out and "오류" in captured.err


def test_cli_batch_requires_output_folder(tmp_path, capsys):
    a, b = make_gif(tmp_path / "a.gif"), make_gif(tmp_path / "b.gif")
    assert convert.main([str(a), str(b), "-o", str(tmp_path / "x.json")]) == 1
    assert "폴더" in capsys.readouterr().err


def test_cli_batch_name_collision_rejected(tmp_path, capsys):
    (tmp_path / "d1").mkdir()
    (tmp_path / "d2").mkdir()
    a, b = make_gif(tmp_path / "d1" / "x.gif"), make_gif(tmp_path / "d2" / "x.gif")
    out = tmp_path / "out"
    out.mkdir()
    assert convert.main([str(a), str(b), "-o", str(out)]) == 1
    assert "겹칩니다" in capsys.readouterr().err and not os.listdir(out)


def test_cli_single_input_into_folder(tmp_path):
    gif = make_gif(tmp_path / "s.gif")
    out = tmp_path / "out"
    out.mkdir()
    assert convert.main([str(gif), "-o", str(out), "-q"]) == 0
    assert os.listdir(out) == ["s.json"]


def test_cli_empty_folder(tmp_path, capsys):
    (tmp_path / "empty").mkdir()
    assert convert.main([str(tmp_path / "empty")]) == 1
    assert "GIF 파일이 없습니다" in capsys.readouterr().err


@pytest.mark.parametrize("name", ["p.json", "p.lottie"])
def test_preview_html(tmp_path, name):
    import preview
    gif = make_gif(tmp_path / "p.gif")
    out = tmp_path / name
    convert_gif_to_lottie(str(gif), str(out))
    page = preview.build_preview_html(str(out), str(gif))
    assert "lottie.loadAnimation" in page and "p.gif" in page and page.count("</script>") == 3
    start = page.index('type="application/json">') + len('type="application/json">')
    data = json.loads(page[start:page.index("</script>", start)])
    assert data["assets"][0]["p"].startswith("data:image/png;base64,")
    assert same_pixels(frame_at(data, 1), frame_at(load(out) if name.endswith("json") else data, 1))


def test_cli_preview_opens_browser(tmp_path, monkeypatch):
    import preview
    opened = []
    monkeypatch.setattr(preview, "PREVIEW_DIR", str(tmp_path / "pv"))
    monkeypatch.setattr(preview.webbrowser, "open", opened.append)
    gif = make_gif(tmp_path / "w.gif")
    assert convert.main([str(gif), "--preview", "-q"]) == 0
    assert len(opened) == 1 and opened[0].startswith("file://")
    html_files = os.listdir(tmp_path / "pv")
    assert len(html_files) == 1 and html_files[0].startswith("w-")


def test_preview_player_found_in_app_bundle_resources(tmp_path, monkeypatch):
    # .app 번들에서는 preview 모듈이 zip 안에 있어 __file__ 옆에 assets/가 없다
    import preview
    zipped = tmp_path / "python313.zip"
    zipped.mkdir()
    resources = tmp_path / "Resources"
    (resources / "assets" / "vendor").mkdir(parents=True)
    (resources / "assets" / "vendor" / "lottie_light.min.js").write_text("// player")
    monkeypatch.setattr(preview, "__file__", str(zipped / "preview.pyc"))
    monkeypatch.setenv("RESOURCEPATH", str(resources))
    assert preview._find_player() == str(resources / "assets" / "vendor" / "lottie_light.min.js")


# --- 3차 리뷰 회귀 테스트 ----------------------------------------------------------------

def _gif_with_short_frame(path, short_index):
    """프레임 short_index의 픽셀 데이터가 선언된 크기보다 짧은(LZW가 중간에 끝나는) GIF."""
    import struct
    parts = [b"GIF89a", struct.pack("<HHBBB", 10, 10, 0, 0, 0)]
    for i, rgb in enumerate([(255, 0, 0), (0, 0, 255), (0, 255, 0)]):
        encoded_h = 1 if i == short_index else 10  # 1줄만 인코딩하고 10줄이라고 선언
        table, lzw = _lzw_block(solid((10, encoded_h), rgb))
        parts.append(struct.pack("<BBBBHBB", 0x21, 0xF9, 4, 1 << 2, 10, 0, 0))
        bits = (len(table) // 3).bit_length() - 1
        parts += [struct.pack("<BHHHHB", 0x2C, 0, 0, 10, 10, 0x80 | (bits - 1)), table, lzw]
    parts.append(b"\x3b")
    path.write_bytes(b"".join(parts))
    return path


def test_frame_with_short_pixel_data_stops_there(tmp_path):
    gif = _gif_with_short_frame(tmp_path / "short.gif", 1)
    res = convert_gif_to_lottie(str(gif), str(tmp_path / "short.json"))
    assert res.truncated and res.source_frames == 1
    assert frame_at(load(tmp_path / "short.json"), 0).getpixel((5, 5)) == (255, 0, 0, 255)


def test_first_frame_undecodable_is_an_error(tmp_path):
    gif = _gif_with_short_frame(tmp_path / "short0.gif", 0)
    with pytest.raises(ConversionError, match="첫 프레임"):
        convert_gif_to_lottie(str(gif), str(tmp_path / "short0.json"))
    assert sorted(os.listdir(tmp_path)) == ["short0.gif"]


def test_padding_before_trailer_is_not_damage(tmp_path):
    gif = make_gif(tmp_path / "pad.gif")
    raw = gif.read_bytes()
    gif.write_bytes(raw[:-1] + b"\x00\x00\x3b")
    res = convert_gif_to_lottie(str(gif), str(tmp_path / "pad.json"))
    assert not res.truncated and res.source_frames == 4


def test_estimate_accounts_for_repeated_images(tmp_path):
    from gif2lottie import estimate_output_size
    a = Image.new("RGB", (120, 120), (255, 0, 0))
    b = Image.new("RGB", (120, 120), (0, 0, 255))
    for i in range(0, 120, 7):
        b.paste((i, 255 - i, 0), (i, 0, i + 5, 120))  # 압축이 덜 되는 무늬
    gif = tmp_path / "blink.gif"
    a.save(gif, save_all=True, append_images=[b, a] * 100, duration=40, loop=0)
    for kwargs in (dict(), dict(delta=False), dict(container="lottie")):
        est = estimate_output_size(str(gif), max_pixels=120 * 120 * 20, **kwargs)
        out = tmp_path / ("o." + kwargs.get("container", "json"))
        res = convert_gif_to_lottie(str(gif), str(out),
                                    **{k: v for k, v in kwargs.items() if k != "container"})
        assert not est.exact and 0.5 < est.size / res.output_size < 2, (kwargs, est.size, res.output_size)


def test_cli_batch_case_insensitive_collision(tmp_path, capsys):
    (tmp_path / "d1").mkdir()
    (tmp_path / "d2").mkdir()
    a, b = make_gif(tmp_path / "d1" / "Cat.gif"), make_gif(tmp_path / "d2" / "cat.gif")
    out = tmp_path / "out"
    out.mkdir()
    assert convert.main([str(a), str(b), "-o", str(out)]) == 1
    assert "겹칩니다" in capsys.readouterr().err and not os.listdir(out)


def test_preview_with_placeholder_like_file_name(tmp_path):
    import preview
    gif = make_gif(tmp_path / "__W____TITLE__.gif")
    out = tmp_path / "x__PLAYER____DATA__.json"
    convert_gif_to_lottie(str(gif), str(out))
    page = preview.build_preview_html(str(out), str(gif))
    assert page.count("lottie.loadAnimation") == 1
    title = page[page.index("<title>"):page.index("</title>")]
    assert "x__PLAYER____DATA__.json" in title and len(title) < 200
    assert "__W____TITLE__.gif" in page


@pytest.mark.parametrize("kwargs", [dict(), dict(width=25), dict(colors=8, fps=5)])
def test_parallel_encoding_matches_sequential(tmp_path, monkeypatch, kwargs):
    # 프레임을 여러 작업 스레드에서 인코딩해도 에셋 순서·id까지 순차 처리와 같아야 한다.
    # 각 단계의 첫 호출(= 첫 프레임)을 늦춰 뒤 프레임이 먼저 끝나게 한다. 결과를 끝난 순서대로
    # 받는 구현이면 매번 출력이 달라진다.
    import threading
    import time
    import gif2lottie

    def slow_first(fn):
        lock, calls = threading.Lock(), []

        def wrapper(*args, **kw):
            with lock:
                first = not calls
                calls.append(1)
            if first:
                time.sleep(0.15)
            return fn(*args, **kw)
        return wrapper

    originals = {name: getattr(gif2lottie, name)
                 for name in ("_encode", "_normalize_transparent", "_binarize_alpha")}
    gif = make_gif(tmp_path / "par.gif", n=30, size=(60, 40))
    outputs = []
    for workers in (1, 4):
        monkeypatch.setattr(gif2lottie, "_encode_workers", lambda pixels, n=workers: n)
        for name, fn in originals.items():
            monkeypatch.setattr(gif2lottie, name, slow_first(fn))
        out = tmp_path / f"w{workers}.json"
        convert_gif_to_lottie(str(gif), str(out), **kwargs)
        outputs.append(out.read_bytes())
    assert outputs[0] == outputs[1]


def test_encode_workers_limited_by_frame_size(monkeypatch):
    import gif2lottie
    monkeypatch.setattr(gif2lottie.os, "cpu_count", lambda: 64)
    assert gif2lottie._encode_workers(100 * 100) == gif2lottie.MAX_WORKERS
    assert gif2lottie._encode_workers(4096 * 4096) == 1  # 거대한 화면은 동시에 하나만
    monkeypatch.setattr(gif2lottie.os, "cpu_count", lambda: None)
    assert gif2lottie._encode_workers(100 * 100) == 1
