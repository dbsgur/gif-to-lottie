"""GIF → Lottie 변환 핵심 로직.

CLI(convert.py)와 GUI(gui_converter.py)가 모두 이 모듈을 사용한다.

변환 방식
---------
1. GIF를 직접 해석해 프레임을 브라우저(Chrome/Firefox)와 같은 규칙으로 합성한다.
   (각 프레임의 픽셀 디코딩만 Pillow에 맡기고, 디스포절·투명도 처리는 이 모듈이 한다.)
2. 프레임을 PNG/WebP로 인코딩해 Lottie 이미지 에셋으로 **임베드**한다.
   - 키프레임: 화면 전체 이미지
   - 델타 프레임: 직전 화면에서 바뀐 영역만 잘라낸 이미지(바뀌지 않은 픽셀은 투명).
     키프레임 위에 순서대로 덧그려져 원래 프레임과 같은 화면이 된다.
3. 결과는 Lottie JSON(이미지가 base64로 들어간 단일 파일) 또는
   dotLottie(.lottie, 이미지를 원본 바이트 그대로 담은 zip)로 저장한다.

- width  : 가로 크기(px). 세로는 비율 유지. 원본보다 크게 지정하면 확대한다.
- colors : 프레임당 색상 수(2~256). 지정 시 팔레트 PNG로 저장되어 용량이 줄어든다.
- fps    : 출력 프레임레이트. 원본보다 낮으면 프레임을 건너뛰어 용량이 줄어든다.
           재생 시간(속도)은 원본과 동일하게 유지된다.
"""

from __future__ import annotations

import base64
import hashlib
import io
import json
import math
import os
import struct
import tempfile
import zipfile
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Callable, Optional

from PIL import Image, ImageChops

# 브라우저와 동일하게, 10ms 이하(또는 0) 딜레이는 100ms로 취급한다.
DEFAULT_FRAME_MS = 100
MIN_FRAME_MS = 20
MAX_AUTO_FPS = 60
MAX_DIMENSION = 4096  # 출력 가로/세로 상한(px)
EMBED_FORMATS = ("png", "webp")
CONTAINERS = ("json", "lottie")  # Lottie JSON / dotLottie
# 델타 프레임: 키프레임 하나 위에 쌓을 수 있는 최대 델타 수(재생 시 동시에 그려지는 레이어 수 상한)
MAX_CHAIN = 40
# 바뀐 픽셀이 화면의 이 비율을 넘으면 델타 대신 키프레임으로 저장한다.
KEYFRAME_AREA = 0.7
# 프레임 인코딩 병렬 처리: 작업 스레드 수 상한과, 동시에 처리할 화면 픽셀 수 상한(메모리 제한용)
MAX_WORKERS = 8
PARALLEL_PIXELS = 24_000_000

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
    output_frames: int  # 출력 애니메이션에서 화면이 바뀌는 프레임(시간 구간) 수
    unique_images: int  # 임베드된 이미지 수(중복 제거 후)
    duration_ms: int
    input_size: int
    output_size: int
    truncated: bool = False  # GIF 끝부분이 손상되어 일부 프레임만 읽음
    container: str = "json"
    keyframes: int = 0  # 전체 화면 이미지 수 (나머지는 바뀐 영역만 담은 델타)

    @property
    def format_name(self) -> str:
        return "dotLottie" if self.container == "lottie" else "Lottie JSON"

    def summary(self) -> str:
        lines = [
            f"크기: {self.width}x{self.height}, {self.fps}fps, "
            f"길이 {self.duration_ms / 1000:.2f}초",
            f"프레임: 원본 {self.source_frames}개 → 출력 {self.output_frames}개 "
            f"(임베드 이미지 {self.unique_images}개, 그중 전체 화면 {self.keyframes}개)",
            f"원본 GIF: {self.input_size:,} bytes",
            f"{self.format_name}: {self.output_size:,} bytes",
        ]
        if self.output_size < self.input_size:
            lines.append(f"용량 감소: {(1 - self.output_size / self.input_size) * 100:.1f}%")
        else:
            lines.append(f"용량 증가: {(self.output_size / self.input_size - 1) * 100:.1f}%")
        if self.truncated:
            lines.append("경고: GIF 파일 끝부분이 손상되어 읽을 수 있는 프레임까지만 변환했습니다.")
        return "\n".join(lines)


@dataclass
class SizeEstimate:
    size: int  # 예상 출력 크기(bytes)
    exact: bool  # 모든 프레임을 실제로 인코딩해 계산했으면 True(실제 결과와 같음)
    input_size: int


