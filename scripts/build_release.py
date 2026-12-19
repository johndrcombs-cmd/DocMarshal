"""Create a per-user, offline Windows installer from a clean, pinned environment."""
from pathlib import Path
import hashlib
from importlib.metadata import distribution
import shutil
import os
import subprocess
import sys
import urllib.request
import zipfile

ROOT = Path(__file__).resolve().parents[1]
COMPILER_SHA = "F780898E402FF80612CC8D9FCB8C6E02932BD1CB4C900FFDAA31F9341CFB49F4"
COMPILER_URL = "https://api.nuget.org/v3-flatcontainer/tools.innosetup/6.7.3/tools.innosetup.6.7.3.nupkg"


def compiler():
    archive = Path(".build/tools.6.7.3.zip")
    if not archive.exists():
        urllib.request.urlretrieve(COMPILER_URL, archive)
    if hashlib.sha256(archive.read_bytes()).hexdigest().upper() != COMPILER_SHA:
        raise ValueError("Installer compiler package verification failed")
    with zipfile.ZipFile(archive) as package:
        package.extractall(".build/compiler")
    return Path(".build/compiler/tools/ISCC.exe").resolve()


def include_notices(folder):
    notices = folder / "Third-party notices"
    notices.mkdir(exist_ok=True)
    shutil.copyfile(ROOT / "docs/AGPL-3.0.txt", notices / "AGPL-3.0.txt")
    shutil.copyfile(Path(sys.base_prefix) / "LICENSE.txt", notices / "Python.txt")
    sources = []
    for name in ("PyMuPDF", "Pillow", "openpyxl", "et_xmlfile", "packaging", "tkinterdnd2", "PyInstaller", "setuptools"):
        package = distribution(name)
        for path in package.files or ():
            if path.name.upper().startswith(("LICENSE", "LICENCE", "COPYING", "NOTICE")) and ".dist-info" in str(path):
                shutil.copyfile(package.locate_file(path), notices / f"{name}-{path.name}.txt")
        sources.append(f"{name} {package.version}    https://pypi.org/project/{name}/{package.version}/#files")
    (notices / "Sources.txt").write_text(
        "DocMarshal source and build scripts    https://github.com/johndrcombs-cmd/DocMarshal\n"
        "Python    https://www.python.org/downloads/source/\n"
        "MuPDF    https://mupdf.com/releases/\n" + "\n".join(sources) + "\n", encoding="utf-8")


def build():
    os.chdir(ROOT)
    Path(".build").mkdir(exist_ok=True)
    version = Path("VERSION").read_text().strip()
    if "--installer-only" not in sys.argv:
        cmd = [sys.executable, "-m", "PyInstaller", "--noconfirm", "--windowed", "--onedir",
               "--name=DocMarshal", "--specpath=.build", "--workpath=.build/freeze",
               "--icon=" + str(ROOT / "assets/docmarshal.ico"), "--collect-data=tkinterdnd2",
               "--exclude-module=pytest", "--log-level=WARN"]
        for name in ("VERSION", "LICENSE", "assets/docmarshal.ico", "assets/docmarshal-icon.png",
                     "assets/docmarshal-wordmark.png"):
            cmd.extend(["--add-data", f"{ROOT / name};{Path(name).parent}"])
        subprocess.run(cmd + ["launch_gui.pyw"], check=True)
    folder = ROOT / "dist/DocMarshal"
    include_notices(folder)
    (folder.parent / "Try DocMarshal.bat").write_text(
        '@echo off\nstart "" "%~dp0DocMarshal\\DocMarshal.exe" --demo\n', encoding="ascii")
    for path in folder.rglob("*"):
        if path.name.lower() in {"config.json", "docmarshal.local.json", "docmarshal-review.html"} or path.suffix.lower() in (
            ".pdf", ".xlsx", ".jsonl", ".db", ".sqlite"):
            raise ValueError(f"Unexpected file {path}")
    subprocess.run([folder / "DocMarshal.exe", "--verify"], timeout=60, check=True)
    cmd = [str(compiler()), "/Qp", "/DVersion=" + version]
    if "--rehearsal" in sys.argv:
        cmd.append("/DRehearsal")
    subprocess.run(cmd + ["scripts/DocMarshal.iss"], check=True)
    if "--rehearsal" not in sys.argv:
        setup = Path("dist/DocMarshal-Setup.exe")
        sha = hashlib.sha256(setup.read_bytes()).hexdigest()
        setup.with_suffix(".sha256").write_text(f"{sha}  {setup.name}\n", encoding="ascii")
        print(version, sha)


if __name__ == "__main__":
    build()
