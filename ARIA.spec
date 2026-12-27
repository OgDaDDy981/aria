# -*- mode: python ; coding: utf-8 -*-
from pathlib import Path
from PyInstaller.utils.hooks import collect_all, collect_submodules

ROOT = Path('.').resolve()

datas = [
    ('web', 'web'),
    ('config.py', '.'),
]
binaries = []
hiddenimports = [
    'httpx',
    'webview',
    'pythonnet',
    'clr_loader',
    'pystray',
    'PIL',
    'psutil',
    'pyautogui',
    'pygetwindow',
    'pyperclip',
    'pywinauto',
    'win32com',
    'win32com.client',
    'pythoncom',
    'docx',
    'openpyxl',
    'pptx',
    'pypdf',
    'ddgs',
    'bs4',
    'markdownify',
    'requests',
    'segno',
    'numpy',
    'tools.windows_system',
    'playwright',
    'flask',
    'flask_cors',
    'sounddevice',
]

for pkg in ('webview', 'clr_loader', 'pythonnet', 'docx', 'pptx', 'openpyxl', 'reportlab', 'trafilatura', 'playwright'):
    try:
        d, b, h = collect_all(pkg)
        datas += d
        binaries += b
        hiddenimports += h
    except Exception:
        pass

for opt_pkg in ('faster_whisper', 'ctranslate2', 'onnxruntime', 'piper', 'sounddevice'):
    try:
        d, b, h = collect_all(opt_pkg)
        datas += d
        binaries += b
        hiddenimports += h
    except Exception:
        try:
            hiddenimports += collect_submodules(opt_pkg)
        except Exception:
            pass

a = Analysis(
    ['main.py'],
    pathex=[str(ROOT)],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        'matplotlib',
        'customtkinter',
        'openai',
        'google.genai',
        'google.auth',
        'cryptography',
        'torch',
        'tensorflow',
        'scipy',
        'pandas',
        'pydantic',
        'pydantic_core',
        'annotated_types',
        'typing_inspection',
        'pytest',
        'IPython',
        'notebook',
    ],
    noarchive=False,
    optimize=1,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name='ARIA',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    icon=str(ROOT / 'web' / 'aria_icon.ico'),
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name='ARIA',
)