def container_for_path(path: str) -> str:
    return "lottie" if path.lower().endswith(".lottie") else "json"


def default_output_path(input_path: str, container: str = "json") -> str:
    return os.path.splitext(input_path)[0] + "." + container


def _validate_options(width, colors, fps, embed_format, container):
    if width is not None and (not isinstance(width, int) or not 1 <= width <= MAX_DIMENSION):
        raise ConversionError(f"가로 크기는 1~{MAX_DIMENSION} 사이의 정수여야 합니다.")
    if colors is not None and (not isinstance(colors, int) or not 2 <= colors <= 256):
        raise ConversionError("색상 수는 2~256 사이의 정수여야 합니다.")
    if fps is not None and (not isinstance(fps, int) or not 1 <= fps <= 60):
        raise ConversionError("FPS는 1~60 사이의 정수여야 합니다.")
    if embed_format not in EMBED_FORMATS:
        raise ConversionError(f"이미지 형식은 {', '.join(EMBED_FORMATS)} 중 하나여야 합니다.")
    if container not in CONTAINERS:
        raise ConversionError(f"출력 형식은 {', '.join(CONTAINERS)} 중 하나여야 합니다.")


# --- GIF 해석과 합성 -------------------------------------------------------------

@dataclass
class GifFrame:
    x: int
    y: int
    w: int
    h: int
    disposal: int
    transparency: Optional[int]
    duration: int  # ms (브라우저 규칙 적용 후)
    color_table: Optional[bytes]  # 로컬 색상표(없으면 전역 색상표 사용)
    interlace: bool
    start: int  # 파일에서 LZW 최소 코드 크기 바이트 위치
    end: int  # 이미지 데이터 끝(블록 종결자 다음) 위치


@dataclass
class GifInfo:
    width: int
    height: int
    color_table: Optional[bytes]
    frames: list
    truncated: bool


def _frame_ms(delay_cs: int) -> int:
    ms = delay_cs * 10
    return ms if ms > 10 else DEFAULT_FRAME_MS


def _skip_sub_blocks(data: bytes, pos: int) -> int:
    while True:
        n = data[pos]  # 파일이 끝나면 IndexError → 손상으로 처리
        pos += 1
        if n == 0:
            return pos
        pos += n
        if pos > len(data):
            raise IndexError("sub-block past end of file")


def _read_header(data: bytes):
    """(가로, 세로, 전역 색상표, 다음 위치). GIF가 아니면 ConversionError."""
    if data[:6] not in (b"GIF87a", b"GIF89a"):
        try:
            with Image.open(io.BytesIO(data)) as im:
                fmt = im.format
        except Exception as e:  # PIL.UnidentifiedImageError 등
            raise ConversionError(f"이미지를 열 수 없습니다: {e}")
        raise ConversionError(f"GIF 파일이 아닙니다 (감지된 형식: {fmt}).")
    if len(data) < 13:
        raise ConversionError("GIF 헤더가 손상되었습니다.")
    width, height, flags = struct.unpack_from("<HHB", data, 6)
    pos = 13
    table = None
    if flags & 0x80:
        n = 3 << ((flags & 7) + 1)
        table = data[pos:pos + n]
        pos += n
        if len(table) < n:
            raise ConversionError("GIF 헤더가 손상되었습니다.")
    if width == 0 or height == 0:
        raise ConversionError("GIF 화면 크기가 0입니다.")
    return width, height, table, pos


def _parse_frames(data: bytes, pos: int, check_cancel=lambda: None):
    """이미지 블록 목록과 손상 여부. 픽셀은 디코딩하지 않는다(빠름)."""
    frames = []
    gce = None
    truncated = False
    try:
        while True:
            check_cancel()
            block = data[pos]
            pos += 1
            if block == 0x3B:  # 끝
                break
            if block == 0x00:  # 일부 인코더가 블록 사이에 넣는 패딩: 브라우저처럼 무시
                continue
            if block == 0x21:  # 확장 블록
                label = data[pos]
                pos += 1
                if label == 0xF9 and data[pos] >= 4:  # 그래픽 제어 확장
                    packed, delay, index = struct.unpack_from("<BHB", data, pos + 1)
                    gce = ((packed >> 2) & 7, index if packed & 1 else None, delay)
                pos = _skip_sub_blocks(data, pos)
            elif block == 0x2C:  # 이미지
                x, y, w, h, packed = struct.unpack_from("<HHHHB", data, pos)
                pos += 9
                table = None
                if packed & 0x80:
                    n = 3 << ((packed & 7) + 1)
                    table = data[pos:pos + n]
                    pos += n
                start = pos
                pos = _skip_sub_blocks(data, pos + 1)
                disposal, transparency, delay = gce or (0, None, 0)
                frames.append(GifFrame(x, y, w, h, disposal, transparency, _frame_ms(delay), table,
                                       bool(packed & 0x40), start, pos))
                gce = None
            else:
                raise ValueError(f"알 수 없는 블록 0x{block:02x}")
    except (IndexError, struct.error, ValueError):
        truncated = True  # 끝부분이 잘렸거나 손상됨: 온전히 읽은 프레임까지만 사용
    if not frames:
        raise ConversionError("GIF에 읽을 수 있는 프레임이 없습니다.")
    return frames, truncated


