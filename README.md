<p align="center">
  <img src="assets/icon.png" width="128" alt="GIF to Lottie 앱 아이콘">
</p>

<h1 align="center">GIF to Lottie 변환기</h1>

<p align="center">GIF 애니메이션을 Lottie(JSON) 또는 dotLottie(.lottie) 파일로 변환합니다.<br>
명령줄(CLI)과 GUI 앱(PySide6, macOS .app 빌드 지원)을 제공합니다.</p>

<p align="center"><a href="https://github.com/dbsgur/gif-to-lottie/actions/workflows/ci.yml"><img src="https://github.com/dbsgur/gif-to-lottie/actions/workflows/ci.yml/badge.svg" alt="CI"></a></p>

- 결과 파일 하나로 재생됩니다(외부 이미지 파일 참조 없음).
- 옵션 없이 변환하면 브라우저에서 보이는 원본 GIF와 **픽셀 단위로 동일**하고, 재생 속도도 같습니다.
- 프레임마다 **바뀐 부분만** 저장하고, **dotLottie**로 저장하면 원본 GIF와 비슷한 용량이 됩니다.
- 여러 파일이나 폴더를 한 번에 변환하고, 결과를 원본과 나란히 **미리보기**할 수 있습니다.
- 외부 프로그램(gifsicle 등) 없이 Python 패키지만으로 동작합니다.

![원본 GIF와 변환된 Lottie 비교](docs/images/demo.gif)

