# -*- mode: python ; coding: utf-8 -*-
import sys

from PyInstaller.building.datastruct import Tree
from PyInstaller.utils.hooks import collect_data_files, collect_submodules
from PyInstaller.utils.win32.versioninfo import (
    FixedFileInfo,
    StringFileInfo,
    StringStruct,
    StringTable,
    VarFileInfo,
    VarStruct,
    VSVersionInfo,
)

sys.path.insert(0, SPECPATH)

from infra.version import (
    APP_BUILD_DATE,
    APP_NAME,
    APP_VERSION,
    version_parts,
)

_version = version_parts(APP_VERSION)
_version_text = ".".join(str(part) for part in _version)
_version_info = VSVersionInfo(
    ffi=FixedFileInfo(
        filevers=_version,
        prodvers=_version,
        mask=0x3F,
        flags=0x0,
        OS=0x40004,
        fileType=0x1,
        subtype=0x0,
        date=(0, 0),
    ),
    kids=[
        StringFileInfo(
            [
                StringTable(
                    "040904B0",
                    [
                        StringStruct("CompanyName", APP_NAME),
                        StringStruct(
                            "FileDescription",
                            f"{APP_NAME} - local media downloader",
                        ),
                        StringStruct("FileVersion", _version_text),
                        StringStruct("InternalName", APP_NAME),
                        StringStruct(
                            "LegalCopyright",
                            f"Copyright (c) {APP_BUILD_DATE[:4]}",
                        ),
                        StringStruct(
                            "OriginalFilename", f"{APP_NAME}.exe"
                        ),
                        StringStruct("ProductName", APP_NAME),
                        StringStruct("ProductVersion", _version_text),
                    ],
                )
            ]
        ),
        VarFileInfo([VarStruct("Translation", [1033, 1200])]),
    ],
)

# Extension tree with .gitkeep / .pyc / __pycache__ excluded
extension_tree = Tree(
    'extension',
    prefix='extensions',
    excludes=['.gitkeep', '*.pyc', '__pycache__', '*.pyo'],
)

a = Analysis(
    ['main.py'],
    pathex=[],
    binaries=[],
    datas=collect_data_files('ytmusicapi') + [
        ('README.md', '.'),
    ],
    hiddenimports=collect_submodules('ytmusicapi'),
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        'tkinter', 'unittest', 'pydoc', 'doctest', 'test',
        'distutils', 'setuptools', 'pip', 'wheel',
        # --- Drop heavy unused deps (safe) ---
        'pygments', 'pygments.lexers', 'pygments.styles', 'pygments.formatters',
        'PIL.AvifImagePlugin', 'PIL.ImageDraw', 'PIL.ImageFont',
        'PIL.ImageTk', 'PIL.ImageQt',
        'cryptography', 'cryptography.hazmat', 'OpenSSL',
        'numpy', 'pandas', 'matplotlib', 'scipy', 'IPython', 'jupyter',
        'mypy', 'pytest',
    ],
    noarchive=False,
)
a.datas += extension_tree
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name='Riptheca',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    upx_exclude=[],
    console=True,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon='icon.ico',
    version=_version_info,
)
