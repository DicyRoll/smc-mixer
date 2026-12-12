# -*- mode: python -*-
# SPDX-License-Identifier: GPL-3.0-or-later
# PyInstaller spec: one-folder, windowed build of SMC Mixer Control for Windows.
# Run through build.ps1 (it renders build/smc-mixer.ico first), or:
#   python make_icon.py build/smc-mixer.ico && python -m PyInstaller --noconfirm smc-mixer.spec
import re
from pathlib import Path

from PyInstaller.utils.hooks import collect_submodules
from PyInstaller.utils.win32.versioninfo import (
    FixedFileInfo, StringFileInfo, StringStruct, StringTable, VarFileInfo, VarStruct, VSVersionInfo,
)

HERE = Path(SPECPATH).resolve()  # noqa: F821 (set by PyInstaller)
ROOT = HERE.parents[1]
VERSION = re.search(r'__version__ = "([^"]+)"', (ROOT / "smcmixer" / "__init__.py").read_text()).group(1)
NUMS = tuple(int(x) for x in re.findall(r"\d+", VERSION)[:3])
NUMS = NUMS + (0,) * (4 - len(NUMS))
ICON = HERE / "build" / "smc-mixer.ico"

version_info = VSVersionInfo(
    ffi=FixedFileInfo(filevers=NUMS, prodvers=NUMS),
    kids=[
        StringFileInfo([StringTable("040904B0", [
            StringStruct("CompanyName", "SMC Mixer Control contributors"),
            StringStruct("FileDescription", "SMC Mixer Control"),
            StringStruct("FileVersion", VERSION),
            StringStruct("InternalName", "smc-mixer"),
            StringStruct("LegalCopyright", "GPL-3.0-or-later"),
            StringStruct("OriginalFilename", "smc-mixer.exe"),
            StringStruct("ProductName", "SMC Mixer Control"),
            StringStruct("ProductVersion", VERSION),
        ])]),
        VarFileInfo([VarStruct("Translation", [0x0409, 1200])]),
    ],
)

# Linux-only modules: never imported on Windows, and they pull in pulsectl / QtDBus.
LINUX_ONLY = ["smcmixer.audio_pulse", "smcmixer.meter_pulse", "smcmixer.meter_worker", "smcmixer.focus_kwin",
              "smcmixer.media_playerctl", "pulsectl", "PyQt6.QtDBus"]
WINDOWS_MODULES = ["app", "audio", "audio_win", "config", "engine", "focus", "focus_win", "gui", "media",
                   "media_win", "meter", "meter_win", "midi", "osplatform", "win32util", "win_policy"]
hiddenimports = [
    *[f"smcmixer.{m}" for m in WINDOWS_MODULES],  # most are imported by sys.platform branches
    *collect_submodules("winrt"),                # imported lazily on the media thread
    "pycaw.api.policyconfig",
    "rtmidi",                                    # mido loads its backend by name at run time
    "mido.backends.rtmidi",
    "PyQt6.QtSvg",                               # the SVG window/tray icon
]

a = Analysis(  # noqa: F821
    [str(HERE / "smc_mixer_main.py")],
    pathex=[str(ROOT)],
    datas=[(str(ROOT / "smcmixer" / "data" / "*.svg"), "smcmixer/data")],
    hiddenimports=hiddenimports,
    excludes=LINUX_ONLY + ["tkinter"],
    noarchive=False,
)
pyz = PYZ(a.pure)  # noqa: F821

exe = EXE(  # noqa: F821
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="smc-mixer",
    icon=str(ICON) if ICON.exists() else None,
    version=version_info,
    console=False,
    upx=False,
)
coll = COLLECT(  # noqa: F821
    exe,
    a.binaries,
    a.datas,
    name="smc-mixer",
    upx=False,
)
