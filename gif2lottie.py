"""GIF → Lottie(JSON) 변환 핵심 로직.

CLI(convert.py)와 GUI(gui_converter.py)가 모두 이 모듈을 사용한다.

변환 방식
---------
GIF의 각 프레임을 Pillow로 합성(디스포절 처리 포함)한 뒤 PNG/WebP로 인코딩해
Lottie 이미지 에셋으로 **임베드**한다. 각 프레임은 해당 시간 구간에만 보이는
이미지 레이어가 된다. 결과 JSON 하나만으로 재생되며 외부 파일을 참조하지 않는다.

- width  : 가로 크기(px). 세로는 비율 유지. 원본보다 크게 지정하면 확대한다.
- colors : 프레임당 색상 수(2~256). 지정 시 팔레트 PNG로 저장되어 용량이 줄어든다.
- fps    : 출력 프레임레이트. 원본보다 낮으면 프레임을 건너뛰어 용량이 줄어든다.
           재생 시간(속도)은 원본과 동일하게 유지된다.
"""

from __future__ import annotations

import base64
import hashlib
import io
import math
import os
import tempfile
from dataclasses import dataclass
from typing import Callable, Optional

from PIL import Image, ImageChops, ImageSequence

from lottie import objects
from lottie.exporters.core import export_lottie

# 브라우저와 동일하게, 10ms 이하(또는 0) 딜레이는 100ms로 취급한다.
DEFAULT_FRAME_MS = 100
MIN_FRAME_MS = 20
MAX_AUTO_FPS = 60
MAX_DIMENSION = 4096  # 출력 가로/세로 상한(px)
EMBED_FORMATS = ("png", "webp")

# 결과 파일 권한 계산용. os.umask는 프로세스 전역이라 작업 스레드가 아닌 import 시점에 한 번만 읽는다.
_UMASK = os.umask(0)
os.umask(_UMASK)


class ConversionError(Exception):
    """사용자에게 그대로 보여줄 수 있는 변환 오류."""


class ConversionCancelled(ConversionError):
    """사용자가 변환을 취소함."""


class Progress(str):
    """진행 메시지. 문자열로 그대로 출력할 수 있고, GUI용으로 단계/진척도도 담는다.

    stage: 1(읽기) / 2(인코딩) / 3(저장), done/total: 2단계의 처리한 프레임 수 / 전체 수
    """

    def __new__(cls, stage: int, text: str, done: int = 0, total: int = 0):
        obj = super().__new__(cls, f"{stage}/3: {text}")
        obj.stage, obj.done, obj.total = stage, done, total
        return obj

    @property
    def fraction(self) -> float:
        """전체 작업 대비 진행률(0~1). 인코딩이 대부분의 시간을 차지한다."""
        if self.stage == 1:
            return 0.0
        if self.stage == 2:
            return min(0.95, 0.05 + 0.9 * (self.done / self.total if self.total else 0))
        return 0.95


@dataclass
class ConversionResult:
    output_path: str
    width: int
    height: int
    fps: int
    source_frames: int
    output_frames: int  # 레이어(=고유 시간 구간) 수
    unique_images: int  # 임베드된 이미지 수(중복 프레임 제거 후)
    duration_ms: int
    input_size: int
    output_size: int
    truncated: bool = False  # GIF 끝부분이 손상되어 일부 프레임만 읽음

    def summary(self) -> str:
        lines = [
            f"크기: {self.width}x{self.height}, {self.fps}fps, "
            f"길이 {self.duration_ms / 1000:.2f}초",
            f"프레임: 원본 {self.source_frames}개 → 출력 {self.output_frames}개 "
            f"(임베드 이미지 {self.unique_images}개)",
            f"원본 GIF: {self.input_size:,} bytes",
            f"Lottie JSON: {self.output_size:,} bytes",
        ]
        if self.output_size < self.input_size:
            lines.append(f"용량 감소: {(1 - self.output_size / self.input_size) * 100:.1f}%")
        else:
            lines.append(f"용량 증가: {(self.output_size / self.input_size - 1) * 100:.1f}%")
        if self.truncated:
            lines.append("경고: GIF 파일 끝부분이 손상되어 읽을 수 있는 프레임까지만 변환했습니다.")
        return "\n".join(lines)


def default_output_path(input_path: str) -> str:
    return os.path.splitext(input_path)[0] + ".json"


def _validate_options(width, colors, fps, embed_format):
    if width is not None and (not isinstance(width, int) or not 1 <= width <= MAX_DIMENSION):
        raise ConversionError(f"가로 크기는 1~{MAX_DIMENSION} 사이의 정수여야 합니다.")
    if colors is not None and (not isinstance(colors, int) or not 2 <= colors <= 256):
        raise ConversionError("색상 수는 2~256 사이의 정수여야 합니다.")
    if fps is not None and (not isinstance(fps, int) or not 1 <= fps <= 60):
        raise ConversionError("FPS는 1~60 사이의 정수여야 합니다.")
    if embed_format not in EMBED_FORMATS:
        raise ConversionError(f"이미지 형식은 {', '.join(EMBED_FORMATS)} 중 하나여야 합니다.")


