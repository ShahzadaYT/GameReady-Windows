# PyInstaller spec for the Windows build.
#
#   pip install pyinstaller
#   pyinstaller --noconfirm travelready.spec
#
# Produces dist/TravelReady/: TravelReady.exe plus an _internal folder, with no
# runtime dependencies beyond what Windows already provides. It is deliberately
# not a single self-extracting file, which antivirus tools flag more often.

import tomllib

from PyInstaller.utils.win32.versioninfo import (
    FixedFileInfo, StringFileInfo, StringStruct, StringTable, VarFileInfo, VarStruct,
    VSVersionInfo)

block_cipher = None

# Says what the program is, in Properties > Details and to antivirus tools.
with open("pyproject.toml", "rb") as f:
    version = tomllib.load(f)["project"]["version"]
numbers = tuple(int(n) for n in version.split(".")) + (0,)
version_info = VSVersionInfo(
    ffi=FixedFileInfo(filevers=numbers, prodvers=numbers),
    kids=[
        StringFileInfo([StringTable("040904B0", [
            StringStruct("CompanyName", "ShahzadaYT"),
            StringStruct("FileDescription", "TravelReady"),
            StringStruct("FileVersion", version),
            StringStruct("InternalName", "TravelReady"),
            StringStruct("LegalCopyright", "MIT licence"),
            StringStruct("OriginalFilename", "TravelReady.exe"),
            StringStruct("ProductName", "TravelReady"),
            StringStruct("ProductVersion", version),
        ])]),
        VarFileInfo([VarStruct("Translation", [0x0409, 1200])]),
    ],
)

a = Analysis(
    ["run.py"],
    pathex=["src"],
    binaries=[],
    datas=[
        ("src/travelready/data/anticheat", "travelready/data/anticheat"),
        ("src/travelready/optimiser/data/games", "travelready/optimiser/data/games"),
        ("src/travelready/optimiser/data/profiles", "travelready/optimiser/data/profiles"),
        ("src/travelready/optimiser/data/kb", "travelready/optimiser/data/kb"),
    ],
    hiddenimports=["tkinter", "tkinter.ttk", "tkinter.filedialog", "tkinter.messagebox"],
    hookspath=[],
    runtime_hooks=[],
    excludes=["numpy", "PIL", "matplotlib", "pandas", "pytest"],
    cipher=block_cipher,
    noarchive=False,
)
pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="TravelReady",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,          # windowed: the GUI is the default entry point
    disable_windowed_traceback=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    version=version_info,
)
coll = COLLECT(
    exe,
    a.binaries,
    a.zipfiles,
    a.datas,
    strip=False,
    upx=False,
    name="TravelReady",
)
