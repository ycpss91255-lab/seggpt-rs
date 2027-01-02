"""建立釋出副本。先收集登入名，再逐檔清理並檢查，全部通過才發布。"""

import argparse
import json
from pathlib import Path
import re
from tempfile import TemporaryDirectory


WHO = re.compile(r"^(\S+)\s+(?:pts/\S+|tty\S*|:\d+|console|seat\d+|[^ ]+\s+\d{4}-\d\d-\d\d)\s+")
HOME = re.compile(r"/(?:home|Users)/([\w.-]+)(?:/[^/\s\"'<>:,]+)?")
LOCAL = re.compile(r"(?<![\w./-])/(?:ws|workspace|repo|tmp|root|mnt|media|scratch|opt)(?![\w.-])")
USERS = re.compile(r'"(?:other_users|users)"\s*:\s*(\[[^\]]*\])')
GATE = re.compile(r"\busers=([^\r\n]*)")
ADDRESS = re.compile(r"(?<![\d.])(?:\d{1,3}\.){3}\d{1,3}(?![\d.])")
ACCOUNT = re.compile(r"(?:<user>|[\w.-]+)@([\w.-]+)")
HOST = re.compile(
    r'\b(?:host(?:name)?|nodename|machine_name)["\x27]?\s*[:=]\s*["\x27]?[\w-]+'
    r'|\b[\w-]+(?:\.[\w-]+)*\.(?:local|lan|internal|localdomain|home|corp|com|net|org)\b'
    r'|\b(?:jetson|tegra|desktop|workstation|ubuntu|orin|agx|node)[-_][\w-]+\b', re.I)
SENSOR = re.compile(r"-?\d+(?:\.\d+)?C")


def who(line, name):
    return WHO.match(line) if name == "host-state.txt" else None


def collect(text, name, users):
    users.update(HOME.findall(text))
    for match in USERS.finditer(text):
        users.update(json.loads(match[1]))
    for line in text.splitlines():
        if login := who(line, name):
            users.add(login[1])
        if gate := GATE.search(line):
            users.update(user for user in gate[1].split() if not user.isdigit())


def issues(line, hosts):
    if ADDRESS.search(line):
        yield "IPv4"
    if any(not SENSOR.fullmatch(m[1]) for m in ACCOUNT.finditer(line)):
        yield "user@host"
    if HOST.search(line) or any(name.casefold() in line.casefold() for name in hosts):
        yield "hostname"


def scrub(source, output, users, hosts, workspaces):
    source = source.resolve(strict=True)
    output = output.absolute()
    if (not source.is_dir() or output.exists() or output.is_symlink()
            or output.resolve().is_relative_to(source)):
        raise ValueError("輸出須為原始目錄外尚不存在的新目錄")
    paths = sorted(source.rglob("*"))
    for path in paths:
        if path.is_symlink() or not (path.is_file() or path.is_dir()):
            raise ValueError("拒絕連結或特殊檔案")
        if path.is_file() and path.name != "mask.u8":
            collect(path.read_text(), path.name, users)
    names = sorted((u for u in users if u and u != "<user>"), key=len, reverse=True)
    login = re.compile(r"(?<![\w.-])(?:" + "|".join(map(re.escape, names)) + r")(?![\w.-])") if names else None

    def clean(text):
        for root in workspaces:
            text = text.replace(root, "<workspace>")
        text = LOCAL.sub("<workspace>", HOME.sub("<workspace>", text))
        return login.sub("<user>", text) if login else text

    errors = []
    output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=output.parent) as tmp:
        dest = Path(tmp) / "release"
        dest.mkdir()
        for path in paths:
            relative = clean(path.relative_to(source).as_posix())
            target = dest / relative
            if target.exists():
                raise ValueError("去識別後檔名衝突")
            errors.extend(f"{relative}:0 {kind}" for kind in issues(relative, hosts))
            if path.is_dir():
                target.mkdir()
                continue
            if path.name == "mask.u8":
                mask = path.read_bytes()
                if not set(mask) <= {0, 255}:
                    raise ValueError(f"{relative} 遮罩內容異常")
                target.write_bytes(mask)
                continue
            with path.open() as src, target.open("x") as dst:
                for number, line in enumerate(src, 1):
                    if who(line, path.name):
                        continue
                    text = clean(line)
                    errors.extend(f"{relative}:{number} {kind}" for kind in issues(text, hosts))
                    dst.write(text)
        if errors:
            raise ValueError("\n".join(errors))
        dest.rename(output)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--user", action="append", default=[])
    parser.add_argument("--hostname", action="append", default=[])
    parser.add_argument("--workspace", action="append", default=[])
    args = parser.parse_args(argv)
    scrub(args.source, args.output, set(args.user), args.hostname, sorted(args.workspace, key=len, reverse=True))


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError) as error:
        raise SystemExit(str(error)) from None
