# pyinstaller packaging/trimleaf.spec
import re
from pathlib import Path

from PyInstaller.utils.win32.versioninfo import (FixedFileInfo, StringFileInfo, StringStruct, StringTable, VarFileInfo,
                                                 VarStruct, VSVersionInfo)

root = Path(SPECPATH).parent
version = re.search(r'VERSION = "([^"]+)"', (root / "trimleaf/about.py").read_text(encoding="utf-8"))[1]
numbers = tuple(int(x) for x in version.split(".")) + (0,)
info = VSVersionInfo(
    ffi=FixedFileInfo(filevers=numbers, prodvers=numbers),
    kids=[StringFileInfo([StringTable("040904B0", [
        StringStruct("FileDescription", "Trimleaf"), StringStruct("ProductName", "Trimleaf"),
        StringStruct("FileVersion", version), StringStruct("ProductVersion", version),
        StringStruct("LegalCopyright", "GPL-3.0-or-later"), StringStruct("OriginalFilename", "Trimleaf.exe")])]),
        VarFileInfo([VarStruct("Translation", [1033, 1200])])])

a = Analysis([str(root / "packaging/launch.py")], pathex=[str(root)],
             datas=[(str(root / "trimleaf/assets"), "trimleaf/assets"), (str(root / "trimleaf/looker.dex"), "trimleaf"),
                    (str(root / "LICENSE"), "."), (str(root / "THIRD_PARTY.md"), ".")],
             hiddenimports=["PyQt6.QtMultimedia", "PyQt6.QtMultimediaWidgets", "PyQt6.QtPdf", "PyQt6.QtPdfWidgets"],
             excludes=["tkinter", "PIL", "matplotlib", "scipy", "pandas", "pytest", "IPython", "PyQt5", "PySide6",
                       "cv2", "onnxruntime.transformers", "onnxruntime.quantization", "onnxruntime.tools", "sympy", "google.protobuf"])
# A stand-in for missing graphics drivers (20 MB). Trimleaf does not use OpenGL.
a.binaries = [b for b in a.binaries if "opengl32sw" not in b[0].lower()]
exe = EXE(PYZ(a.pure), a.scripts, a.binaries, a.datas, name="Trimleaf", console=False, upx=False,
          icon=str(root / "trimleaf/assets/trimleaf.ico"), version=info)
