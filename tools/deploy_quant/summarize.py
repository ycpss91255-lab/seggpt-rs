"""整理成功產出的原始量測資料，保留缺測狀態。"""
import json
import re
import statistics
import sys
from pathlib import Path

from counts import advisories, crate_count, geiger_counts, pip_count


def read(out, name):
    path = out / name
    return path.read_text() if path.exists() else ""


def data(out, name):
    raw = read(out, name)
    return json.loads(raw) if raw.strip() else None


def advisory_summary(records):
    counts = advisories(records)
    severity = "、".join(f"{level} {count}" for level, count in counts["severity"].items())
    return f"{counts['cves']} 個 CVE、{counts['advisories']} 筆公告（{severity or '各級 0'}）"


def audit_result(out, name):
    raw = data(out, f"{name}.json")
    if raw is None:
        return "缺測，見掃描日誌"
    if name.endswith("pip-audit"):
        packages = raw["dependencies"]
        records = [item for package in packages for item in package.get("vulns", [])]
        skipped = sorted(package["name"] for package in packages if package.get("skip_reason"))
        population = "含 Conda 環境" if name == "pip-audit" else "精簡映像推論依賴"
        scope = f"{len(packages) - len(skipped)}/{len(packages)} 個 pip 可見套件（{population}）"
        excludes = f"。跳過 {len(skipped)} 個（{'、'.join(skipped)}）" if skipped else ""
        return f"{advisory_summary(records)}。{scope}{excludes}。無資料庫快照，結果隨時間變動"
    results = raw.get("vulnerabilities")
    if results is None:
        return "缺測，見 cargo-audit.json"
    records = [entry["advisory"] for entry in results["list"]]
    for record in records:
        cvss = record.get("cvss")
        if isinstance(cvss, str):
            score = re.fullmatch(r"\d+(?:\.\d+)?", cvss)
            if score:
                value = float(cvss)
                record["severity"] = next(
                    level for floor, level in [(9, "critical"), (7, "high"), (4, "medium"),
                                               (0.1, "low"), (0, "none")]
                    if value >= floor
                )
    count = raw.get("lockfile", {}).get("dependency-count", "缺測")
    revision = raw.get("database", {}).get("last-commit", "缺測")
    return f"{advisory_summary(records)}。{count} 筆 lockfile 依賴，僅語言層。RustSec {revision}"


def image_scan_result(raw):
    if not raw or not raw.get("Results"):
        return "缺測"
    targets = raw["Results"]
    records = [
        {"id": item["VulnerabilityID"], "severity": item.get("Severity")}
        for target in targets for item in target.get("Vulnerabilities", [])
    ]
    classes = "、".join(sorted({target["Class"] for target in targets}))
    return f"{advisory_summary(records)}。掃描類別 {classes}"


