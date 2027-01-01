"""將 DGX 原始量測整理成去識別的公開封存檔。"""

import argparse
import io
from pathlib import Path
import tarfile

from tools.attribution.jetson.public_data import sanitize


PUBLIC_FILES = {"result.json", "gpu.jsonl", "system.jsonl", "stderr.log", "machine.json",
                "http-rates.json", "summary.json", "audit.json"}


def archive(raw, output, private):
    with tarfile.open(fileobj=output, mode="w:gz") as target:
        for path in sorted(raw.rglob("*")):
            if path.is_symlink() or not path.is_file() or path.name not in PUBLIC_FILES:
                continue
            name = path.relative_to(raw).as_posix()
            if any(word.lower() in name.lower() for word in private if word):
                raise ValueError("資料檔名含私人識別字")
            data = sanitize(path.read_text(errors="replace"), private).replace("<jetson>", "<dgx>").encode()
            info = tarfile.TarInfo(f"raw/{name}")
            info.size = len(data)
            info.mode = 0o644
            target.addfile(info, io.BytesIO(data))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("raw", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--omit", action="append", default=[])
    args = parser.parse_args()
    with args.output.open("wb") as output:
        archive(args.raw, output, args.omit)


if __name__ == "__main__":
    main()
