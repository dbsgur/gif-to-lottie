"""변환 결과 미리보기: 원본 GIF와 Lottie 재생 화면을 나란히 보여주는 HTML을 만들어 브라우저로 연다.

플레이어(lottie-web, MIT)는 assets/vendor/에 포함된 파일을 HTML 안에 그대로 넣으므로
인터넷 연결 없이 동작한다. dotLottie(.lottie)도 이미지를 다시 임베드해 같은 플레이어로 재생한다.
"""

from __future__ import annotations

import hashlib
import html
import json
import os
import pathlib
import re
import sys
import tempfile
import webbrowser
from typing import Optional

from gif2lottie import read_lottie

def _find_player() -> str:
    """lottie-web 파일 위치. 개발 환경에선 이 파일 옆 assets/, .app 번들에선 Contents/Resources/assets/.

    (번들에서는 이 모듈이 python313.zip 안에 들어가므로 __file__ 기준 경로를 쓸 수 없다.)
    """
    relative = os.path.join("assets", "vendor", "lottie_light.min.js")
    bases = [os.path.dirname(os.path.abspath(__file__)), os.environ.get("RESOURCEPATH", ""),
             os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(sys.executable))),
                          "Resources")]
    for base in bases:
        if base and os.path.isfile(os.path.join(base, relative)):
            return os.path.join(base, relative)
    return os.path.join(bases[0], relative)


PLAYER_PATH = _find_player()
PREVIEW_DIR = os.path.join(tempfile.gettempdir(), "gif-to-lottie-preview")

_TEMPLATE = """<!DOCTYPE html>
<html lang="ko">
<head>
<meta charset="utf-8">
<title>미리보기 · __TITLE__</title>
<style>
  :root { color-scheme: light; --line: #e2e5ea; --muted: #6b7280; --accent: #2563eb; }
  * { box-sizing: border-box; }
  body { margin: 0; font: 14px/1.5 -apple-system, BlinkMacSystemFont, "Apple SD Gothic Neo", sans-serif;
         background: #f5f6f8; color: #111827; }
  header { padding: 20px 28px 8px; }
  h1 { font-size: 18px; margin: 0 0 2px; word-break: break-all; }
  .meta { color: var(--muted); font-size: 13px; }
  main { display: flex; gap: 20px; padding: 12px 28px; flex-wrap: wrap; align-items: flex-start; }
  figure { margin: 0; background: #fff; border: 1px solid var(--line); border-radius: 12px; padding: 14px; }
  figcaption { font-weight: 600; margin-bottom: 10px; display: flex; justify-content: space-between; gap: 12px; }
  figcaption span { color: var(--muted); font-weight: 400; }
  .stage { display: grid; place-items: center; border-radius: 8px; overflow: hidden; }
  .stage > * { display: block; max-width: min(44vw, 720px); height: auto; }
  #lottie { overflow: hidden; }
  #lottie svg { display: block; }  /* inline이면 줄 높이만큼 아래에 틈이 생긴다 */
  .checker { background: repeating-conic-gradient(#e5e7eb 0 25%, #fff 0 50%) 0 0 / 16px 16px; }
  .white { background: #fff; } .dark { background: #1f2937; }
  .controls { display: flex; align-items: center; gap: 12px; padding: 6px 28px 24px; flex-wrap: wrap; }
  button, select { font: inherit; padding: 6px 12px; border-radius: 8px; border: 1px solid var(--line);
                   background: #fff; cursor: pointer; }
  button.primary { background: var(--accent); color: #fff; border-color: var(--accent); min-width: 84px; }
  input[type=range] { width: 260px; accent-color: var(--accent); }
  .counter { font-variant-numeric: tabular-nums; color: var(--muted); min-width: 120px; }
</style>
</head>
<body>
<header>
  <h1>__TITLE__</h1>
  <div class="meta">__META__</div>
</header>
<main>
  __GIF_FIGURE__
  <figure>
    <figcaption>Lottie <span>lottie-web __PLAYER_VERSION__</span></figcaption>
    <div class="stage checker"><div id="lottie" style="width:__W__px;aspect-ratio:__W__/__H__"></div></div>
  </figure>
</main>
<div class="controls">
  <button class="primary" id="play">일시정지</button>
  <input type="range" id="seek" min="0" max="__LAST__" value="0">
  <span class="counter" id="counter"></span>
  <label>배경 <select id="bg">
    <option value="checker">체크무늬(투명)</option><option value="white">흰색</option><option value="dark">어두운색</option>
  </select></label>
</div>
<script>__PLAYER__</script>
<script id="animation-data" type="application/json">__DATA__</script>
<script>
  const data = JSON.parse(document.getElementById('animation-data').textContent);
  const anim = lottie.loadAnimation({
    container: document.getElementById('lottie'), renderer: 'svg', loop: true, autoplay: true,
    animationData: data,
  });
  window.anim = anim;
  const play = document.getElementById('play'), seek = document.getElementById('seek');
  const counter = document.getElementById('counter');
  const update = () => {
    const f = Math.floor(anim.currentFrame);
    seek.value = f;
    counter.textContent = `프레임 ${f + 1} / ${data.op - data.ip} · ${(f / data.fr).toFixed(2)}초`;
  };
  anim.addEventListener('enterFrame', update);
  anim.addEventListener('DOMLoaded', update);
  play.onclick = () => {
    if (anim.isPaused) { anim.play(); play.textContent = '일시정지'; }
    else { anim.pause(); play.textContent = '재생'; }
  };
  seek.oninput = () => { anim.goToAndStop(+seek.value, true); play.textContent = '재생'; update(); };
  document.getElementById('bg').onchange = (e) => {
    document.querySelectorAll('.stage').forEach(s => s.className = 'stage ' + e.target.value);
  };
</script>
</body>
</html>
"""


