"""DGX Spark 對照矩陣的排程與各格環境設定。"""

from collections import namedtuple


PROVIDERS = ("cuda", "cuda-tf32", "tensorrt")
COUNTS = (1, 2, 4, 8)
VARIANTS = ("baseline", "allocator", "preallocated", "blob", "allocator-preallocated", "allocator-blob")
THREADS = (4, 10, 20)
# 固定 glibc 門檻，關閉會隨釋放大小調高的動態 mmap 門檻。
MMAP = {"MALLOC_MMAP_THRESHOLD_": "131072", "MALLOC_TRIM_THRESHOLD_": "131072"}
# 大型緩衝區改由 heap 配置並保留，不在每次推論重新 mmap。
RETAIN = {"MALLOC_MMAP_MAX_": "0", "MALLOC_TRIM_THRESHOLD_": str(1024**3)}
# N=8 圖在 15 GiB 的 arena 上限下無法完成，兩端改用同一個 24 GiB 上限。
N8_ARENA = {"I35_N8_ARENA_BYTES": str(24 * 1024**3)}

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
    if suite in ("sustain", "audit"):
        mode = "sustain" if suite == "sustain" else "cold"
        return [cell for index, ep in enumerate(PROVIDERS, 1)
                for cell in alternating(index, suite=suite, ep=ep, n=1, mode=mode, variant="")]
    raise ValueError(f"未知的實驗：{suite}")


def environment(cell):
    result = dict(N8_ARENA) if cell.n == 8 and cell.ep != "cpu" else {}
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
    return result
