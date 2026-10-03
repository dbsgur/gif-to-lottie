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
    """lottie 프레임 k에 보이는 레이어 → 에셋 이미지"""
    visible = [l for l in data["layers"] if l["ip"] <= k < l["op"]]
    assert len(visible) == 1, f"frame {k}: {len(visible)} layers visible"
    asset = next(a for a in data["assets"] if a["id"] == visible[0]["refId"])
    return decode_asset(asset)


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
    assert data["ip"] == 0 and data["op"] >= 1
    layers = sorted(data["layers"], key=lambda l: l["ip"])
    assert layers[0]["ip"] == 0
    assert layers[-1]["op"] == data["op"]
    for a, b in zip(layers, layers[1:]):
        assert a["op"] == b["ip"], "레이어 사이에 빈 구간/겹침이 있으면 안 된다"
    ids = {a["id"] for a in data["assets"]}
    for l in layers:
        assert l["ty"] == 2 and l["refId"] in ids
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
    res = convert_gif_to_lottie(str(gif), str(tmp_path / "v.json"))
    data = load(tmp_path / "v.json")
    assert res.duration_ms == 850
    layers = sorted(data["layers"], key=lambda l: l["ip"])
    spans = [(l["op"] - l["ip"]) / data["fr"] for l in layers]
    assert spans == pytest.approx([0.5, 0.1, 0.25], abs=1 / data["fr"])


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
    for a in data["assets"]:
        assert (a["w"], a["h"]) == (20, 15)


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
    real_export = gif2lottie.export_lottie

    def export_then_cancel(anim, fp):
        real_export(anim, fp)
        ev.set()  # 저장 도중 창을 닫은 상황
    monkeypatch.setattr(gif2lottie, "export_lottie", export_then_cancel)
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
    monkeypatch.setattr(gif2lottie, "_read_durations", lambda *a, **k: called.append(1))
    with pytest.raises(ConversionError, match="너무 큽니다"):
        convert_gif_to_lottie(str(gif), str(tmp_path / "huge.json"))
    assert not called, "프레임 디코딩 전에 거부해야 한다"


def test_cancel_during_frame_reading(tmp_path, monkeypatch):
    import threading
    import gif2lottie
    from gif2lottie import ConversionCancelled
    ev = threading.Event()
    real = gif2lottie._frame_ms

    def frame_ms_then_cancel(frame):
        ev.set()
        return real(frame)
    monkeypatch.setattr(gif2lottie, "_frame_ms", frame_ms_then_cancel)
    gif = make_gif(tmp_path / "cr.gif", n=5)
    with pytest.raises(ConversionCancelled):
        convert_gif_to_lottie(str(gif), str(tmp_path / "cr.json"), cancel_event=ev)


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