def _frame_ms(frame: Image.Image) -> int:
    ms = frame.info.get("duration") or 0
    return int(ms) if ms > 10 else DEFAULT_FRAME_MS


def _open_gif(input_path: str) -> Image.Image:
    if not os.path.isfile(input_path):
        raise ConversionError(f"입력 파일을 찾을 수 없습니다: {input_path}")
    try:
        im = Image.open(input_path)
    except Exception as e:  # PIL.UnidentifiedImageError 등
        raise ConversionError(f"이미지를 열 수 없습니다: {e}")
    if im.format != "GIF":
        im.close()
        raise ConversionError(f"GIF 파일이 아닙니다 (감지된 형식: {im.format}).")
    return im


def _read_durations(im: Image.Image, check_cancel=lambda: None):
    """(프레임별 딜레이(ms) 목록, 손상 여부). 끝부분이 손상된 GIF는 읽을 수 있는 프레임까지만 쓴다."""
    durations = []
    truncated = False
    try:
        for frame in ImageSequence.Iterator(im):
            check_cancel()
            frame.load()
            durations.append(_frame_ms(frame))
    except ConversionError:
        raise
    except Exception as e:
        if not durations:
            raise ConversionError(f"GIF를 읽는 중 오류가 발생했습니다: {e}")
        truncated = True
    if not durations:
        raise ConversionError("GIF에 프레임이 없습니다.")
    return durations, truncated


def _iter_frames(im: Image.Image, count: int):
    """(인덱스, 합성된 RGBA 프레임)을 순서대로 하나씩 만든다(메모리에 한 프레임만 유지)."""
    for i in range(count):
        im.seek(i)
        yield i, im.convert("RGBA")


def _auto_fps(durations) -> int:
    shortest = max(min(durations), MIN_FRAME_MS)
    return max(1, min(MAX_AUTO_FPS, math.ceil(1000 / shortest)))


def _build_segments(durations, fps):
    """GIF 타임라인을 fps 그리드로 샘플링해 (원본 프레임 인덱스, 시작, 끝) 구간을 만든다.

    각 출력 프레임 k에는 그 프레임 구간의 중앙 시각((k+0.5)/fps)에 보이는 GIF 프레임을
    배정한다(= 그 구간을 가장 많이 차지하는 프레임). 같은 GIF 프레임이 연속되면 하나의
    구간으로 합친다. fps가 원본보다 높거나 같으면 원본 프레임이 하나도 빠지지 않는다.
    """
    total_ms = sum(durations)
    total_slots = max(1, math.floor(total_ms * fps / 1000 + 0.5))  # 사사오입(.5는 올림)
    ends = []
    acc = 0
    for d in durations:
        acc += d
        ends.append(acc)

    segments = []  # [src_index, start_slot, end_slot]
    src = 0
    for k in range(total_slots):
        t = (k + 0.5) * 1000 / fps
        while src < len(ends) - 1 and ends[src] <= t:
            src += 1
        if segments and segments[-1][0] == src:
            segments[-1][2] = k + 1
        else:
            segments.append([src, k, k + 1])
    return segments, total_slots


