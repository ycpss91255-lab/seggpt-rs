"""DGX Spark 對照矩陣的排程與各格環境設定。"""

from collections import namedtuple


PROVIDERS = ("cuda", "cuda-tf32", "tensorrt")
COUNTS = (1, 2, 4, 8)
VARIANTS = ("baseline", "allocator", "preallocated", "blob", "allocator-preallocated", "allocator-blob")
SUITES = ("timing", "sustain", "ablation", "faults", "audit", "cpu",
          "matrix", "core", "tail", "startup", "boundary", "cores")
THREADS = (4, 10, 20)
# 固定 glibc 門檻，關閉會隨釋放大小調高的動態 mmap 門檻。
MMAP = {"MALLOC_MMAP_THRESHOLD_": "131072", "MALLOC_TRIM_THRESHOLD_": "131072"}
# 大型緩衝區改由 heap 配置並保留，不在每次推論重新 mmap。
RETAIN = {"MALLOC_MMAP_MAX_": "0", "MALLOC_TRIM_THRESHOLD_": str(1024**3)}
# N=8 圖在 15 GiB 的 arena 上限下無法完成，兩端改用同一個 24 GiB 上限。
N8_ARENA = {"I35_N8_ARENA_BYTES": str(24 * 1024**3)}

PRE = {"I48_PREPROCESS": "preallocated"}
POST = {"I48_POSTPROCESS": "fast"}
TENSORS = {"I48_TENSORS": "/ws/cache/tensors"}
BLAS = {"OPENBLAS_NUM_THREADS": "1"}
LAZY = {"I48_LAZY": "1"}
NO_CV = {**TENSORS, "I48_STUB_CV2": "1"}
ISOLATED = ("isolated", "lean", "tensors-lean")
# 每個對照相對於所屬基準只改一項設定。
CONTROLS = {
    "pre": PRE, "post": POST, "optimized": {**PRE, **POST}, "shared": {**PRE, **POST, "I48_CORE": "shared"},
    "optimized-cv1": {**PRE, **POST, "I48_CV_THREADS": "1"},
    "pyc": {"PYTHONDONTWRITEBYTECODE": "", "PYTHONPYCACHEPREFIX": "/ws/cache/pyc"},
    "tensors": TENSORS, "tensors-nocv2": NO_CV,
    "openblas1": BLAS, "lazy": LAZY, "lean": {**BLAS, **LAZY}, "tensors-lean": {**NO_CV, **BLAS, **LAZY},
    "ortvalue": {"I48_ORTVALUE": "1"},
}

Cell = namedtuple("Cell", "suite ep n mode pair language variant")
Cell.name = property(lambda cell: "-".join(filter(None, (
    cell.suite, cell.ep, f"n{cell.n}", cell.mode, cell.variant, f"p{cell.pair}", cell.language))))


def pairs(mode, n):
    if mode == "cold":
        return 10 if n == 1 else 5
    return 5 if n <= 2 else 3


def alternating(pair, **fields):
    languages = ("python", "rust") if pair % 2 else ("rust", "python")
    return [Cell(pair=pair, language=language, **fields) for language in languages]


def rotated(variants, pair):
    """每輪換不同的起點，避免固定的先後順序。"""
    offset = (pair - 1) % len(variants)
    return variants[offset:] + variants[:offset]


def controlled(suite, mode, providers, counts, rounds, variants):
    return [Cell(suite, ep, n, mode, pair, "rust" if variant.startswith("rust") else "python", variant)
            for pair in range(1, rounds + 1) for ep in providers for n in counts
            for variant in rotated(variants(pair, n), pair)]


def timing():
    # 逐輪走完整個矩陣，讓長時間漂移平均分散到各格。
    cells = []
    for pair in range(1, 11):
        for mode in ("warm", "cold"):
            for ep in PROVIDERS:
                for n in COUNTS:
                    if pair <= pairs(mode, n):
                        cells += alternating(pair, suite="timing", ep=ep, n=n, mode=mode, variant="")
    return cells


def ablation():
    cells = []
    variants = (*VARIANTS, "rust")
    for pair in range(1, 4):
        for n in (1, 4):
            offset = 2 * (pair - 1)
            cells += [Cell("ablation", "cuda", n, "warm", pair,
                           "rust" if variant == "rust" else "python", variant)
                      for variant in variants[offset:] + variants[:offset]]
    return cells


