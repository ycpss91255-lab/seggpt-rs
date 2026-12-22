"""彙整兩種部署映像的盤點與掃描結果。"""
import argparse
from collections import Counter
import json
from pathlib import Path

from tools.deploy_quant.counts import advisories, crate_count, pip_count


def deployment(output, implementation):
    image, = json.loads((output / f"{implementation}-image.json").read_text())
    layers = (output / f"{implementation}-layers.jsonl").read_text().splitlines()
    if implementation == "python":
        listing = (output / "python-pip-list.json").read_text()
        dependencies = {"distributions": pip_count(listing)}
    else:
        listing = (output / "rust-cargo-tree.txt").read_text().splitlines()
        dependencies = {"normal_crates": crate_count("\n".join(listing[1:]))}

    manifest = output / f"{implementation}-native.txt"
    dependencies["native_files"] = None
    if manifest.exists():
        filenames = (Path(line.split(maxsplit=1)[1]).relative_to("/opt/seggpt")
                     for line in manifest.read_text().splitlines())
        dependencies["native_files"] = dict(Counter(path.parts[0] for path in filenames))

    scan_path = output / f"trivy-{implementation}.json"
    scan = None
    if scan_path.exists():
        targets = json.loads(scan_path.read_text()).get("Results") or []
        records = [
            {"id": item["VulnerabilityID"], "severity": item.get("Severity")}
            for target in targets for item in target.get("Vulnerabilities") or []
        ]
        scan = {**advisories(records), "classes": sorted({target["Class"] for target in targets})}
    return {
        "image_id": image["Id"],
        "size_bytes": image["Size"],
        "layers": [json.loads(layer) for layer in layers],
        "dependencies": dependencies,
        "scan": scan,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    print(json.dumps({kind: deployment(args.output, kind) for kind in ("python", "rust")},
                     ensure_ascii=False, indent=2))