_GRAY_TABLE = bytes(v for i in range(256) for v in (i, i, i))


def _decode_frame(data: bytes, frame: GifFrame, global_table) -> Optional[Image.Image]:
    """프레임 하나의 픽셀을 RGBA로 디코딩한다(투명 인덱스는 알파 0).

    프레임만 담은 작은 GIF를 만들어 Pillow로 디코딩한다. 합성은 하지 않는다.
    """
    if frame.w == 0 or frame.h == 0:
        return None
    table = frame.color_table or global_table or _GRAY_TABLE
    bits = (len(table) // 3).bit_length() - 1
    parts = [b"GIF89a", struct.pack("<HHBBB", frame.w, frame.h, 0x80 | (bits - 1), 0, 0), table]
    if frame.transparency is not None:
        parts.append(struct.pack("<BBBBHBB", 0x21, 0xF9, 4, 1, 0, frame.transparency, 0))
    parts.append(struct.pack("<BHHHHB", 0x2C, 0, 0, frame.w, frame.h,
                             0x40 if frame.interlace else 0))
    parts.append(data[frame.start:frame.end])
    parts.append(b"\x3b")
    with Image.open(io.BytesIO(b"".join(parts))) as im:
        im.load()
        return im.convert("RGBA")


def _composite(data: bytes, gif: GifInfo, count: int, wanted, check_cancel):
    """프레임 0..count-1을 브라우저 규칙으로 합성하며 wanted에 든 프레임의 화면을 (인덱스, RGBA)로 낸다.

    - 캔버스는 투명으로 시작한다(GIF 배경색은 무시: 브라우저와 동일).
    - 디스포절 2: 다음 프레임 전에 그 영역을 투명으로 지운다.
    - 디스포절 3(및 4): 다음 프레임 전에 그 프레임을 그리기 직전 화면으로 되돌린다.
    """
    canvas = Image.new("RGBA", (gif.width, gif.height), (0, 0, 0, 0))
    saved = None
    prev = None
    for i in range(count):
        check_cancel()
        frame = gif.frames[i]
        if prev is not None:
            if prev.disposal == 2:
                canvas.paste((0, 0, 0, 0), (prev.x, prev.y, min(prev.x + prev.w, gif.width),
                                            min(prev.y + prev.h, gif.height)))
            elif prev.disposal in (3, 4) and saved is not None:
                canvas = saved
        saved = canvas.copy() if frame.disposal in (3, 4) else None
        try:
            pixels = _decode_frame(data, frame, gif.color_table)
        except (OSError, ValueError, SyntaxError, EOFError) as e:  # LZW 데이터가 중간에 끊김 등
            raise _UndecodableFrame(i, e)
        if pixels is not None and frame.x < gif.width and frame.y < gif.height:
            w = min(frame.w, gif.width - frame.x)
            h = min(frame.h, gif.height - frame.y)
            if (w, h) != pixels.size:
                pixels = pixels.crop((0, 0, w, h))
            canvas.alpha_composite(pixels, dest=(frame.x, frame.y))
        prev = frame
        if i in wanted:
            yield i, canvas.copy()


class _UndecodableFrame(Exception):
    def __init__(self, index, error):
        super().__init__(f"frame {index}: {error}")
        self.index, self.error = index, error


def _read_gif(input_path: str):
    if not os.path.isfile(input_path):
        raise ConversionError(f"입력 파일을 찾을 수 없습니다: {input_path}")
    with open(input_path, "rb") as fp:
        return fp.read()


# --- 타이밍 --------------------------------------------------------------------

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


# --- 이미지 처리 -----------------------------------------------------------------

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
    """완전 투명 픽셀을 (0,0,0,0)으로 통일한다(투명 픽셀의 RGB는 화면에 영향이 없다).

    알파가 0/255뿐인 이미지 전용(GIF 합성 결과와 무손실 팔레트 검사 대상이 그렇다).
    미리 곱한 알파(RGBa)로 갔다 오면 알파 0은 RGB가 0이 되고 알파 255는 그대로 남는다.
    """
    return frame.convert("RGBa").convert("RGBA")


def _binarize_alpha(frame: Image.Image) -> Image.Image:
    """알파를 128 기준으로 0/255로 나눈다(손실 모드의 팔레트 변환과 같은 기준)."""
    out = Image.new("RGBA", frame.size, (0, 0, 0, 0))
    out.paste(frame.convert("RGB"), mask=frame.getchannel("A").point(lambda a: 255 if a >= 128 else 0))
    return out


def _encodable(image: Image.Image, colors: Optional[int]) -> Image.Image:
    """인코딩할 이미지: colors가 있으면 그 색 수로 양자화, 없으면 가능할 때만 무손실 팔레트."""
    if colors:
        return _to_palette(image, colors, lossless=False)
    # GIF 프레임은 대부분 256색 이하라 화질 손실 없이 팔레트 PNG로 용량이 크게 줄어든다.
    return _to_palette(image, 256, lossless=True) or image


def _encode(image: Image.Image, fmt: str) -> bytes:
    buf = io.BytesIO()
    if fmt == "png":
        image.save(buf, format="PNG", optimize=True)
    else:
        if image.mode == "P":
            image = image.convert("RGBA")
        image.save(buf, format="WEBP", lossless=True, method=6)
    return buf.getvalue()


def _encode_job(image: Image.Image, quant: Optional[int], fmt: str):
    """작업 스레드에서 실행: (인코딩된 바이트, 중복 판정용 해시)."""
    encoded = _encode(_encodable(image, quant), fmt)
    return encoded, hashlib.sha1(encoded).hexdigest()


def _encode_workers(pixels: int) -> int:
    """프레임 처리에 쓸 작업 스레드 수.

    실행 중인 작업마다 화면 크기에 비례하는 메모리(픽셀당 수십 바이트)를 쓰므로,
    동시에 실행하는 작업의 픽셀 수가 PARALLEL_PIXELS를 넘지 않게 한다(큰 화면일수록 적게).
    그 밖에 결과를 기다리는 프레임(작업 스레드 수의 약 1.5배)도 메모리에 머문다.
    실측(2000x2000): 작업 스레드 6개, 최대 메모리 약 0.6~0.8GB(순차 처리는 약 0.25GB).
    """
    by_memory = PARALLEL_PIXELS // max(1, pixels)
    return max(1, min(MAX_WORKERS, os.cpu_count() or 1, by_memory))


def _delta_patch(current: Image.Image, previous: Image.Image, keyframe_area: int):
    """previous 화면 위에 덧그려 current가 되는 (패치 이미지, x, y).

    - 바뀐 게 없으면 (None, 0, 0)
    - 덧그리기로 만들 수 없으면(바뀐 픽셀이 투명/반투명해짐) 또는 바뀐 픽셀이 keyframe_area개보다 많으면 None
    """
    diff = ImageChops.difference(current, previous)
    bbox = diff.getbbox(alpha_only=False)
    if bbox is None:
        return None, 0, 0
    x0, y0 = bbox[:2]
    bands = diff.crop(bbox).split()
    changed = bands[0]
    for band in bands[1:]:
        changed = ImageChops.lighter(changed, band)
    changed = changed.point(lambda v: 255 if v else 0)
    if changed.histogram()[255] > keyframe_area:  # 거의 전부 바뀜: 키프레임이 낫다
        return None
    region = current.crop(bbox)
    # 바뀐 픽셀이 불투명하지 않으면 위에 덧그려서는 이전 픽셀을 지울 수 없다.
    if ImageChops.subtract(changed, region.getchannel("A")).getbbox() is not None:
        return None
    patch = Image.new("RGBA", region.size, (0, 0, 0, 0))
    patch.paste(region, mask=changed)  # 바뀌지 않은 픽셀은 투명(아래 레이어가 보임)
    return patch, x0, y0


def _same_file(a: str, b: str) -> bool:
    if os.path.exists(a) and os.path.exists(b):
        return os.path.samefile(a, b)  # 심볼릭 링크, 대소문자만 다른 경로 등
    return os.path.realpath(a) == os.path.realpath(b)


# --- Lottie 구성/저장 -------------------------------------------------------------

def _image_layer(ind, ref_id, x, y, ip, op, name):
    return {
        "ddd": 0, "ind": ind, "ty": 2, "nm": name, "refId": ref_id, "sr": 1,
        "ks": {
            "o": {"a": 0, "k": 100}, "r": {"a": 0, "k": 0},
            "p": {"a": 0, "k": [x, y, 0]}, "a": {"a": 0, "k": [0, 0, 0]},
            "s": {"a": 0, "k": [100, 100, 100]},
        },
        "ao": 0, "ip": ip, "op": op, "st": 0, "bm": 0,
    }


@dataclass
class _Build:
    """변환 중간 결과: Lottie 구조(이미지 데이터 제외) + 이미지 바이트."""
    animation: dict
    images: dict  # 에셋 id → 인코딩된 이미지 바이트
    embed_format: str
    source_frames: int
    output_frames: int
    duration_ms: int
    truncated: bool
    keyframes: int
    processed_segments: int
    total_segments: int
    keyframe_bytes: int
    delta_bytes: int


def _serialize(build: _Build, container: str) -> bytes:
    anim = dict(build.animation)
    ext = build.embed_format
    assets = []
    for asset in anim["assets"]:
        asset = dict(asset)
        data = build.images[asset["id"]]
        if container == "json":
            asset.update(u="", p=f"data:image/{ext};base64," + base64.b64encode(data).decode("ascii"),
                         e=1)
        else:
            asset.update(u="/images/", p=f"{asset['id']}.{ext}", e=0)
        assets.append(asset)
    anim["assets"] = assets
    text = json.dumps(anim, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    if container == "json":
        return text

    # dotLottie v1: manifest.json + animations/<id>.json + images/<파일>
    anim_id = "animation"
    manifest = {
        "version": "1", "generator": "gif-to-lottie", "author": "", "revision": 1,
        "animations": [{"id": anim_id, "speed": 1, "loop": True, "autoplay": True,
                        "direction": 1, "playMode": "normal"}],
        "activeAnimationId": anim_id,
    }
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("manifest.json", json.dumps(manifest), compress_type=zipfile.ZIP_DEFLATED)
        zf.writestr(f"animations/{anim_id}.json", text, compress_type=zipfile.ZIP_DEFLATED)
        for asset in assets:  # PNG/WebP는 이미 압축되어 있으므로 그대로 저장
            zf.writestr(f"images/{asset['p']}", build.images[asset["id"]],
                        compress_type=zipfile.ZIP_STORED)
    return buf.getvalue()


def read_lottie(path: str) -> dict:
    """저장된 Lottie JSON 또는 dotLottie를 이미지가 임베드된 Lottie dict로 읽는다(미리보기용)."""
    if not zipfile.is_zipfile(path):
        with open(path, encoding="utf-8") as fp:
            return json.load(fp)
    with zipfile.ZipFile(path) as zf:
        manifest = json.loads(zf.read("manifest.json"))
        anim_id = manifest.get("activeAnimationId") or manifest["animations"][0]["id"]
        anim = json.loads(zf.read(f"animations/{anim_id}.json"))
        for asset in anim.get("assets", []):
            if "p" in asset and asset.get("e") == 0 and "u" in asset:
                name = asset["u"].strip("/") + "/" + asset["p"]
                ext = asset["p"].rsplit(".", 1)[-1]
                data = base64.b64encode(zf.read(name)).decode("ascii")
                asset.update(u="", p=f"data:image/{ext};base64,{data}", e=1)
        return anim


# --- 변환 ----------------------------------------------------------------------

def convert_gif_to_lottie(
    input_path: str,
    output_path: Optional[str] = None,
    width: Optional[int] = None,
    colors: Optional[int] = None,
    fps: Optional[int] = None,
    embed_format: str = "png",
    progress: Optional[Callable[[str], None]] = None,
    cancel_event=None,
    container: Optional[str] = None,
    delta: bool = True,
) -> ConversionResult:
    """GIF 파일을 Lottie JSON(.json) 또는 dotLottie(.lottie)로 변환한다.

    container를 생략하면 출력 파일 확장자로 정한다(.lottie면 dotLottie, 그 외 JSON).
    delta=False면 모든 프레임을 전체 화면 이미지로 저장한다(구형 플레이어 호환용).
    실패 시 ConversionError, cancel_event(threading.Event)가 설정되면 ConversionCancelled.
    어떤 경우든 실패하면 출력 파일은 건드리지 않고 임시 파일도 남기지 않는다.
    """
    if container is None:
        container = container_for_path(output_path) if output_path else "json"
    _validate_options(width, colors, fps, embed_format, container)
    output_path = output_path or default_output_path(input_path, container)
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

    check_cancel = _canceller(cancel_event)
    report = progress or (lambda msg: None)
    with _wrap_errors():
        data = _read_gif(input_path)
        build = _build(data, width, colors, fps, embed_format, delta, report, check_cancel)
        check_cancel()
        report(Progress(3, f"{'dotLottie' if container == 'lottie' else 'JSON'} 저장 중..."))
        payload = _serialize(build, container)
        _write_atomic(target_path, payload, check_cancel)

    anim = build.animation
    return ConversionResult(
        output_path=output_path, width=anim["w"], height=anim["h"], fps=anim["fr"],
        source_frames=build.source_frames, output_frames=build.output_frames,
        unique_images=len(build.images), duration_ms=build.duration_ms,
        input_size=len(data), output_size=os.path.getsize(target_path),
        truncated=build.truncated, container=container, keyframes=build.keyframes,
    )


def estimate_output_size(
    input_path: str,
    width: Optional[int] = None,
    colors: Optional[int] = None,
    fps: Optional[int] = None,
    embed_format: str = "png",
    container: str = "json",
    delta: bool = True,
    cancel_event=None,
    max_pixels: int = 6_000_000,
) -> SizeEstimate:
    """앞부분 프레임 일부만 인코딩해 결과 크기를 추정한다(GUI 옵션 변경 시 미리 보여주기용).

    프레임 수 × 화면 크기가 max_pixels 이하로 처리되도록 표본 수를 정한다.
    모든 프레임을 처리했다면 실제 결과와 같은 크기(exact=True)를 돌려준다.
    """
    _validate_options(width, colors, fps, embed_format, container)
    check_cancel = _canceller(cancel_event)
    with _wrap_errors():
        data = _read_gif(input_path)
        build = _build(data, width, colors, fps, embed_format, delta, lambda m: None,
                       check_cancel, max_pixels=max_pixels)
        if build.processed_segments >= build.total_segments:
            return SizeEstimate(len(_serialize(build, container)), True, len(data))
        # 앞부분 표본의 키프레임/델타 평균 크기로 전체를 추정한다.
        n_total = build.total_segments
        n_key = max(1, math.ceil(n_total / (MAX_CHAIN + 1))) if delta else n_total
        sample_keys = build.keyframes
        sample_deltas = build.processed_segments - sample_keys
        key_avg = build.keyframe_bytes / max(1, sample_keys)
        delta_avg = build.delta_bytes / sample_deltas if sample_deltas else key_avg
        if delta and sample_deltas:
            # 표본에서 (첫 프레임 외에) 키프레임이 나온 비율만큼 키프레임이 더 생긴다고 본다.
            extra_ratio = (sample_keys - 1) / max(1, build.processed_segments - 1)
            n_key = max(n_key, 1 + round((n_total - 1) * extra_ratio))
        image_bytes = key_avg * n_key + delta_avg * (n_total - n_key)

        def stored(n):  # 이미지 n바이트가 파일에서 차지하는 크기
            return 4 * math.ceil(n / 3) + 22 if container == "json" else n  # base64 + 데이터 URI 머리
        # 레이어 정보 등 이미지 외의 크기: 표본의 레이어를 전체 길이만큼 반복한 뼈대를 실제로 저장해 잰다.
        # (dotLottie는 JSON이 zip으로 압축되고, 길수록 압축이 잘 되므로 단순 비례로는 크게 틀린다.)
        layers = build.animation["layers"]
        n_layers = max(len(layers), round(len(layers) * n_total / build.processed_segments))
        skeleton = dict(build.animation, layers=[layers[i % len(layers)] for i in range(n_layers)])
        sized = _Build(**{**build.__dict__, "animation": skeleton})
        overhead = len(_serialize(sized, container)) - sum(stored(len(v)) for v in build.images.values())
        if container == "json":
            image_bytes *= 4 / 3
        return SizeEstimate(int(image_bytes + overhead), False, len(data))


def _canceller(cancel_event):
    def check_cancel():
        if cancel_event is not None and cancel_event.is_set():
            raise ConversionCancelled("변환이 취소되었습니다.")
    return check_cancel


class _wrap_errors:
    """예상 못한 예외를 사용자용 ConversionError로 바꾼다."""

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        if exc_type is None or issubclass(exc_type, ConversionError):
            return False
        if issubclass(exc_type, MemoryError):
            raise ConversionError("메모리가 부족합니다. 가로 크기나 FPS를 줄여서 다시 시도하세요.")
        if issubclass(exc_type, Exception):  # Pillow의 ValueError/OSError, DecompressionBombError 등
            raise ConversionError(f"변환 중 오류가 발생했습니다: {exc}") from exc
        return False  # KeyboardInterrupt 등은 그대로


def _write_atomic(target_path: str, payload: bytes, check_cancel):
    fd, tmp_path = tempfile.mkstemp(suffix=".tmp", dir=os.path.dirname(target_path))
    try:
        with os.fdopen(fd, "wb") as fp:
            fp.write(payload)
        check_cancel()
        os.chmod(tmp_path, 0o666 & ~_UMASK)  # mkstemp 기본값 0600 대신 일반 파일 권한
        os.replace(tmp_path, target_path)
    except BaseException:
        if os.path.exists(tmp_path):
            os.remove(tmp_path)
        raise


def _output_size(src_w, src_h, width):
    if width:
        size = (width, max(1, round(src_h * width / src_w)))
    else:
        size = (src_w, src_h)
    if max(size) > MAX_DIMENSION:
        raise ConversionError(
            f"출력 크기 {size[0]}x{size[1]}가 너무 큽니다(최대 {MAX_DIMENSION}px). "
            "가로 크기를 줄여주세요.")
    return size


def _build(data, width, colors, fps, embed_format, delta, report, check_cancel, max_pixels=None):
    report(Progress(1, "GIF 프레임 읽는 중..."))
    src_w, src_h, table, pos = _read_header(data)
    # 프레임을 디코딩하기 전에(헤더 정보만으로) 크기를 검사해 거대한 GIF로 메모리를 낭비하지 않는다.
    _output_size(src_w, src_h, width)
    frames, truncated = _parse_frames(data, pos, check_cancel)
    while True:
        try:
            return _build_frames(data, src_w, src_h, table, frames, truncated, width, colors, fps,
                                 embed_format, delta, report, check_cancel, max_pixels)
        except _UndecodableFrame as e:
            # 픽셀 데이터가 중간에 끊긴 프레임: 브라우저(Chrome)처럼 그 앞 프레임까지만 쓴다.
            if e.index == 0:
                raise ConversionError(f"GIF의 첫 프레임을 디코딩할 수 없습니다: {e.error}")
            frames, truncated = frames[:e.index], True


def _build_frames(data, src_w, src_h, table, frames, truncated, width, colors, fps, embed_format,
                  delta, report, check_cancel, max_pixels):
    # 브라우저처럼, 첫 프레임이 논리 화면보다 크면 화면을 그만큼 넓힌다.
    src_w = max(src_w, frames[0].x + frames[0].w)
    src_h = max(src_h, frames[0].y + frames[0].h)
    size = _output_size(src_w, src_h, width)
    gif = GifInfo(src_w, src_h, table, frames, truncated)
    durations = [f.duration for f in frames]
    out_fps = fps or _auto_fps(durations)
    segments, total_slots = _build_segments(durations, out_fps)

    # 리사이즈나 색상 수 지정은 손실 모드: 알파를 0/255로 나누고 양자화한다.
    lossy = colors is not None or size != (src_w, src_h)
    quant = (colors or 256) if lossy else None
    full_area = size[0] * size[1]

    limit = len(segments)
    if max_pixels is not None:
        limit = max(3, min(limit, max_pixels // max(1, src_w * src_h)))
    segments_done = segments[:limit]
    wanted = {src: (start, end) for src, start, end in segments_done}

    images = {}  # 에셋 id → 바이트
    asset_ids = {}  # 바이트 해시 → 에셋 id (동일한 이미지는 한 번만 임베드)
    assets = []
    placed = []  # 레이어 [에셋 id, x, y, 시작 슬롯, 이름, 이미지 가로, 세로] — 키프레임이 나올 때까지 보인다
    layers_by_time = []  # (에셋 id, x, y, ip, op, 이름)
    previous = None
    chain = 0
    keyframes = keyframe_bytes = delta_bytes = 0
    total = len(segments_done)
    report(Progress(2, f"프레임 인코딩 중... (0/{total})", 0, total))

    # 합성과 델타 판정은 앞 프레임에 의존하므로 이 스레드에서 차례로 하고, 프레임마다 독립적인
    # 양자화·인코딩(대부분의 시간)은 작업 스레드에 나눈다. Pillow는 이 연산 중 GIL을 놓는다.
    # 결과는 프레임 순서대로 받아 처리하므로 에셋 id와 출력은 순차 처리와 같다.
    pending = deque()  # (Future 또는 None(바뀐 것 없음), 레이어, 종류) — 프레임 순서
    done = 0

    def finish_oldest():
        nonlocal done, keyframes, keyframe_bytes, delta_bytes
        future, layer, kind = pending.popleft()
        if future is not None:
            encoded, digest = future.result()
            # 추정용 바이트 합계: 이미 있는 이미지(중복)는 다시 저장되지 않으므로 0으로 센다.
            new_bytes = 0 if digest in asset_ids else len(encoded)
            if kind == "key":
                keyframes += 1
                keyframe_bytes += new_bytes
            else:
                delta_bytes += new_bytes
            if digest not in asset_ids:
                asset_id = f"img_{len(asset_ids)}"
                asset_ids[digest] = asset_id
                images[asset_id] = encoded
                assets.append({"id": asset_id, "w": layer[5], "h": layer[6]})
            layer[0] = asset_ids[digest]
        done += 1
        if done % max(1, total // 20) == 0 or done == total:
            report(Progress(2, f"프레임 인코딩 중... ({done}/{total})", done, total))

    def prepare(frame):  # 작업 스레드: 리사이즈와 알파 정리(프레임마다 독립적)
        if frame.size != size:
            frame = frame.resize(size, Image.LANCZOS)
        return _binarize_alpha(frame) if lossy else _normalize_transparent(frame)

    def prepared():  # 합성한 프레임을 미리 몇 개씩 작업 스레드에 넘기고, 순서대로 결과를 낸다
        # 미리 넘기는 수는 작업 스레드의 절반: 더 늘려도 빨라지지 않고 메모리만 쓴다(실측).
        ahead = deque()
        for i, frame in _composite(data, gif, max(wanted) + 1, wanted, check_cancel):
            ahead.append((i, pool.submit(prepare, frame)))
            if len(ahead) > max(1, workers // 2):
                i, future = ahead.popleft()
                yield i, future.result()
        while ahead:
            check_cancel()
            i, future = ahead.popleft()
            yield i, future.result()

    workers = _encode_workers(max(full_area, src_w * src_h))
    with ThreadPoolExecutor(max_workers=workers) as pool:
        try:
            for i, current in prepared():
                start, _ = wanted[i]
                patch = None
                if delta and previous is not None and chain < MAX_CHAIN:
                    patch = _delta_patch(current, previous, KEYFRAME_AREA * full_area)
                if patch is not None and patch[0] is None:
                    # 직전 화면과 같음: 이미 그려진 레이어가 계속 보인다
                    pending.append((None, None, None))
                else:
                    if patch is None:  # 키프레임: 지금까지 쌓인 레이어를 모두 끝내고 전체 화면을 그린다
                        for layer in placed:
                            layers_by_time.append((layer, start))
                        placed = []
                        chain = 0
                        image, x, y, kind = current, 0, 0, "key"
                    else:
                        image, x, y = patch
                        chain += 1
                        kind = "delta"
                    # 에셋 id는 인코딩이 끝난 뒤 finish_oldest에서 채운다. 뒤 두 값은 에셋 크기.
                    layer = [None, x, y, start, f"frame {i} {kind}", image.width, image.height]
                    placed.append(layer)
                    future = pool.submit(_encode_job, image, quant, embed_format)
                    pending.append((future, layer, kind))
                previous = current
                # 메모리 사용을 제한하기 위해, 처리 중인 프레임이 너무 많으면 앞의 것부터 기다린다.
                while len(pending) > workers:
                    finish_oldest()
            while pending:
                check_cancel()
                finish_oldest()
        except BaseException:
            # 취소·오류: 아직 시작하지 않은 작업은 버리고, 실행 중인 작업만 끝나길 기다린다.
            pool.shutdown(wait=True, cancel_futures=True)
            raise
    end = segments_done[-1][2]
    for layer in placed:
        layers_by_time.append((layer, end))
    layers_by_time = [(ref, x, y, ip, op, name) for (ref, x, y, ip, name, _, _), op in layers_by_time]

    # Lottie는 목록의 앞 레이어가 위에 그려진다. 나중에 시작한 레이어(델타)가 위에 오도록 역순으로 둔다.
    layers_by_time.sort(key=lambda l: l[3])
    layers = [_image_layer(ind, ref, x, y, ip, op, name)
              for ind, (ref, x, y, ip, op, name) in enumerate(reversed(layers_by_time), start=1)]
    animation = {
        "v": "5.7.4", "fr": out_fps, "ip": 0, "op": total_slots, "w": size[0], "h": size[1],
        "nm": "gif-to-lottie", "ddd": 0, "assets": assets, "layers": layers, "markers": [],
    }
    return _Build(
        animation=animation, images=images, embed_format=embed_format,
        source_frames=len(frames), output_frames=len(segments), duration_ms=sum(durations),
        truncated=truncated, keyframes=keyframes, processed_segments=len(segments_done),
        total_segments=len(segments), keyframe_bytes=keyframe_bytes, delta_bytes=delta_bytes,
    )
