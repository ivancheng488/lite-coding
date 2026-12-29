"""Install the pinned, optional CPython/WASI guest outside tracked source files."""

import hashlib
import shutil
import tempfile
import urllib.request
import zipfile
from pathlib import Path

URL = "https://github.com/brettcannon/cpython-wasi-build/releases/download/v3.15.3/python-3.15.3-wasi_sdk-33.zip"
DIGEST = "5c16423350e8ea3fc91d197ba17a3bff79e3ff17e4378c8e47f8f69be277ae09"


def install():
    home = Path(__file__).resolve().parents[1] / ".lite" / "wasi"
    home.mkdir(parents=True, exist_ok=True)
    dest = home / DIGEST
    if (dest / "python.wasm").is_file():
        return
    with tempfile.TemporaryDirectory(dir=home) as temp:
        archive = home / "runtime.zip"
        if not archive.exists() or hashlib.sha256(archive.read_bytes()).hexdigest() != DIGEST:
            archive = Path(temp) / "download.zip"
            with urllib.request.urlopen(URL, timeout=90) as src, archive.open("wb") as target:
                shutil.copyfileobj(src, target)
        if hashlib.sha256(archive.read_bytes()).hexdigest() != DIGEST:
            raise ValueError("CPython WASI 包校验失败")
        unpacked = Path(temp) / "guest"
        with zipfile.ZipFile(archive) as package:
            package.extractall(unpacked)
        assert (unpacked / "python.wasm").is_file()
        unpacked.rename(dest)


if __name__ == "__main__":
    install()
