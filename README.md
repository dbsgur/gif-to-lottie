# GIF to Lottie 변환기

GIF 애니메이션을 Lottie(JSON) 파일로 변환합니다. CLI와 macOS GUI 앱을 제공합니다.

## 동작 방식

GIF의 각 프레임을 합성(디스포절/투명도 처리 포함)해 PNG(또는 WebP) 이미지로 Lottie 파일에
**임베드**하고, 프레임마다 해당 시간에만 보이는 이미지 레이어를 만듭니다.

- 결과 JSON 하나로 재생됩니다(외부 이미지 파일 참조 없음).
- 옵션을 주지 않으면 원본과 **픽셀 단위로 동일**하고 재생 속도도 같습니다.
- 256색 이하 프레임은 무손실 팔레트 PNG로 저장해 용량을 줄입니다.
- 내용이 같은 프레임은 이미지 하나만 저장합니다.

> 래스터 이미지를 담는 방식이라 Lottie 파일이 원본 GIF보다 커질 수 있습니다.
> 용량을 줄이려면 `--width`, `--fps`, `--colors`, `--format webp` 를 조합하세요.

### 알려진 제한

- 반투명 픽셀은 GIF와 같이 투명/불투명 두 단계로 표현됩니다(리사이즈·색상 수 옵션 사용 시 알파 128 기준).
- 투명색이 지정되지 않은 GIF에서 disposal 2(배경으로 지우기) 프레임은 Pillow 규칙대로 배경색으로
  채워집니다. 브라우저는 이 영역을 투명하게 지우므로, 다음 프레임이 화면 전체를 덮지 않는 드문
  GIF에서는 결과가 브라우저와 다를 수 있습니다.

## 설치

```bash
python3 -m venv venv
source venv/bin/activate
pip install -r requirements.txt
```

## CLI

```bash
python convert.py animation.gif                       # → animation.json
python convert.py animation.gif -o result.json --width 300 --fps 15 --colors 64
```

| 옵션 | 설명 |
| --- | --- |
| `-o`, `--output` | 출력 경로 (기본: 입력 파일명.json) |
| `--width` | 가로 크기(px), 세로는 비율 유지 |
| `--colors` | 프레임당 색상 수 (2~256) |
| `--fps` | 출력 FPS (1~60). 원본보다 낮으면 프레임을 건너뛰며, 재생 시간은 유지 |
| `--format` | 임베드 이미지 형식 `png`(기본) / `webp`(더 작지만 일부 네이티브 플레이어 미지원) |
| `-q` | 진행 메시지 숨김 |

## GUI

```bash
python gui_converter.py
```

macOS 앱(.app)으로 빌드:

```bash
pip install py2app
python setup.py py2app     # → dist/GIF to Lottie.app
```

## 테스트

```bash
pip install pytest
python -m pytest
```
