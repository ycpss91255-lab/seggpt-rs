"""將 DGX 原始量測整理成去識別的公開封存檔。"""

import argparse
import io
from pathlib import Path
from shutil import copyfileobj
import tarfile
from tempfile import TemporaryFile

from tools.attribution.jetson.public_data import sanitize


PUBLIC_FILES = {"result.json", "gpu.jsonl", "system.jsonl", "stderr.log", "machine.json",
                "http-rates.json", "http-verify.json", "summary.json", "audit.json", "startup.json",
                "png.json", "memory.json", "importtime.log"}


def archive(raw, output, private, prefix="raw"):
    if not prefix or prefix in (".", "..") or "/" in prefix or "\\" in prefix or "\0" in prefix:
        raise ValueError("封存根目錄必須是單一目錄名")
    words = [word.lower() for word in private if word]
    with tarfile.open(fileobj=output, mode="w:gz") as target:
        for path in sorted(raw.rglob("*")):
            if path.is_symlink() or not path.is_file() or path.name not in PUBLIC_FILES:
                continue
            name = f"{prefix}/{path.relative_to(raw).as_posix()}"
            if any(word in name.lower() for word in words):
                raise ValueError("資料檔名含私人識別字")
            content = sanitize(path.read_text(errors="replace"), private).replace("<jetson>", "<dgx>")
            lowered = content.lower()
            if any(word in lowered for word in words):
                raise ValueError("公開檔內容仍含私人識別字")
            data = content.encode()
            info = tarfile.TarInfo(name)
            info.size = len(data)
            info.mode = 0o644
            target.addfile(info, io.BytesIO(data))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("raw", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--omit", action="append", default=[])
    parser.add_argument("--prefix", default="raw", help="封存內的最上層目錄名")
    args = parser.parse_args()
    with TemporaryFile() as staged:
        archive(args.raw, staged, args.omit, args.prefix)
        staged.seek(0)
        with args.output.open("wb") as output:
            copyfileobj(staged, output)


if __name__ == "__main__":
    main()
