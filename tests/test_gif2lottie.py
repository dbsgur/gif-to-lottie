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