def _to_palette(frame: Image.Image, max_colors: int, lossless: bool) -> Optional[Image.Image]:
    """RGBA 프레임을 팔레트(P) 이미지로 바꾼다. 투명도는 GIF처럼 전용 인덱스 하나로 표현한다.

    색상(RGB)만 양자화하고 알파는 따로 다뤄서, 색 수를 줄여도 불투명 픽셀이 투명해지지 않는다.
    - lossless=True : 원본과 픽셀 단위로 같을 때만 결과를 돌려주고, 아니면 None.
                      (반투명 픽셀이 있거나 색이 너무 많으면 None)
    - lossless=False: max_colors 이하로 양자화. 반투명은 알파 128 기준으로 0/255로 나눈다.
    """
    alpha = frame.getchannel("A")
    alpha_values = {v for _, v in alpha.getcolors(256)}
    if lossless and alpha_values - {0, 255}:
        return None
    opaque_mask = alpha.point(lambda a: 255 if a >= 128 else 0)
    has_transparent = opaque_mask.getextrema()[0] == 0
    bbox = opaque_mask.getbbox()
    if bbox is None:  # 전부 투명
        out = Image.new("P", frame.size, 0)
        out.putpalette([0, 0, 0])
        out.info["transparency"] = 0
        return out

    rgb = frame.convert("RGB")
    # 투명 영역을 불투명 픽셀 하나의 색으로 채워, 그 영역이 팔레트 색을 차지하지 않게 한다.
    # (bbox 첫 행에는 반드시 불투명 픽셀이 있다)
    y = bbox[1]
    x = next(x for x in range(bbox[0], bbox[2]) if opaque_mask.getpixel((x, y)))
    canvas = Image.new("RGB", frame.size, rgb.getpixel((x, y)))
    canvas.paste(rgb, mask=opaque_mask)

    n = max_colors - (1 if has_transparent else 0)
    if lossless:
        colors = canvas.getcolors(n)
        if colors is None:
            return None
        # MEDIANCUT은 색 수가 팔레트 크기 이하이면 원본 색을 그대로 팔레트로 쓴다(아래에서 재검증).
        out = canvas.quantize(colors=len(colors), method=Image.Quantize.MEDIANCUT,
                              dither=Image.Dither.NONE)
        n = len(colors)
    else:
        # 팔레트는 불투명 영역(bbox)에서만 뽑는다. 넓은 투명 영역의 채움색이 팔레트를 독차지하면
        # 실제 그림에 쓸 색이 모자라기 때문. 그 팔레트로 전체를 매핑한다.
        palette_src = canvas.crop(bbox).quantize(colors=n, method=Image.Quantize.FASTOCTREE)
        out = canvas.quantize(palette=palette_src, dither=Image.Dither.NONE)
    if has_transparent:
        palette = (out.getpalette() or [])[:3 * n]
        palette += [0] * (3 * n - len(palette))
        out.putpalette(palette + [0, 0, 0])
        out.paste(n, mask=opaque_mask.point(lambda a: 255 - a))
        out.info["transparency"] = n
    if lossless:
        diff = ImageChops.difference(_normalize_transparent(out.convert("RGBA")),
                                     _normalize_transparent(frame))
        if diff.getbbox(alpha_only=False) is not None:
            return None
    return out


def _normalize_transparent(frame: Image.Image) -> Image.Image:
    """완전 투명 픽셀을 (0,0,0,0)으로 통일한다(투명 픽셀의 RGB는 화면에 영향이 없다)."""
    bg = Image.new("RGBA", frame.size, (0, 0, 0, 0))
    return Image.composite(frame, bg, frame.getchannel("A").point(lambda a: 255 if a else 0))


def _prepare_image(frame: Image.Image, size, colors):
    if frame.size != size:
        frame = frame.resize(size, Image.LANCZOS)
        # 리사이즈 보간으로 색이 수천 개로 늘어나므로, 원본 GIF 수준(256색)으로 되돌린다.
        colors = colors or 256
    if colors:
        return _to_palette(frame, colors, lossless=False)
    # 색상 수 미지정: 무손실 팔레트 변환이 가능할 때만 팔레트 PNG를 쓴다.
    # (GIF 프레임은 대부분 256색 이하라 화질 손실 없이 용량이 크게 줄어든다.)
    return _to_palette(frame, 256, lossless=True) or frame


def _encode(image: Image.Image, fmt: str) -> bytes:
    buf = io.BytesIO()
    if fmt == "png":
        image.save(buf, format="PNG", optimize=True)
    else:
        if image.mode == "P":
            image = image.convert("RGBA")
        image.save(buf, format="WEBP", lossless=True, method=6)
    return buf.getvalue()


def _same_file(a: str, b: str) -> bool:
    if os.path.exists(a) and os.path.exists(b):
        return os.path.samefile(a, b)  # 심볼릭 링크, 대소문자만 다른 경로 등
    return os.path.realpath(a) == os.path.realpath(b)


def convert_gif_to_lottie(
    input_path: str,
    output_path: Optional[str] = None,
    width: Optional[int] = None,
    colors: Optional[int] = None,
    fps: Optional[int] = None,
    embed_format: str = "png",
    progress: Optional[Callable[[str], None]] = None,
    cancel_event=None,
) -> ConversionResult:
    """GIF 파일을 Lottie JSON으로 변환한다.

    실패 시 ConversionError, cancel_event(threading.Event)가 설정되면 ConversionCancelled.
    어떤 경우든 실패하면 출력 파일은 건드리지 않고 임시 파일도 남기지 않는다.
    """
    _validate_options(width, colors, fps, embed_format)
    output_path = output_path or default_output_path(input_path)
    if _same_file(input_path, output_path):
        raise ConversionError("출력 파일이 입력 파일과 같습니다.")
    # 출력이 심볼릭 링크면 링크 자체가 아니라 가리키는 파일을 갱신한다.
    target_path = os.path.realpath(output_path)
    out_dir = os.path.dirname(target_path)
    if os.path.islink(target_path):  # 순환 심볼릭 링크 등 해석 불가
        raise ConversionError(f"출력 경로의 심볼릭 링크를 해석할 수 없습니다: {output_path}")
    if os.path.isdir(target_path) or output_path.endswith(os.sep):
        raise ConversionError(f"출력 경로가 폴더입니다. 파일 이름을 지정하세요: {output_path}")
    if not os.path.isdir(out_dir):
        raise ConversionError(f"출력 폴더가 없습니다: {out_dir}")
    try:
        return _convert(input_path, output_path, target_path, width, colors, fps,
                        embed_format, progress or (lambda msg: None), cancel_event)
    except ConversionError:
        raise
    except MemoryError:
        raise ConversionError("메모리가 부족합니다. 가로 크기나 FPS를 줄여서 다시 시도하세요.")
    except Exception as e:  # Pillow의 ValueError/OSError, DecompressionBombError 등
        raise ConversionError(f"변환 중 오류가 발생했습니다: {e}") from e


