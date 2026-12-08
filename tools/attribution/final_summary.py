"""Render reviewed release rows from a JSON array as matching CSV and Markdown tables."""
import argparse
import csv
import io
import json
import math
from pathlib import Path
import re


CATEGORIES = {
    "rust": "Rust 本身",
    "engine": "非 Rust 但有明確提升（引擎與載入策略）",
    "no_clear_difference": "無明顯差異",
}
TEXT_FIELDS = ("platform", "metric", "conditions", "unit", "effect_unit")
NUMBER_FIELDS = ("baseline", "candidate", "effect")
FIELDS = ("category", "platform", "metric", "conditions", "baseline", "candidate",
          "unit", "effect", "effect_unit", "ci_level", "ci_low", "ci_high",
          "ci_method", "ci_note", "release_urls")
RELEASE = re.compile(r"https://github\.com/[\w.-]+/[\w.-]+/releases/tag/[\w./%-]+")


def finite(value):
    return type(value) is int or (type(value) is float and math.isfinite(value))


def normalize(rows):
    if not isinstance(rows, list) or not rows:
        raise ValueError("expected a non-empty JSON array of summary rows")
    normalized = []
    for index, row in enumerate(rows, 1):
        def invalid(detail):
            return ValueError(f"row {index}: {detail}")

        category = row.get("category") if isinstance(row, dict) else None
        if not isinstance(category, str) or category not in CATEGORIES:
            raise invalid("unknown classification")
        if set(row) - set(FIELDS):
            raise invalid("unknown fields")
        for key in TEXT_FIELDS:
            if not isinstance(row.get(key), str) or not row[key].strip():
                raise invalid(f"{key} must be non-empty text")
        for key in NUMBER_FIELDS:
            if not finite(row.get(key)):
                raise invalid(f"{key} must be a finite number")
        low, high = row.get("ci_low"), row.get("ci_high")
        method, note = row.get("ci_method"), row.get("ci_note")
        level = row.get("ci_level")
        if note is not None and (not isinstance(note, str) or not note.strip()):
            raise invalid("CI note must be non-empty text")
        if low is None and high is None:
            if not note or method is not None or level is not None:
                raise invalid("CI is missing and requires a reason instead of interval metadata")
        else:
            if level is None:
                level = 95
            if (not finite(low) or not finite(high) or low > high or not finite(level)
                    or not 0 < level < 100 or not isinstance(method, str) or not method.strip()):
                raise invalid("CI requires ordered finite bounds, a level and a method")
        urls = row.get("release_urls")
        if not isinstance(urls, list) or not urls or not all(
            isinstance(url, str) and RELEASE.fullmatch(url) for url in urls
        ):
            raise invalid("at least one GitHub release tag URL is required")
        normalized.append({**row, "ci_level": level})
    return [row for category in CATEGORIES for row in normalized if row["category"] == category]


def render_csv(rows):
    output = io.StringIO(newline="")
    writer = csv.DictWriter(output, fieldnames=FIELDS, lineterminator="\n")
    writer.writeheader()
    for row in normalize(rows):
        writer.writerow({**row, "release_urls": " ".join(row["release_urls"])})
    return output.getvalue()


def markdown_cell(value):
    return " ".join(str(value).splitlines()).replace("\\", "\\\\").replace("|", r"\|")


def render_markdown(rows):
    rows = normalize(rows)
    lines = ["# SegGPT 效益量測總表", ""]
    for category, title in CATEGORIES.items():
        lines.extend([f"## {title}", "",
                      "| 平台 | 指標 | 條件 | 基線 | 對照 | 差值 | 信賴區間與方法 | 原始批次 |",
                      "| --- | --- | --- | --- | --- | --- | --- | --- |"])
        for row in rows:
            if row["category"] != category:
                continue
            if row.get("ci_low") is None:
                confidence = f"未估計（{row['ci_note']}）"
            else:
                confidence = (f"{row['ci_level']}% [{row['ci_low']}, {row['ci_high']}] "
                              f"{row['effect_unit']} ({row['ci_method']})")
                if row.get("ci_note"):
                    confidence += f" · {row['ci_note']}"
            releases = " · ".join(f"[批次 {number}]({url})"
                                  for number, url in enumerate(row["release_urls"], 1))
            cells = (row["platform"], row["metric"], row["conditions"], f"{row['baseline']} {row['unit']}",
                     f"{row['candidate']} {row['unit']}", f"{row['effect']} {row['effect_unit']}",
                     confidence, releases)
            lines.append("| " + " | ".join(map(markdown_cell, cells)) + " |")
        lines.append("")
    return "\n".join(lines)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path, help="reviewed JSON rows")
    parser.add_argument("--csv", type=Path, required=True)
    parser.add_argument("--markdown", type=Path, required=True)
    args = parser.parse_args()
    if len({path.resolve() for path in (args.input, args.csv, args.markdown)}) != 3:
        parser.error("input, CSV and Markdown must use distinct paths")
    try:
        rows = json.loads(args.input.read_text())
        csv_text, markdown_text = render_csv(rows), render_markdown(rows)
    except ValueError as error:
        parser.error(str(error))
    args.csv.write_text(csv_text)
    args.markdown.write_text(markdown_text)


if __name__ == "__main__":
    main()
