"""逐格比對兩版 trtexec 印出的選項。"""

import argparse
import json
from pathlib import Path
import re

from tools.trt_compare.protocol import VERSIONS


def parse(path):
    options = {}
    section = None
    with path.open(errors="replace") as log:
        for line in log:
            match = re.match(r"^[\d.]+\t\[[^]]+\] \[I\]\s*(.*)", line)
            if not match:
                continue
            text = match[1].strip()
            header = re.fullmatch(r"=== (.+) ===", text)
            if header:
                if not header[1].endswith(("Options", "Configuration")):
                    break
                section = header[1]
            elif section and ":" in text:
                key, value = text.split(":", 1)
                options[f"{section} / {key.strip()}"] = value.strip()
    if not options:
        raise ValueError(f"{path} 找不到選項區塊")
    return options


def compare(raw):
    report = {}
    for left in sorted(raw.glob("*-trt10")):
        match = re.fullmatch(r"([a-z0-9]+)-(n\d+-r\d+)-trt10", left.name)
        if not match or not left.is_dir():
            continue
        kind, cell = match.groups()
        right = raw / f"{kind}-{cell}-trt11"
        if not right.is_dir():
            continue
        old, new = (parse(path / "trtexec.log") for path in (left, right))
        build = kind.removeprefix("tf32") in ("build", "limited", "diagnose")
        group = report.setdefault(kind, {
            "inactive_sections": ["Inference Options"] if build else [],
            "same": {}, "different": {}, "only": {}})
        for key in sorted(old.keys() | new.keys()):
            values = {v: opts[key] for v, opts in zip(VERSIONS, (old, new)) if key in opts}
            if len(values) == 1:
                category = "only"
            elif old[key] == new[key]:
                category, values = "same", {"value": old[key]}
            else:
                category = "different"
            rows = group[category].setdefault(key, [])
            for row in rows:
                if all(row.get(k) == v for k, v in values.items()):
                    row["cells"].append(cell)
                    break
            else:
                rows.append({"cells": [cell], **values})
    if not report:
        raise ValueError(f"{raw} 找不到成對的格子")
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("raw", type=Path)
    args = parser.parse_args()
    try:
        print(json.dumps(compare(args.raw), ensure_ascii=False, indent=2))
    except (OSError, ValueError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