def _convert(input_path, output_path, target_path, width, colors, fps, embed_format,
             report, cancel_event):
    def check_cancel():
        if cancel_event is not None and cancel_event.is_set():
            raise ConversionCancelled("변환이 취소되었습니다.")

    input_size = os.path.getsize(input_path) if os.path.isfile(input_path) else 0
    report(Progress(1, "GIF 프레임 읽는 중..."))
    im = _open_gif(input_path)
    with im:
        # 프레임을 디코딩하기 전에(헤더 정보만으로) 크기를 검사해 거대한 GIF로 메모리를 낭비하지 않는다.
        src_w, src_h = im.size
        if width:
            size = (width, max(1, round(src_h * width / src_w)))
        else:
            size = (src_w, src_h)
        if max(size) > MAX_DIMENSION:
            raise ConversionError(
                f"출력 크기 {size[0]}x{size[1]}가 너무 큽니다(최대 {MAX_DIMENSION}px). "
                "가로 크기를 줄여주세요.")
        durations, truncated = _read_durations(im, check_cancel)
        out_fps = fps or _auto_fps(durations)
        segments, total_slots = _build_segments(durations, out_fps)

        animation = objects.Animation(total_slots, out_fps)
        animation.width, animation.height = size
        asset_ids = {}  # 인코딩 결과 해시 → 에셋 id (동일한 프레임은 한 번만 임베드)
        src_asset = {}  # 원본 프레임 인덱스 → 에셋 id
        needed = {src for src, _, _ in segments}
        report(Progress(2, f"프레임 인코딩 중... (0/{len(needed)})", 0, len(needed)))
        for i, frame in _iter_frames(im, max(needed) + 1):
            check_cancel()
            if i not in needed:
                continue
            data = _encode(_prepare_image(frame, size, colors), embed_format)
            digest = hashlib.sha1(data).hexdigest()
            if digest not in asset_ids:
                asset = objects.assets.Image(f"img_{len(asset_ids)}")
                asset.width, asset.height = size
                asset.path = ""
                asset.file_name = f"data:image/{embed_format};base64," + \
                    base64.b64encode(data).decode("ascii")
                asset.is_embedded = True
                animation.assets.append(asset)
                asset_ids[digest] = asset.id
            src_asset[i] = asset_ids[digest]
            done = len(src_asset)
            if done % max(1, len(needed) // 20) == 0 or done == len(needed):
                report(Progress(2, f"프레임 인코딩 중... ({done}/{len(needed)})", done, len(needed)))

    # 레이어는 시간순으로 둔다(시간 구간이 겹치지 않으므로 순서는 화면에 영향 없음).
    for idx, (src, start, end) in enumerate(segments):
        layer = objects.ImageLayer(src_asset[src])
        layer.name = f"frame {src}"
        layer.index = idx
        layer.in_point = start
        layer.out_point = end
        layer.start_time = 0
        animation.layers.append(layer)

    check_cancel()
    report(Progress(3, "JSON 저장 중..."))
    fd, tmp_path = tempfile.mkstemp(suffix=".json.tmp", dir=os.path.dirname(target_path))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fp:
            export_lottie(animation, fp)
        check_cancel()
        os.chmod(tmp_path, 0o666 & ~_UMASK)  # mkstemp 기본값 0600 대신 일반 파일 권한
        os.replace(tmp_path, target_path)
    except BaseException:
        if os.path.exists(tmp_path):
            os.remove(tmp_path)
        raise

    return ConversionResult(
        output_path=output_path,
        width=size[0],
        height=size[1],
        fps=out_fps,
        source_frames=len(durations),
        output_frames=len(segments),
        unique_images=len(asset_ids),
        duration_ms=sum(durations),
        input_size=input_size,
        output_size=os.path.getsize(target_path),
        truncated=truncated,
    )
