"""Rebuild trimleaf/looker.dex from the Java files here. Only needed after changing it.

Needs a JDK (javac and java) and an Android SDK with build-tools and a platform.
"""
import os
import shutil
import subprocess
import tempfile
import zipfile
from pathlib import Path

here = Path(__file__).resolve().parent
sdk = Path(os.environ.get("ANDROID_HOME") or Path(os.environ["LOCALAPPDATA"]) / "Android/Sdk")


def newest(folder):
    return max(folder.iterdir(), key=lambda p: [int(x) for x in p.name.replace("android-", "").split(".") if x.isdigit()])


platform, tools = newest(sdk / "platforms") / "android.jar", newest(sdk / "build-tools")
with tempfile.TemporaryDirectory() as tmp:
    subprocess.run([shutil.which("javac"), "--release", "11", "-nowarn", "-cp", str(platform), "-d", tmp,
                    *map(str, here.glob("*.java"))], check=True)
    classes = [str(p) for p in Path(tmp).glob("*.class")]
    subprocess.run([shutil.which("java"), "-cp", str(tools / "lib/d8.jar"), "com.android.tools.r8.D8", "--release",
                    "--min-api", "27", "--lib", str(platform), "--output", tmp + "/out.zip", *classes], check=True)
    data = zipfile.ZipFile(tmp + "/out.zip").read("classes.dex")
(here.parent / "trimleaf/looker.dex").write_bytes(data)
print(len(data), "bytes")
