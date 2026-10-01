# GIF to Lottie 변환기

이 프로젝트는 Python을 사용하여 GIF 애니메이션 파일을 Lottie(JSON) 형식으로 변환하는 간단한 스크립트입니다.

## 개발 환경 설정

### 1. 프로젝트 폴더 생성 및 가상 환경 설정

```bash
mkdir gif-to-lottie
cd gif-to-lottie
python3 -m venv venv
source venv/bin/activate
```

### 2. 필요 라이브러리 설치

GIF 변환 및 벡터 추적에 필요한 라이브러리를 설치합니다.

```bash
pip install "lottie[trace,gif]"
```

## 사용 방법

### 스크립트 실행

터미널에서 아래 명령어를 실행하여 GIF 파일을 변환합니다.

```bash
# 변환할 GIF 파일을 프로젝트 폴더에 준비하세요 (예: animation.gif)
python convert.py animation.gif -o result.json
```

- `animation.gif`: 변환할 원본 GIF 파일
- `-o result.json`: 출력될 Lottie 파일 이름 (선택 사항)

만약 `-o` 옵션을 생략하면, 출력 파일은 원본 파일 이름에 확장자만 `.json`으로 변경되어 저장됩니다 (예: `animation.json`).
