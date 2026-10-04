"""macOS 앱 빌드: python setup.py py2app  →  dist/GIF to Lottie.app

py2app은 PySide6 패키지를 통째로 복사하므로(Qt Quick/QML, Designer 등 포함 ~390MB),
빌드 직후 이 앱이 쓰는 Qt 모듈(QtCore/QtGui/QtWidgets)과 그 의존 라이브러리만 남긴다.
남길 라이브러리는 otool로 의존성을 따라가 자동 계산한다.
"""

import os
import re
import shutil
import subprocess

from setuptools import setup

try:
    from py2app.build_app import py2app as _py2app
except ImportError:  # py2app 없이 setup.py를 읽는 경우(예: 테스트 도구)
    _py2app = None

APP = ['gui_converter.py']
DATA_FILES = [('assets', ['assets/icon.png'])]  # 실행 중 창/Dock 아이콘용
QT_MODULES = {"QtCore", "QtGui", "QtWidgets"}  # 앱이 import하는 PySide6 모듈
QT_PLUGINS = {  # 플러그인 폴더 → 남길 파일 (None이면 전부)
    "platforms": {"libqcocoa.dylib"},
    "styles": None,
    "imageformats": {"libqgif.dylib", "libqicns.dylib", "libqpng.dylib"},  # 미리보기(QMovie)용
    "iconengines": None,
}
OPTIONS = {
    'packages': ['lottie', 'PIL', 'PySide6', 'shiboken6'],
    'includes': ['gif2lottie'],
    'excludes': ['tkinter'],
    'iconfile': 'assets/icon.icns',
    'plist': {
        'CFBundleName': 'GIF to Lottie',
        'CFBundleDisplayName': 'GIF to Lottie',
        'CFBundleGetInfoString': "GIF를 Lottie로 변환합니다.",
        'CFBundleIdentifier': "com.yourdomain.gif-to-lottie",
        'CFBundleVersion': "0.5.0",
        'CFBundleShortVersionString': "0.5.0",
        'NSHighResolutionCapable': True,
        'NSHumanReadableCopyright': 'Copyright © 2024, Your Name. All rights reserved.'
    }
}


def _rpath_deps(binary):
    """binary가 링크하는 @rpath 라이브러리 이름(QtGui, libpyside6... 등)"""
    out = subprocess.run(["otool", "-L", binary], capture_output=True, text=True).stdout
    deps = set()
    for line in out.splitlines()[1:]:
        m = re.match(r"\s*@rpath/([^/\s]+?)(?:\.framework/\S+)?\s", line)
        if m:
            deps.add(m.group(1))
    return deps


def _remove(path):
    if os.path.isdir(path) and not os.path.islink(path):
        shutil.rmtree(path)
    elif os.path.lexists(path):
        os.remove(path)


def prune_pyside6(app_path):
    """번들 안의 PySide6에서 앱이 쓰지 않는 모듈/도구/리소스를 지운다."""
    found = [os.path.join(r, d) for r, ds, _ in os.walk(app_path) for d in ds if d == "PySide6"]
    if not found:
        return
    pyside = found[0]
    qt = os.path.join(pyside, "Qt")

    # 1) 쓰지 않는 파이썬 확장 모듈, 도구 실행 파일/앱
    for name in os.listdir(pyside):
        path = os.path.join(pyside, name)
        module = name.split(".")[0]
        if name.endswith((".so", ".pyi")) and module.startswith("Qt") and module not in QT_MODULES:
            _remove(path)
        elif name.endswith(".app") or (os.path.isfile(path) and os.access(path, os.X_OK)
                                       and "." not in name):
            _remove(path)  # Designer.app, qmlls, lupdate 등
    for sub in ("qml", "translations", "metatypes", "libexec", "typesystems", "include", "glue",
                "scripts", "examples"):
        _remove(os.path.join(qt, sub))
        _remove(os.path.join(pyside, sub))

    # 2) 플러그인
    plugins = os.path.join(qt, "plugins")
    for folder in os.listdir(plugins) if os.path.isdir(plugins) else []:
        keep = QT_PLUGINS.get(folder, set())
        path = os.path.join(plugins, folder)
        if keep is None:
            continue
        for f in os.listdir(path):
            if f not in keep:
                _remove(os.path.join(path, f))
        if not os.listdir(path):
            _remove(path)

    # 3) Qt 프레임워크: 남은 바이너리에서 의존성을 따라가 필요한 것만 남긴다
    lib = os.path.join(qt, "lib")
    roots = [os.path.join(pyside, f) for f in os.listdir(pyside) if f.endswith(".so")]
    roots += [os.path.join(r, f) for r, _, fs in os.walk(plugins) for f in fs if f.endswith(".dylib")]
    needed, queue = set(), list(roots)
    while queue:
        for dep in _rpath_deps(queue.pop()) - needed:
            needed.add(dep)
            fw = os.path.join(lib, dep + ".framework", "Versions", "A", dep)
            if os.path.exists(fw):
                queue.append(fw)
    for name in os.listdir(lib):
        if name.endswith(".framework") and name[:-len(".framework")] not in needed:
            _remove(os.path.join(lib, name))


cmdclass = {}
if _py2app is not None:
    class py2app(_py2app):
        def run(self):
            super().run()
            app = os.path.join(self.dist_dir, "GIF to Lottie.app")
            before = _du(app)
            prune_pyside6(app)
            print(f"PySide6 정리: {before / 1e6:.0f}MB → {_du(app) / 1e6:.0f}MB")

    cmdclass["py2app"] = py2app


def _du(path):
    return sum(os.path.getsize(os.path.join(r, f)) for r, _, fs in os.walk(path) for f in fs
               if not os.path.islink(os.path.join(r, f)))


setup(
    app=APP,
    data_files=DATA_FILES,
    options={'py2app': OPTIONS},
    setup_requires=['py2app'],
    cmdclass=cmdclass,
)
