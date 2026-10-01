from setuptools import setup

APP = ['gui_converter.py']
DATA_FILES = []
OPTIONS = {
    'packages': ['lottie', 'PIL'],
    'includes': ['gif2lottie'],
    # 'iconfile': 'icon.icns',
    'plist': {
        'CFBundleName': 'GIF to Lottie',
        'CFBundleDisplayName': 'GIF to Lottie',
        'CFBundleGetInfoString': "GIF를 Lottie로 변환합니다.",
        'CFBundleIdentifier': "com.yourdomain.gif-to-lottie",
        'CFBundleVersion': "0.4.0",
        'CFBundleShortVersionString': "0.4.0",
        'NSHumanReadableCopyright': 'Copyright © 2024, Your Name. All rights reserved.'
    }
}

setup(
    app=APP,
    data_files=DATA_FILES,
    options={'py2app': OPTIONS},
    setup_requires=['py2app'],
) 