def summarize(out):
    rows = []

    def row(metric, python, rust, command, artifact, *, slim="—"):
        rows.append(dict(metric=metric, python=python, rust=rust, command=command,
                         artifact=artifact, python_slim=slim))

    def image(implementation, baseline):
        raw = data(out, f"{implementation}-image.json")
        return f"{raw[0]['Size'] / 1e9:.3f} GB（{baseline}）" if raw else "缺測"

    row("映像大小（基線不對等）", image("python", "上游 PyTorch／Conda"),
        image("rust", "Ubuntu／手選函式庫"), "just deploy-quant-inventory",
        "{python,python-slim,rust}-{image.json,layers.jsonl}",
        slim=image("python-slim", "Python slim／cu128 wheels"))
    pip = read(out, "pip-list.json")
    slim_pip = read(out, "python-slim-pip-list.json")
    crates = read(out, "cargo-tree.txt")
    tree = "\n".join(line.split(" (", 1)[0] for line in crates.splitlines())
    python_deps = f"{pip_count(pip)} 個 pip 可見套件（含 Conda 工具）" if pip else "缺測"
    rust_deps = f"{crate_count(tree)} 個唯一 normal crate（含本體）" if crates else "缺測"
    row("依賴盤點（不可直接比值，不含系統套件與原生函式庫）", python_deps, rust_deps,
        "just deploy-quant-build-rust && just deploy-quant-inventory",
        "{pip-list,python-slim-pip-list}.json / cargo-tree.txt / *-native-libraries.txt",
        slim=f"{pip_count(slim_pip)} 個推論依賴（含遞移套件）" if slim_pip else "缺測")
    row("語言層漏洞（涵蓋不同，排除 OS 與原生函式庫）", audit_result(out, "pip-audit"), audit_result(out, "cargo-audit"),
        "just deploy-quant-audit（Rust）",
        "{pip,cargo,python-slim-pip}-audit.json / *audit-date.txt / rustsec-revision.txt",
        slim=audit_result(out, "python-slim-pip-audit"))
    scans = {name: data(out, f"trivy-{name}.json") for name in ("python", "python-slim", "rust")}
    if any(scans.values()):
        row("Trivy 映像漏洞（限可辨識套件）",
            image_scan_result(scans["python"]), image_scan_result(scans["rust"]),
            "bash tools/deploy_quant/scan-images.sh rust",
            "trivy-{python,python-slim,rust}.json / trivy-*-version.txt",
            slim=image_scan_result(scans["python-slim"]))
    load = data(out, "model-load.json") or {}
    row("模型載入標記", load.get("torch_weights_only_false_marker", "缺測"),
        load.get("onnx_metadata_marker", "缺測"), "just deploy-quant-load", "model-load.json")
    cargo_geiger = data(out, "cargo-geiger.json")
    unsafe = read(out, "project-unsafe.txt")
    unsafe_status = read(out, "project-unsafe.exit").strip()
    own = f"{len(unsafe.splitlines())} 行" if unsafe_status in {"0", "1"} else "缺測"
    deps = "缺測，見工具日誌"
    if cargo_geiger:
        packages = [package for package in cargo_geiger["packages"]
                    if package["package"]["id"]["name"] != "seggpt_rs"]
        deps = str(geiger_counts({"packages": packages}))
    row("unsafe", "—", f"crate {own}；依賴 {deps}", "just deploy-quant-audit",
        "project-unsafe.txt / cargo-geiger.json / rust-audit-tools.log")
    samples = (data(out, "runtime.json") or []) + (data(out, "runtime-python-slim.json") or [])

    def runtime(mode, key, divisor):
        selected = [entry[key] for entry in sorted(samples, key=lambda entry: entry["sample"])
                    if entry["mode"] == mode and entry.get(key) is not None]
        if not selected:
            return "缺測"
        if key == "gpu_baseline_mib":
            rounds = "／".join(str(value) for value in selected)
            low, high = min(selected), max(selected)
            return f"{rounds}（{low}–{high}，極差 {high - low}）"
        median = statistics.median(selected) / divisor
        if key.endswith("_gpu_mib"):
            return f"{median:.0f}（{min(selected)}–{max(selected)}，n={len(selected)}）"
        return f"{median:.2f}（n={len(selected)}）"

    for metric, key, divisor in [
        ("冷啟動（秒）", "first_inference_seconds", 1),
        ("閒置 RSS（MiB）", "idle_rss_bytes", 2**20),
        ("推論峰值 RSS（MiB）", "inference_peak_rss_bytes", 2**20),
        ("GPU 基準各輪與極差（MiB）", "gpu_baseline_mib", 1),
        ("閒置 GPU 全卡（含背景用量，MiB）", "idle_gpu_mib", 1),
        ("推論峰值 GPU 全卡（含背景用量，MiB）", "inference_peak_gpu_mib", 1),
    ]:
        rust = "\n".join(f"{mode} {runtime(mode, key, divisor)}"
                         for mode in ("cuda", "tensorrt-empty", "tensorrt-cached"))
        row(metric, runtime("python", key, divisor), rust,
            "just deploy-quant-runtime（Rust）",
            "runtime{,-python-slim}.json / 各模式日誌",
            slim=runtime("python-slim", key, divisor))
    (out / "rows.json").write_text(json.dumps(rows, ensure_ascii=False, indent=2) + "\n")


if __name__ == "__main__":
    summarize(Path(sys.argv[1]))
