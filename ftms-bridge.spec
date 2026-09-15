# PyInstaller spec for the portable, device-agnostic ftms-bridge (M0.10).
#
# Build locally with:   pyinstaller ftms-bridge.spec --clean --noconfirm
# CI (.github/workflows/release.yml) runs this SAME spec on Windows and Linux to
# produce the two portable executables published on the Releases page.
#
# Onefile, console app. There is NO bundled config to seed next to the binary:
# ftms-bridge is configured entirely by CLI flags (see `ftms-bridge serve --help`),
# so unlike the sister click-bridge project there are no `datas`.
#
# Linux caveat (documented in the README, not bundleable): the stale-BLE-link
# recovery path shells out to `bluetoothctl` (bluez-utils) -- an external system
# binary that must be present on the host; PyInstaller cannot freeze it in.

import sys

from PyInstaller.utils.hooks import collect_submodules

# bleak and bleak-retry-connector load their OS BLE backend (BlueZ / WinRT)
# dynamically, and pyftms is imported for capability discovery + control-point
# encoding -- their submodules are invisible to static analysis, so pull them in
# explicitly.
hiddenimports = (
    collect_submodules("bleak")
    + collect_submodules("bleak_retry_connector")
    + collect_submodules("pyftms")
)
if sys.platform == "linux":
    # Linux BLE goes through dbus-fast (transitive via bleak / bleak-retry-connector).
    hiddenimports += collect_submodules("dbus_fast")

# Trim modules PyInstaller pulls in transitively but the bridge never uses, to
# keep the portable binary lightweight.
excludes = [
    "tkinter", "unittest", "pydoc", "pydoc_data", "test", "lib2to3",
    "xml.dom", "xml.sax", "pdb", "doctest",
]

a = Analysis(
    ["pyinstaller_entry.py"],
    pathex=["."],                       # so `import ftmsbridge` resolves
    binaries=[],
    datas=[],
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=excludes,
    noarchive=False,
)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name="ftms-bridge",
    debug=False,
    bootloader_ignore_signals=False,
    strip=True,                         # drop symbols (no-op on Windows)
    # UPX left OFF on purpose: it shrinks the binary but is a common trigger for
    # antivirus false positives, which we specifically want to avoid.
    upx=False,
    runtime_tmpdir=None,
    console=True,
)