def _player_version(source: str) -> str:
    m = re.search(r'"(5\.\d+\.\d+)"', source)
    return m.group(1) if m else ""


def build_preview_html(lottie_path: str, gif_path: Optional[str] = None) -> str:
    """미리보기 HTML 문자열. gif_path가 있으면 원본 GIF를 옆에 함께 보여준다."""
    anim = read_lottie(lottie_path)
    with open(PLAYER_PATH, encoding="utf-8") as fp:
        player = fp.read()
    w, h = int(anim["w"]), int(anim["h"])
    frames = int(anim["op"] - anim["ip"])
    seconds = frames / anim["fr"]
    size = os.path.getsize(lottie_path)
    meta = (f"{w}×{h} · {anim['fr']:g}fps · {seconds:.2f}초 · {frames}프레임 · "
            f"{os.path.basename(lottie_path)} {size / 1024:,.1f} KB")
    gif_figure = ""
    if gif_path and os.path.isfile(gif_path):
        gif_url = pathlib.Path(os.path.abspath(gif_path)).as_uri()
        gif_figure = (
            '<figure><figcaption>원본 GIF <span>'
            f'{html.escape(os.path.basename(gif_path))} {os.path.getsize(gif_path) / 1024:,.1f} KB</span>'
            '</figcaption><div class="stage checker">'
            f'<img src="{html.escape(gif_url)}" width="{w}" height="{h}" alt="원본 GIF"></div></figure>')
    # </script>가 JSON 안에 있어도 스크립트가 끝나지 않도록 '</'를 이스케이프한다.
    data = json.dumps(anim, separators=(",", ":"), ensure_ascii=False).replace("</", "<\\/")
    replacements = {
        "__TITLE__": html.escape(os.path.basename(lottie_path)),
        "__META__": html.escape(meta),
        "__GIF_FIGURE__": gif_figure,
        "__PLAYER_VERSION__": _player_version(player),
        "__W__": str(w), "__H__": str(h), "__LAST__": str(max(0, frames - 1)),
        "__PLAYER__": player.replace("</script", "<\\/script"),
        "__DATA__": data,
    }
    # 한 번에 치환한다: 파일 이름 등에 자리표시자 문자열이 들어 있어도 다시 치환되지 않는다.
    pattern = re.compile("|".join(re.escape(k) for k in replacements))
    return pattern.sub(lambda m: replacements[m.group(0)], _TEMPLATE)


def write_preview(lottie_path: str, gif_path: Optional[str] = None) -> str:
    """미리보기 HTML을 임시 폴더에 쓰고 경로를 돌려준다(같은 결과 파일은 같은 경로를 덮어씀)."""
    os.makedirs(PREVIEW_DIR, exist_ok=True)
    key = hashlib.sha1(os.path.abspath(lottie_path).encode("utf-8")).hexdigest()[:10]
    stem = os.path.splitext(os.path.basename(lottie_path))[0]
    path = os.path.join(PREVIEW_DIR, f"{stem}-{key}.html")
    with open(path, "w", encoding="utf-8") as fp:
        fp.write(build_preview_html(lottie_path, gif_path))
    return path


def open_preview(lottie_path: str, gif_path: Optional[str] = None) -> str:
    path = write_preview(lottie_path, gif_path)
    webbrowser.open(pathlib.Path(path).as_uri())
    return path