> 왼쪽은 Chrome이 디코딩한 원본 `test.gif`, 오른쪽은 이 도구로 변환한 Lottie를
> [lottie-web](https://github.com/airbnb/lottie-web) 플레이어로 재생한 화면입니다(옵션 없이 변환, 픽셀 단위 동일).

## 동작 방식

1. GIF를 직접 해석해 프레임을 **브라우저(Chrome·Firefox)와 같은 규칙**으로 합성합니다.
   디스포절(0~4), 투명색, 로컬 팔레트, 화면 밖으로 나가는 프레임을 처리합니다.
   각 프레임의 픽셀 디코딩만 Pillow를 씁니다.
2. 첫 프레임은 화면 전체 이미지(키프레임)로, 이후 프레임은 **직전 화면에서 바뀐 픽셀만** 잘라낸
   이미지(델타)로 저장합니다. 델타 레이어는 키프레임 위에 차례로 덧그려집니다.
   다음 경우에는 다시 키프레임을 넣습니다.
   - 바뀐 픽셀이 투명해져 덧그리기로 표현할 수 없을 때
   - 화면 대부분이 바뀌었을 때
   - 델타가 40개 쌓였을 때(재생 중 한 번에 그리는 레이어 수를 제한하기 위해)
3. 이미지를 PNG(또는 WebP)로 인코딩해 Lottie 파일에 **임베드**합니다.
   - `.json`: 이미지를 base64 문자열로 넣은 단일 JSON
   - `.lottie`: 이미지 원본 바이트를 담은 zip([dotLottie](https://dotlottie.io/) v1 형식).
     base64가 없어 JSON보다 약 25% 작습니다.

용량을 줄이기 위해 다음도 자동으로 적용합니다.

- 256색 이하 이미지는 **무손실** 팔레트 PNG로 저장합니다(화질 손실 없음).
- 내용이 같은 이미지는 한 번만 저장합니다.
- 기본 FPS는 GIF의 가장 짧은 프레임 딜레이에 맞춰 정해지므로(최대 60) 프레임이 빠지지 않습니다.
  딜레이가 0 또는 10ms 이하인 프레임은 브라우저와 같이 100ms로 취급합니다.

### 검증

변환 결과는 아래 세 플레이어로 모든 프레임을 렌더링해, Chrome이 디코딩한 원본 GIF와 픽셀 단위로 비교했습니다.

- lottie-web canvas 렌더러
- lottie-web SVG 렌더러(미리보기 페이지)
- 공식 dotLottie 플레이어([dotlottie-web](https://github.com/LottieFiles/dotlottie-web), ThorVG)

비교 대상은 샘플 GIF와, 디스포절·투명색·로컬 팔레트·화면 밖 프레임을 무작위로 섞어 만든 GIF 12개입니다.
옵션 없이 변환했을 때 차이는 0이었습니다.

### 용량 예시

| 입력 | 옵션 | 결과 |
| --- | --- | --- |
| `test.gif` 185x256, 61프레임, 385KB | `.json`, 델타 끔(`--no-delta`) | 708KB |
| 〃 | `.json` (기본) | 537KB |
| 〃 | `.lottie` | **397KB** |
| 〃 | `.lottie --format webp` | **355KB** |
| 〃 | `.lottie --width 120 --colors 32 --fps 12` | 70KB |
| 2000x2000 실사 GIF, 61프레임, 13.4MB | `.json` | 22.6MB |
| 〃 | `.lottie --format webp` | 14.0MB |
| 〃 | `.lottie --width 400 --fps 15` | 1.1MB |

모든 옵션은 무손실입니다(`--width`, `--colors`를 쓴 행은 제외).
실사처럼 매 프레임 화면 전체가 바뀌는 GIF는 델타로 줄어드는 부분이 거의 없습니다.

## 설치

Python 3.12 이상을 권장합니다(3.12, 3.13에서 테스트).

```bash
python3 -m venv venv
source venv/bin/activate
pip install -r requirements.txt       # pillow, PySide6-Essentials
pip install -r requirements-dev.txt   # 개발용: + pytest, lottie, py2app
```

CLI만 쓸 거라면 `pip install pillow`만으로 충분합니다(PySide6는 GUI 전용).

## CLI

```bash
python convert.py animation.gif                        # → animation.json
python convert.py animation.gif -o animation.lottie    # → dotLottie (확장자로 결정)
python convert.py animation.gif --width 300 --fps 15 --colors 64 --preview
python convert.py a.gif b.gif gifs/ -o out/ --dotlottie   # 여러 파일·폴더를 한 번에
```

| 옵션 | 설명 |
| --- | --- |
| `-o`, `--output` | 출력 파일(입력 1개일 때) 또는 출력 폴더. 기본은 입력 파일 옆 `파일명.json` |
| `--dotlottie` | dotLottie(`.lottie`)로 저장. `-o`가 `.lottie`로 끝나면 자동 적용 |
| `--width` | 가로 크기(1~4096px). 세로는 비율에 맞춰 정해집니다 |
| `--colors` | 프레임당 색상 수(2~256). 투명 영역이 있으면 투명색 1개가 포함됩니다 |
| `--fps` | 출력 FPS(1~60). 원본보다 낮으면 프레임을 건너뛰며, 재생 시간은 유지됩니다 |
| `--format` | 임베드 이미지 형식: `png`(기본) 또는 `webp`(더 작지만 일부 네이티브 플레이어 미지원) |
| `--no-delta` | 모든 프레임을 전체 화면 이미지로 저장(용량 증가, 호환성 확인용) |
| `--preview` | 변환 후 브라우저에서 원본과 결과를 나란히 재생 |
| `-q`, `--quiet` | 진행 메시지 숨김 |

`--width`를 지정하면 리사이즈로 늘어난 색을 256색으로 다시 줄입니다(원본 GIF와 같은 수준).

여러 파일을 넘기거나 폴더를 넘기면(폴더 바로 아래의 `.gif`) 차례로 변환합니다.
`-o`는 이미 있는 폴더여야 하고, 출력 이름이 겹치면 시작 전에 알려줍니다.
한 파일이 실패해도 나머지는 계속 변환합니다.

```text
$ python convert.py test.gif -q
변환 완료! 'test.json' 파일이 생성되었습니다.
크기: 185x256, 34fps, 길이 2.64초
프레임: 원본 61개 → 출력 61개 (임베드 이미지 61개, 그중 전체 화면 2개)
원본 GIF: 384,880 bytes
Lottie JSON: 536,587 bytes
용량 증가: 39.4%

$ python convert.py test.gif -q -o test.lottie
...
dotLottie: 397,052 bytes
용량 증가: 3.2%

$ python convert.py test.gif -q --width 120 --colors 32 --fps 12 -o small.lottie
변환 완료! 'small.lottie' 파일이 생성되었습니다.
크기: 120x166, 12fps, 길이 2.64초
프레임: 원본 61개 → 출력 24개 (임베드 이미지 24개, 그중 전체 화면 1개)
원본 GIF: 384,880 bytes
dotLottie: 69,880 bytes
용량 감소: 81.8%

$ python convert.py examples test.gif --dotlottie -q
[1/3] 변환 완료! 'examples/bounce.lottie' 파일이 생성되었습니다.
[2/3] 변환 완료! 'examples/spinner.lottie' 파일이 생성되었습니다.
[3/3] 변환 완료! 'test.lottie' 파일이 생성되었습니다.

3개 중 3개 성공 · 합계 398,936 → 415,687 bytes
```

모두 성공하면 종료 코드 0을, 하나라도 실패하면 1을 반환합니다. 오류 메시지는 stderr로 출력합니다.

## 미리보기

CLI의 `--preview`나 GUI의 **미리보기** 버튼을 누르면, 원본 GIF와 변환 결과를 나란히 재생하는 페이지가 브라우저에서 열립니다.

![미리보기 페이지](docs/images/preview.png)

- 플레이어(lottie-web 5.13, MIT)는 `assets/vendor/`에 포함되어 있어 **인터넷 연결 없이** 동작합니다.
- 일시정지, 프레임 이동, 배경 바꾸기(투명 확인용 체크무늬, 흰색, 어두운색)를 지원합니다.
- `.lottie` 결과도 같은 플레이어로 재생합니다.
- 페이지는 임시 폴더(`gif-to-lottie-preview/`)에 만들어집니다.

## GUI

```bash
python gui_converter.py            # 또는 python gui_converter.py a.gif b.gif 폴더/
```

![GUI 실행 화면: 파일 선택과 예상 크기, 변환 완료, 여러 파일 변환](docs/images/gui.png)

<sub>왼쪽부터 GIF 선택(예상 크기 표시), 변환 완료, 여러 파일 변환 완료 화면입니다. macOS에서 실제 실행 화면을 캡처했습니다.</sub>

1. GIF 파일이나 폴더를 창에 **끌어다 놓거나**, 점선 영역을 클릭해 고릅니다(여러 개 가능).
   미리보기가 재생되고 크기·프레임 수·용량이 표시됩니다.
2. 필요하면 옵션을 조절합니다. 기본값(`원본 크기`, `원본 색상`, `원본 속도`)은 옵션을 쓰지 않는다는 뜻입니다.
   옵션을 바꾸면 **예상 크기**가 바로 다시 계산됩니다. 작은 GIF는 모든 프레임을 실제로 인코딩해 정확한 값을 보여주고,
   큰 GIF는 앞부분만 인코딩해 "약 …"으로 추정합니다.
3. 저장 형식(JSON / dotLottie)을 고릅니다. 저장 위치는 입력 파일 옆이 기본이며 **변경…**으로 바꿀 수 있습니다.
   여러 파일일 때는 저장 폴더를 고릅니다.
4. **변환 시작**을 누르면 진행률이 표시되고, 끝나면 결과 요약과 **미리보기**, **Finder에서 보기** 버튼이 나타납니다.

- 옵션과 마지막으로 연 폴더는 다음에 앱을 열 때도 유지됩니다.
- 변환 중에는 **취소** 버튼으로 멈출 수 있습니다. 임시 파일은 남지 않고, 여러 파일 중 이미 끝난 파일은 유지됩니다.
- 같은 이름의 파일이 있으면 덮어쓸지 한 번 묻습니다.
- 변환 중에 창을 닫으면 취소할지 묻고, 취소가 끝난 뒤 창이 닫힙니다.
- 변환과 예상 크기 계산은 별도 스레드에서 실행되므로 그동안에도 창이 멈추지 않습니다.

### macOS 앱(.app) 빌드

```bash
pip install -r requirements-dev.txt
python setup.py py2app                 # → dist/GIF to Lottie.app (유니버설, 약 130MB)
python setup.py py2app --thin=arm64    # Apple Silicon 전용 (약 87MB)
```

- py2app은 PySide6를 통째로 복사합니다(약 390MB). 그래서 `setup.py`가 빌드 직후 앱이 쓰는 Qt 모듈
  (QtCore, QtGui, QtWidgets)과 그 의존 라이브러리만 남기고 정리합니다.
- `--thin=arm64`(또는 `x86_64`)를 주면 유니버설 바이너리에서 해당 CPU용 코드만 남깁니다.
  이후 앱을 임시(ad-hoc) 서명으로 다시 서명합니다.

앱 아이콘은 `assets/icon.icns`가 쓰입니다. 원본은 `assets/icon.svg`이며, 수정했다면 아래처럼
다시 만들 수 있습니다(SVG를 크기별 PNG로 내보낸 뒤 macOS 기본 도구 `iconutil` 사용).

```bash
mkdir AppIcon.iconset
# AppIcon.iconset/에 icon_16x16.png, icon_16x16@2x.png, ..., icon_512x512@2x.png(1024px) 저장 후
iconutil -c icns AppIcon.iconset -o assets/icon.icns
```

### 자동 빌드 (GitHub Actions)

- **CI** (`.github/workflows/ci.yml`): push와 PR마다 테스트를 실행합니다.
  macOS에서는 GUI까지 전체를, Linux(Python 3.12, 3.13)에서는 변환·CLI를 테스트합니다.
- **Release** (`.github/workflows/release.yml`): `v`로 시작하는 태그를 push하면 `.app`을 두 가지로 빌드합니다
  (Apple Silicon 전용, 유니버설). 번들 안의 파이썬으로 변환이 되는지 확인한 뒤 zip으로 묶어 GitHub Releases에 올립니다.

  ```bash
  git tag v0.6.0 && git push origin v0.6.0
  ```

  Actions 탭에서 수동으로 실행하면 Releases에 올리지 않고 빌드 결과만 artifact로 남깁니다.

배포되는 앱은 Apple 개발자 인증서로 서명·공증되지 않았습니다. 처음 실행할 때 차단되면
**시스템 설정 → 개인정보 보호 및 보안**에서 **그래도 열기**를 누르세요.
터미널에서 `xattr -dr com.apple.quarantine "GIF to Lottie.app"`를 실행해도 됩니다.

## 안전장치

- 결과는 임시 파일에 쓴 뒤 교체하므로, 실패하거나 취소해도 기존 출력 파일이 손상되지 않습니다.
- 출력 경로가 입력 GIF와 같은 파일이면(대소문자만 다른 경로, 심볼릭 링크 포함) 거부합니다.
- 출력 크기가 가로·세로 4096px을 넘으면 프레임을 읽기 전에 거부합니다.
- 끝부분이 손상된 GIF는 읽을 수 있는 프레임까지만 변환하고 경고를 표시합니다.

## 알려진 제한

- 반투명 픽셀은 GIF처럼 투명/불투명 두 단계로 표현됩니다. 크기나 색상 수 옵션을 쓰면
  알파 128을 기준으로 나눕니다.
- 이미지를 그대로 담는 방식이라, 작은 GIF나 실사 GIF는 결과가 원본보다 커질 수 있습니다.
  이미지마다 PNG 헤더와 레이어 정보가 붙기 때문입니다. `--width`, `--fps`, `--colors`로 줄일 수 있습니다.
- WebP 이미지는 lottie-web과 dotLottie 플레이어에서는 재생되지만, 일부 네이티브 플레이어는 지원하지 않습니다.
  호환성이 중요하면 PNG(기본값)를 쓰세요.

## 파일 구성

| 파일 | 내용 |
| --- | --- |
| `gif2lottie.py` | 변환 핵심 로직: GIF 해석·합성, 델타 프레임, JSON/dotLottie 저장, 용량 추정 (CLI와 GUI가 공유) |
| `convert.py` | CLI |
| `gui_converter.py` | GUI (PySide6) |
| `preview.py` | 미리보기 HTML 생성 |
| `setup.py` | py2app 빌드 설정 (+ 불필요한 Qt 모듈 정리, `--thin`) |
| `tests/` | pytest 테스트 (변환, CLI, 미리보기, GUI) |
| `test.gif`, `examples/` | 샘플 GIF |
| `assets/` | 앱 아이콘 (`icon.svg` 원본, `icon.icns` macOS 앱용, `icon.png` 창/Dock용), `vendor/` lottie-web |
| `.github/workflows/` | CI, 릴리스 빌드 |
| `docs/images/` | README 이미지 |

## 테스트

```bash
pip install -r requirements-dev.txt
python -m pytest
```

GUI 테스트는 Qt의 `offscreen` 플랫폼으로 실행되어 화면이 없는 환경(CI 등)에서도 돌아갑니다.
대화상자는 테스트용 함수로 대체해 다음 흐름을 검증합니다.

- 파일 선택과 드래그 앤 드롭
- 여러 파일 변환
- 예상 크기 표시
- 변환, 취소, 창 닫기
- 설정 기억

PySide6가 없으면 GUI 테스트는 건너뜁니다.
