"""將各格原始檔去識別後打包，供 data release 發布。"""

import argparse
import io
from pathlib import Path
import re
import tarfile


PUBLIC_FILES = {"result.json", "signals.jsonl", "trtexec.log", "times.json",
                "onnx.sha256", "summary.json", "outputs.json", "options.json"}
# 內容只來自公開映像；四段式套件版本不可當成位址遮蔽。
IMAGE_FILES = {"images.json", "packages-trt10.txt", "packages-trt11.txt",
               "dpkg-l-trt10.txt", "dpkg-l-trt11.txt"}
PATTERNS = (
    (re.compile(r"GPU-[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}"), "<gpu>"),
    (re.compile(r"(?<![\w.])\d{1,3}(?:\.\d{1,3}){3}(?![\w.])"), "<address>"),
    (re.compile(r"/home/[^\s\"'<>,]*"), "<path>"),
    # 溫度讀值與映像 digest 也含 @，不是帳號。
    (re.compile(r"\b[\w.-]+@(?!sha256:|-?\d+(?:\.\d+)?C\b)[\w.-]+"), "<account>"),
)


def sanitize(text, identifiers, patterns=PATTERNS):
    for pattern, replacement in patterns:
        text = pattern.sub(replacement, text)
    for private in filter(None, identifiers):
        text = re.sub(re.escape(private), "<jetson>", text, flags=re.IGNORECASE)
    return text


def pack(raw, output, identifiers):
    with tarfile.open(output, "w:gz") as archive:
        for path in sorted(raw.rglob("*")):
            if path.is_symlink() or not path.is_file() or path.name not in PUBLIC_FILES | IMAGE_FILES:
                continue
            patterns = () if path.name in IMAGE_FILES else PATTERNS
            data = sanitize(path.read_text(errors="replace"), identifiers, patterns).encode()
            info = tarfile.TarInfo(f"raw/{path.relative_to(raw).as_posix()}")
            info.size, info.mode = len(data), 0o644
            archive.addfile(info, io.BytesIO(data))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("raw", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--omit", action="append", default=[], help="要遮蔽的主機識別字，可重複")
    args = parser.parse_args()
    pack(args.raw, args.output, args.omit)


if __name__ == "__main__":
    main()
