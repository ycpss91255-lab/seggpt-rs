"""建置只差 TensorRT 的兩個映像，並逐檔比對，證明其他內容相同。"""

import argparse
import json
from os.path import dirname, join, normpath
from pathlib import Path
import re
import subprocess

from tools.trt_compare.protocol import IMAGES


DIRECTORY = Path(__file__).parent / "image"
TENSORRT = re.compile(r"libnv(infer|onnxparsers)")
# 安裝任何套件都會改寫的套件資料庫與連結快取。
BOOKKEEPING = re.compile(r"/var/lib/dpkg/(status|status-old|info/libnv(infer|onnxparsers)[^/]*)"
                         r"|/etc/ld\.so\.cache|/var/cache/ldconfig/aux-cache")
# Docker 在容器啟動時掛入的檔案，不屬於映像。
INVENTORY = r"""
set -euo pipefail
dpkg-query -W -f 'package\t${Package}\t${Version}\n'
dpkg-query -W -f '${Package}\n' | { grep -E '^libnv(infer|onnxparsers)' || true; } |
    xargs -r dpkg-query -L | sed 's/^/owned\t/'
find / -xdev -type l -printf 'file\t%p\t-> %l\n'
find / -xdev -type f ! -path /etc/hosts ! -path /etc/hostname ! -path /etc/resolv.conf \
    ! -path /.dockerenv -print0 | xargs -0 -P 4 -n 64 sha256sum |
    sed -E 's/^([0-9a-f]{64})  (.*)$/file\t\2\t\1/'
"""


def inventory(image):
    def docker(*arguments):
        return subprocess.run(["docker", *arguments], check=True, capture_output=True,
                              text=True).stdout

    result = {"packages": {}, "files": {}, "owned": [], "environment": json.loads(
        docker("image", "inspect", "--format", "{{json .Config.Env}}", image))}
    for line in docker("run", "--rm", "--network", "none", "--entrypoint", "bash", image,
                       "-c", INVENTORY).splitlines():
        kind, *values = line.split("\t")
        if kind == "owned":
            result["owned"].append(values[0])
        else:
            result[f"{kind}s"][values[0]] = values[1]
    return result


def compare(inventories):
    (left_name, left), (right_name, right) = inventories.items()

    def changed(field):
        return {key: {left_name: left[field].get(key), right_name: right[field].get(key)}
                for key in sorted(left[field].keys() | right[field].keys())
                if left[field].get(key) != right[field].get(key)}

    packages, files = changed("packages"), changed("files")
    owned = {*left["owned"], *right["owned"]}

    def from_tensorrt(path, value):
        """ldconfig 依 SONAME 建立的連結不屬於任何套件，改看連結目標。"""
        target = value.removeprefix("-> ") if value and value.startswith("-> ") else None
        return path in owned or value is None or bool(
            target and normpath(join(dirname(path), target)) in owned)

    tensorrt = [path for path, values in files.items()
                if all(from_tensorrt(path, value) for value in values.values())]
    bookkeeping = [path for path in files if path not in tensorrt and BOOKKEEPING.fullmatch(path)]
    environment = sorted({*left["environment"]} ^ {*right["environment"]})
    return {
        "packages": packages,
        "files": {"identical": len(left["files"].keys() | right["files"].keys()) - len(files),
                  "tensorrt": tensorrt, "bookkeeping": bookkeeping},
        "unexpected": [
            *(f"environment {value}" for value in environment),
            *(f"file {path}" for path in files if path not in {*tensorrt, *bookkeeping}),
            *(f"package {name}" for name in packages if not TENSORRT.match(name))],
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path, help="放兩份套件清單與 images.json 的目錄")
    output = parser.parse_args().output
    output.mkdir(parents=True, exist_ok=True)
    inventories = {}
    for version, image in IMAGES.items():
        subprocess.run(["docker", "build", "--build-arg", f"TENSORRT={version}",
                        "--tag", image, str(DIRECTORY)], check=True)
        inventories[version] = inventory(image)
        (output / f"packages-{version}.txt").write_text("".join(
            f"{name} {value}\n" for name, value in sorted(inventories[version]["packages"].items())))
    report = compare(inventories)
    (output / "images.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    print(json.dumps({"identical_files": report["files"]["identical"],
                      "unexpected": report["unexpected"]}, ensure_ascii=False))
    raise SystemExit(bool(report["unexpected"]))


if __name__ == "__main__":
    main()
