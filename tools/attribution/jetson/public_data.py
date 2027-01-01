"""將原始 Jetson 測量檔整理為可公開的資料。"""

import argparse
import io
import ipaddress
from pathlib import Path
import re
import tarfile


ACCOUNT = re.compile(r"\b[\w.-]+@[\w.-]+")
ADDRESS = re.compile(r"(?<![\w.:])(?:\d{1,3}(?:\.\d{1,3}){3}|[0-9a-fA-F:]*:[0-9a-fA-F:]+)(?![\w.:])")
PATH = re.compile(r"(?<![\w/])/(?:[^\s/'\"<>:]+/)*[^\s/'\"<>:]+")
ANSI = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")
PUBLIC_FILES = {
    "result.json", "signals.jsonl", "stderr.log", "host-tegrastats.tsv", "tegrastats.err",
    "ack-on.txt", "ack-off.txt", "nvpmodel.txt", "summary.json", "manifest.json",
}


def sanitize(text, identifiers):
    def address(match):
        value = match[0]
        try:
            ipaddress.ip_address(value)
        except ValueError:
            return value
        return "<address>"

    text = ANSI.sub("", text)
    def account(match):
        name, _, host = match[0].partition("@")
        if name.lower() in {"cpu", "gpu", "tj", "thermal", "ao", "pll"} or re.fullmatch(r"(?:soc|cv)\d+", name):
            if re.fullmatch(r"-?\d+(?:\.\d+)?C", host):
                return match[0]
        return "<account>"

    text = ACCOUNT.sub(account, text)
    text = ADDRESS.sub(address, text)
    text = PATH.sub("<path>", text)
    for private in sorted(filter(None, identifiers), key=len, reverse=True):
        text = re.sub(re.escape(private), "<jetson>", text, flags=re.IGNORECASE)
    return text


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("raw", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--omit", action="append", default=[])
    args = parser.parse_args()
    with tarfile.open(args.output, "w:gz") as archive:
        for path in sorted(args.raw.rglob("*")):
            if path.is_symlink() or not path.is_file() or path.name not in PUBLIC_FILES:
                continue
            name = path.relative_to(args.raw).as_posix()
            if any(private.lower() in name.lower() for private in args.omit if private):
                raise ValueError("資料檔名含私人識別字")
            data = sanitize(path.read_text(errors="replace"), args.omit).encode()
            info = tarfile.TarInfo(f"raw/{name}")
            info.size = len(data)
            info.mode = 0o644
            archive.addfile(info, io.BytesIO(data))


if __name__ == "__main__":
    main()