def plan(suite):
    if suite == "timing":
        return timing()
    if suite == "ablation":
        return ablation()
    if suite == "faults":
        return [cell for pair in (1, 2, 3) for ep in ("cuda", "tensorrt") for n in (1, 8)
                for variant in ("default", "mmap", "retain")
                for cell in alternating(pair, suite=suite, ep=ep, n=n, mode="diagnostic", variant=variant)]
    if suite == "cpu":
        return [cell for pair in (1, 2, 3) for threads in THREADS
                for cell in alternating(pair, suite=suite, ep="cpu", n=1, mode="warm", variant=f"t{threads}")]
    if suite == "sustain":
        return [cell for index, ep in enumerate(PROVIDERS, 1)
                for cell in alternating(index, suite=suite, ep=ep, n=1, mode=suite, variant="")]
    if suite == "audit":
        # N=1／4／8 分別涵蓋各組 CUDA 選項的門檻。
        cells = [cell for index, ep in enumerate(PROVIDERS, 1) for n in (1, 4, 8)
                 for cell in alternating(index, suite=suite, ep=ep, n=n, mode="cold", variant="")]
        return cells + [c._replace(variant="shared") for c in cells if c.language == "python" and c.n in (1, 8)]
    if suite == "matrix":
        def versions(pair, n):
            names = ("baseline", "optimized", "rust", "rust-optimized")
            if pair <= 3:
                names += ("pre", "post")
                if n in (1, 8):
                    names += ("rust-pre", "rust-post", "optimized-cv1")
            return names

        return controlled(suite, "warm", PROVIDERS, COUNTS, 5, versions)
    if suite == "core":
        cells = controlled(suite, "warm", PROVIDERS, (1, 8), 10, lambda _, n: (
            ("optimized", "shared", "rust-optimized") if n == 1 else ("optimized", "shared")))
        return [cell for cell in cells if cell.pair <= 5 or (cell.n == 1 and cell.ep != "tensorrt")]
    if suite == "tail":
        return controlled(suite, "long", PROVIDERS, (1,), 3, lambda *_: (
            "baseline", "optimized", "rust", "rust-optimized"))
    if suite == "startup":
        return controlled(suite, "cold", ("cuda", "tensorrt"), (1,), 10, lambda *_: (
            "baseline", "rust", "pyc", "tensors", "tensors-nocv2",
            "openblas1", "isolated", "lazy", "lean", "tensors-lean"))
    if suite == "boundary":
        return controlled(suite, "diagnostic", PROVIDERS, (1,), 3, lambda *_: ("ortvalue",))
    if suite == "cores":
        return [cell for pair in (1, 2, 3) for variant in rotated(("t10-any", "t10-big"), pair)
                for cell in alternating(pair, suite=suite, ep="cpu", n=1, mode="warm", variant=variant)]
    raise ValueError(f"未知的實驗：{suite}")


def environment(cell):
    result = dict(N8_ARENA) if cell.n == 8 and cell.ep != "cpu" else {}
    if cell.suite == "audit" and cell.variant == "shared":
        return {**result, "I48_CORE": "shared"}
    if cell.suite == "faults":
        result["I48_FAULTS"] = "1"
    if cell.variant == "mmap" or cell.variant.startswith("allocator"):
        result.update(MMAP)
    if cell.variant == "retain":
        result.update(RETAIN)
    if cell.suite == "ablation" and cell.variant.endswith(("preallocated", "blob")):
        result["I48_PREPROCESS"] = cell.variant.removeprefix("allocator-")
    if cell.suite == "cpu":
        result["I48_THREADS"] = cell.variant.removeprefix("t")
    if cell.suite == "cores":
        result["I48_THREADS"] = "10"
    if cell.suite in ("matrix", "core", "tail", "boundary"):
        result.update(RETAIN)
    return {**result, **CONTROLS.get(cell.variant.removeprefix("rust-"), {})}


def pinned(cell):
    """第三輪固定在大核，只有核心配置對照的一組例外。"""
    return cell.suite in ("matrix", "core", "tail", "startup", "boundary") or cell.variant == "t10-big"
