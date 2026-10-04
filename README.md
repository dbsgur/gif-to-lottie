<p align="center">
  <img src="assets/icon.png" width="128" alt="GIF to Lottie 앱 아이콘">
</p>

<h1 align="center">GIF to Lottie 변환기</h1>

<p align="center">GIF 애니메이션을 Lottie(JSON) 파일로 변환합니다.<br>
명령줄(CLI)과 GUI 앱(PySide6, macOS .app 빌드 지원)을 제공합니다.</p>

- 결과 JSON 파일 하나로 재생됩니다(외부 이미지 파일 참조 없음).
- 옵션 없이 변환하면 원본과 **픽셀 단위로 동일**하고, 재생 속도도 같습니다.
- 크기·색상 수·FPS를 줄여 용량을 조절할 수 있습니다.
- 외부 프로그램(gifsicle 등) 없이 Python 패키지만으로 동작합니다.

![원본 GIF와 변환된 Lottie 비교](docs/images/demo.gif)

> 왼쪽은 Chrome이 디코딩한 원본 `test.gif`, 오른쪽은 이 도구로 변환한 Lottie를
> [lottie-web](https://github.com/airbnb/lottie-web) 플레이어로 재생한 화면입니다(옵션 없이 변환, 픽셀 단위 동일).

## 동작 방식

1. GIF의 각 프레임을 합성합니다(디스포절, 투명도, 부분 프레임 처리 포함).
2. 프레임을 PNG(또는 WebP) 이미지로 인코딩해 Lottie 파일에 **임베드**합니다.
3. 프레임마다 해당 시간 구간에만 보이는 이미지 레이어를 만듭니다.

용량을 줄이기 위해 다음을 자동으로 적용합니다.

- 256색 이하 프레임은 **무손실** 팔레트 PNG로 저장합니다(화질 손실 없음, 보통 1/3 크기).
- 내용이 같은 프레임은 이미지를 한 번만 저장합니다.
- 기본 FPS는 GIF의 가장 짧은 프레임 딜레이에 맞춰 정해지므로(최대 60) 프레임이 빠지지 않습니다.
  딜레이가 0 또는 10ms 이하인 프레임은 브라우저와 같이 100ms로 취급합니다.

### 용량 예시

이미지를 그대로 담는 방식이라 Lottie 파일이 원본 GIF보다 커질 수 있습니다.

| 입력 | 옵션 | 결과 |
| --- | --- | --- |
| 185x256, 61프레임, 385KB | 없음 (무손실) | 714KB |
| 〃 | `--format webp` (무손실) | 657KB |
| 〃 | `--width 120 --colors 32 --fps 12` | 120KB |
| 2000x2000, 61프레임, 13.4MB | 없음 (무손실) | 22.6MB |
| 〃 | `--width 400 --fps 15` | 1.5MB |

## 설치

Python 3이 필요합니다(3.13에서 테스트).

```bash
python3 -m venv venv
source venv/bin/activate
pip install -r requirements.txt   # lottie, pillow, PySide6-Essentials
```

CLI만 쓸 거라면 `pip install lottie pillow`만으로 충분합니다(PySide6는 GUI 전용).

## CLI

```bash
python convert.py animation.gif                        # → animation.json
python convert.py animation.gif -o result.json --width 300 --fps 15 --colors 64
```

| 옵션 | 설명 |
| --- | --- |
| `-o`, `--output` | 출력 경로 (기본: 입력 파일과 같은 폴더의 `파일명.json`) |
| `--width` | 가로 크기(1~4096px). 세로는 비율에 맞춰 정해집니다 |
| `--colors` | 프레임당 색상 수(2~256). 투명 영역이 있으면 투명색 1개가 포함됩니다 |
| `--fps` | 출력 FPS(1~60). 원본보다 낮으면 프레임을 건너뛰며, 재생 시간은 유지됩니다 |
| `--format` | 임베드 이미지 형식: `png`(기본) 또는 `webp`(더 작지만 일부 네이티브 플레이어 미지원) |
| `-q`, `--quiet` | 진행 메시지 숨김 |

`--width`를 지정하면 리사이즈로 늘어난 색을 256색으로 다시 줄입니다(원본 GIF와 같은 수준).

변환이 끝나면 크기, FPS, 길이, 프레임 수, 용량 변화를 출력합니다.

```text
$ python convert.py test.gif -q
변환 완료! 'test.json' 파일이 생성되었습니다.
크기: 185x256, 34fps, 길이 2.64초
프레임: 원본 61개 → 출력 61개 (임베드 이미지 61개)
원본 GIF: 384,880 bytes
Lottie JSON: 714,263 bytes
용량 증가: 85.6%

$ python convert.py test.gif -q --width 120 --colors 32 --fps 12 -o small.json
변환 완료! 'small.json' 파일이 생성되었습니다.
크기: 120x166, 12fps, 길이 2.64초
프레임: 원본 61개 → 출력 24개 (임베드 이미지 24개)
원본 GIF: 384,880 bytes
Lottie JSON: 119,780 bytes
용량 감소: 68.9%
```

성공하면 종료 코드 0, 실패하면 1을 반환하고 오류 메시지를 stderr로 출력합니다.

## GUI

```bash
python gui_converter.py            # 또는 python gui_converter.py animation.gif
```

![GUI 실행 화면: 파일 선택과 옵션, 변환 진행, 완료](docs/images/gui.png)

<sub>왼쪽부터 GIF 선택·옵션 입력 → 변환 진행 → 완료. macOS에서 실제 실행 화면을 캡처했습니다.</sub>

1. GIF 파일을 창에 **끌어다 놓거나** 점선 영역을 클릭해 고릅니다. 미리보기가 재생되고 크기·프레임 수·용량이 표시됩니다.
2. 필요하면 옵션을 조절합니다. 기본값(`원본 크기`, `원본 색상`, `원본 속도`)은 옵션을 쓰지 않는다는 뜻입니다.
3. 저장 위치는 입력 파일 옆 `파일명.json`이 기본이며 **변경…**으로 바꿀 수 있습니다.
4. **변환 시작**을 누르면 진행률이 표시되고, 끝나면 결과 요약과 **Finder에서 보기** 버튼이 나타납니다.

- 변환 중에는 **취소** 버튼으로 멈출 수 있습니다. 임시 파일은 남지 않습니다.
- 같은 이름의 파일이 있으면 덮어쓸지 묻습니다.
- 변환 중에 창을 닫으면 취소할지 묻고, 취소가 끝난 뒤 창이 닫힙니다.
- 변환은 별도 스레드(QThread)에서 실행되어 변환 중에도 창이 멈추지 않습니다.

### macOS 앱(.app) 빌드

```bash
pip install py2app
python setup.py py2app     # → dist/GIF to Lottie.app (약 130MB)
```

py2app은 PySide6를 통째로 복사하므로(약 390MB), `setup.py`가 빌드 직후 앱이 쓰는 Qt 모듈
(QtCore, QtGui, QtWidgets)과 그 의존 라이브러리만 남기고 정리합니다.

앱 아이콘은 `assets/icon.icns`가 쓰입니다. 원본은 `assets/icon.svg`이며, 수정했다면 아래처럼
다시 만들 수 있습니다(SVG를 크기별 PNG로 내보낸 뒤 macOS 기본 도구 `iconutil` 사용).

```bash
mkdir AppIcon.iconset
# AppIcon.iconset/에 icon_16x16.png, icon_16x16@2x.png, ..., icon_512x512@2x.png(1024px) 저장 후
iconutil -c icns AppIcon.iconset -o assets/icon.icns
```

## 안전장치

- 결과는 임시 파일에 쓴 뒤 교체하므로, 실패하거나 취소해도 기존 출력 파일이 손상되지 않습니다.
- 출력 경로가 입력 GIF와 같은 파일이면(대소문자만 다른 경로, 심볼릭 링크 포함) 거부합니다.
- 출력 크기가 가로·세로 4096px을 넘으면 프레임을 읽기 전에 거부합니다.
- 끝부분이 손상된 GIF는 읽을 수 있는 프레임까지만 변환하고 경고를 표시합니다.

## 알려진 제한

- 반투명 픽셀은 GIF처럼 투명/불투명 두 단계로 표현됩니다. 크기나 색상 수 옵션을 쓰면
  알파 128을 기준으로 나눕니다.
- 투명색이 지정되지 않은 GIF의 disposal 2(배경으로 지우기) 프레임은 Pillow 규칙대로
  배경색으로 채워집니다. 브라우저는 이 영역을 투명하게 지우므로, 다음 프레임이 화면 전체를
  덮지 않는 드문 GIF에서는 결과가 브라우저와 다를 수 있습니다.

## 파일 구성

| 파일 | 내용 |
| --- | --- |
| `gif2lottie.py` | 변환 핵심 로직 (CLI와 GUI가 공유) |
| `convert.py` | CLI |
| `gui_converter.py` | GUI (PySide6) |
| `setup.py` | py2app 빌드 설정 (+ 불필요한 Qt 모듈 정리) |
| `tests/` | pytest 테스트 (변환, CLI, GUI) |
| `test.gif` | 테스트용 샘플 GIF |
| `assets/` | 앱 아이콘 (`icon.svg` 원본, `icon.icns` macOS 앱용, `icon.png` 창/Dock용) |
| `docs/images/` | README 이미지 |

## 테스트

```bash
pip install pytest
python -m pytest
```

GUI 테스트는 Qt의 `offscreen` 플랫폼으로 실행되어 화면이 없는 환경(CI 등)에서도 돌아갑니다.
대화상자는 테스트용 함수로 대체해, 파일 선택·드래그 앤 드롭·변환·취소·창 닫기 흐름을 검증합니다.
