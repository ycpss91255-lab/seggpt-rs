"""Hash engine libraries that are actually mapped by a running process."""
import argparse
import hashlib
import json
from pathlib import Path
import re


ENGINE_LIBRARY = re.compile(
    r"(?:lib(?:onnxruntime|nvinfer|nvonnxparser|cuda|cublas|cudnn|cufft|curand|"
    r"nvrtc|nvJitLink|nvfatbin)[\w.-]*|onnxruntime_pybind11_state)\.so(?:\.[\w.-]+)?"
)


def inventory(maps, root):
    paths = set()
    for line in maps:
        fields = line.split(maxsplit=5)
        if len(fields) != 6 or not fields[5].startswith("/"):
            continue
        path, deleted, _ = fields[5].partition(" (deleted)")
        if not ENGINE_LIBRARY.fullmatch(Path(path).name):
            continue
        if deleted:
            raise ValueError(f"mapped engine library was deleted: {path}")
        paths.add(path)
    checksums = {}
    for path in sorted(paths):
        with (root / path.lstrip("/")).open("rb") as library:
            checksums[path] = hashlib.file_digest(library, "sha256").hexdigest()
    return checksums


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("pid", type=int)
    args = parser.parse_args()
    process = Path("/proc") / str(args.pid)
    paths = inventory((process / "maps").read_text().splitlines(), process / "root")
    if not paths:
        parser.error("no mapped engine libraries were found")
    print(json.dumps(paths, indent=2))


if __name__ == "__main__":
    main()
