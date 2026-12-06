# SegGPT 部署與安全量測

2026-12-03（臺北時間）於 WSL2、RTX 5070 Ti 16 GiB、linux/amd64 執行。Python 使用 PyTorch 2.7.1+cu128 的 `SegGPTBackend`。repo 的 FastAPI runtime stage 尚未啟用，本次映像直接啟動 backend，未包含 HTTP 服務。Rust 使用 #43 的 `857095f93e440d23160f073ec117834131214219`、`ort 2.0.0-rc.15` 和 ONNX Runtime 1.31.1。

#54 沿用本次方法重測，並補上 RSS 拆解、預建 TensorRT 及映像裁剪比較。 [Rust runtime 的記憶體與冷啟動](rust-memory.md)

## 精簡 Python 與 Rust 的部署差距

精簡 Python 映像的 Docker 本機占用為 10.579 GB，Rust 為 6.149 GB，相差 4.430 GB。同一個 DAVIS FP32 案例，精簡 Python 到首推完成的中位數為 24.94 秒，Rust CUDA 為 9.24 秒。上游 Conda 版保留為參考。三者都使用 workspace 掛載模型與資料。Python 使用 CUDA 12.8／cuDNN 9.7.1，Rust 使用 CUDA 13／cuDNN 9，且 Rust 映像包含 TensorRT 10 與 Linux sm_120、PTX engine 建置資源。

| 指標 | 上游 Conda（參考） | 精簡 Python | Rust |
| --- | --- | --- | --- |
| Docker 本機占用（GB，image inspect） | 12.249 | 10.579 | 6.149 |
| 壓縮內容（docker image ls） | 4.29GB | 3.9GB | 2.37GB |
| 語言層盤點（計數口徑各異，不可直接比值） | 134 個 pip 可見套件，含 Conda 工具 | 48 個 eager 推論套件，含遷移依賴與 NVIDIA wheels | 26 個唯一 normal crate，含本體和 25 個遷移依賴，排除 dev/build |

精簡 Python 以固定 digest 的 Python 3.11.14 slim-bookworm 為底，使用固定版本的 PyTorch 2.7.1+cu128、torchvision 0.22.1+cu128 及其他 eager 推論相依套件。建置階段安裝 Python 套件，最終映像移除 pip、setuptools 和 wheel，並排除 Conda、torchaudio、Triton 編譯器及編譯工具鏈。套件數從 pip 安裝留下的 distribution metadata 讀取。

| 代表圖層（Docker history 四捨五入） | 上游 Conda（參考） | 精簡 Python | Rust |
| --- | --- | --- | --- |
| OS／直譯器基層 | 87.5 MB（OS） | 85.3MB（Debian）／52MB（Python） | 87.7 MB（OS） |
| 上游 Conda（含 PyTorch／CUDA） | 7.65 GB | — | — |
| 追加推論套件或固定 wheel 閉包 | 190 MB | 6.52GB | — |
| 原生系統套件／runtime 清理 | 31.4 MB | 10.4MB（上游原生套件）／6.51MB（追加原生套件與工具清理） | 885 kB |
| ORT ／ CUDA 與 cuDNN ／ TensorRT | 見 Conda 層 | CUDA 與 cuDNN 在 wheel 層 | 314 MB ／ 2.16 GB ／ 1.21 GB |
| 入口、模型設定與程式碼 | <1 MB | 各層見 JSONL | 1 MB（執行檔） |

圖層大小與 Docker 本機占用是不同欄位。現行 Rust 盤點使用 `just deploy-quant-inventory`。對應產物為 `output/i44/*-image.json`、`*-layers.jsonl`、`python-slim-image-list.txt`、`pip-list.json`、`python-slim-pip-list.json`、`cargo-tree.txt` 和 `*-native-versions.txt`。

## 已知漏洞

| 指標 | 上游 Conda（參考） | 精簡 Python | Rust |
| --- | --- | --- | --- |
| 語言套件稽核（僅掃描各自語言層） | 98 個 CVE、100 筆公告（unknown 100）。126/134 個 pip 可見套件（含 Conda 環境）。跳過 8 個（conda、conda-build、conda-libmamba-solver、libmambapy、menuinst、torch、torchaudio、torchvision）。無資料庫快照，結果隨時間變動 | 0 個 CVE、0 筆公告（各級 0）。46/48 個 pip 可見套件（精簡映像推論依賴）。跳過 2 個（torch、torchvision）。無資料庫快照，結果隨時間變動 | 0 個 CVE、0 筆公告（各級 0）。46 筆 lockfile 依賴，僅語言層。RustSec 95ffa3a6ea9f8b8b614bc6c85eff2937f9cc758b |
| Trivy 0.68.2 映像掃描（限可辨識套件） | 7642 個 CVE、7645 筆公告（low 3202、medium 2599、high 1731、critical 113）。掃描類別 lang-pkgs、os-pkgs | 246 個 CVE、264 筆公告（low 80、unknown 16、medium 108、high 52、critical 8）。掃描類別 lang-pkgs、os-pkgs | 24 個 CVE、24 筆公告（medium 21、low 3）。掃描類別 os-pkgs |

PyPI 無快照版本及分級。精簡映像的 pip-audit 跳過 CUDA 版 torch 與 torchvision，Trivy 則在可辨識的 Python 套件中回報 5 筆 torch 命中。RustSec 掃描 46 筆 lockfile 依賴，涵蓋此目標的 25 個 normal 依賴，另有 `pin-project-lite 0.2.18` yanked 警告。上游 Conda 的語言掃描含套件管理工具，Trivy OS 結果也受 `linux-libc-dev` 主導，並未掃描 WSL 核心或掛載驅動。手動複製的 ORT、CUDA、cuDNN 和 TensorRT 原生函式庫缺少部分可辨識套件資料。結果隨掃描時間、映像與資料庫而變動。

三個掃描共用同一資料庫快照。精簡 Python 的 Trivy 資料庫資訊為 `UpdatedAt: 2026-12-02 19:16:36.921442005 +0000 UTC`。Rust 重測使用 `just deploy-quant-audit` 和 `bash tools/deploy_quant/scan-images.sh rust`。產物位於 `output/i44/` 的 `*-audit.json`、`*audit-date.txt`、`trivy-*.json`、`trivy-*-image.txt` 與版本檔。

## 模型載入

在停用網路的容器內，以固定的本地 callback 寫入測試標記。把含 callback 的完整 `.pth` 位元組編碼後存入 ONNX metadata，再用 ONNX 1.19.1 載入並做模型檢查。

| 載入方式 | 本次建立標記 |
| --- | ---: |
| `torch.load(weights_only=False)` | 1/1 |
| `torch.load(weights_only=True)` | 0/1，拒絕 callback |
| `onnx.load` 與 `onnx.checker.check_model` | 0/1 |

結果描述兩種格式在這個載入案例的行為。ONNX 仍經由原生解析器及推論核心處理，原生函式庫涵蓋範圍見下一節。指令為 `just deploy-quant-load`，產物為 `output/i44/model-load.json`。

## 記憶體安全面

Rust crate 的 `src/**/*.rs` 有 **0 行**命中 `unsafe` 字詞。Cargo Geiger 0.13.0 掃描 25 個依賴 crate（另掃描本體），在其 `used` 分類中回報 609 個 unsafe functions、13,377 個 unsafe expressions、213 個 unsafe impl、10 個 unsafe traits、232 個 unsafe methods。這些是 Rust AST 節點數。工具另列 4 個使用過但未掃描的檔案，包括一個產生的 Rust 檔、兩份 README 及一個 ORT 資料檔，詳見 `used_but_not_scanned_files`。

ORT 的 session 和 operator、CUDA 與 cuDNN kernels、TensorRT parser/builder/runtime、系統 C/C++ runtime 仍在原生程式碼中。動態函式庫清單可以確認個別元件，但無法由清單推得執行指令占比。這次的 wall-clock、RSS 和 GPU 記憶體採樣沒有 CPU/GPU 指令對應資料，所以無法量出原生程式碼的執行占比。指令為 `just deploy-quant-audit` 和 `just deploy-quant-inventory`，產物為 `output/i44/project-unsafe.{txt,exit}`、`cargo-geiger.json`、`cargo-geiger-install.log`、`cargo-geiger.log` 和 `rust-native-libraries.txt`。

## 冷啟動與常駐記憶體

三個基線均使用 DAVIS `bike-packing-n1`、N=1、FP32、關閉 TF32，從全新的容器程序載入模型並執行一次推論。量測用 Linux `/proc/<pid>/stat` 的工作程序啟動時間到首次推論及後處理完成，扣除閒置採樣時的握手等待。模型初始化後、送入請求前取閒置值。推論期間輪詢核心的 `statm` 與 WSL 可回報的 `nvidia-smi memory.used`，GPU 記憶體是全卡讀值。量測期間執行 `nvidia-smi --query-compute-apps=pid,used_gpu_memory --format=csv` 只得到標頭，沒有可用的每程序數值。計時或採樣無法觀察到的瞬時記憶體峰值可能更高。TensorRT 空 cache 每輪新建專用目錄，再由新的程序重用該輪產出的 engine。磁碟與驅動的其他快取採執行時自然狀態。

| 每模式 3 輪，中位數（最小–最大） | 上游 Conda（參考） | 精簡 Python | Rust |
| --- | --- | --- | --- |
| 啟動至首推完成（秒） | 24.95（24.15–25.50） | 24.94（24.67–26.80） | CUDA 9.24（8.91–10.22）<br>TensorRT 空 cache 58.96（58.42–59.50）<br>TensorRT 有 cache 16.42（16.03–17.19） |
| 閒置 host RSS（MiB） | 812.1（808.5–812.4） | 768.0（766.0–768.3） | CUDA 1625.4（1624.9–1625.5）<br>TensorRT 空 cache 7497.4（7487.5–7504.0）<br>TensorRT 有 cache 5677.5（5674.2–5679.6） |
| 推論峰值 host RSS（MiB） | 1510.4（1493.1–1519.8） | 1468.1（1445.7–1468.6） | CUDA 1725.7（1725.1–1726.8）<br>TensorRT 空 cache 7497.7（7487.5–7504.0）<br>TensorRT 有 cache 5677.5（5674.2–5679.6） |
| 每輪 GPU 全卡基準（MiB） | 1874／1815／1790（極差 84） | 1781／1781／1781（極差 0） | CUDA 1852／1816／1790（極差 62）<br>TensorRT 空 cache 1851／1826／1790（極差 61）<br>TensorRT 有 cache 1815／2175／1790（極差 385） |
| 閒置 GPU 全卡（MiB） | 3506（3481–3586） | 3472（3472–3472） | CUDA 4152（4131–4187）<br>TensorRT 空 cache 4857（4829–5214）<br>TensorRT 有 cache 4271（4271–4296） |
| 推論峰值 GPU 全卡（MiB） | 4590（4565–4627） | 4556（4556–4556） | CUDA 6277（6245–6300）<br>TensorRT 空 cache 4955（4927–5312）<br>TensorRT 有 cache 4369（4369–4394） |

上游 Conda 與 Rust 使用原樣本，精簡 Python 於另一時段依相同案例、掛載、FP32、計時與取樣規則量測。原量測 preflight 為 1,874 MiB、GPU-Util 3%。全卡採樣包含其他程序與桌面用量，背景用量可能在輪內變化。精簡基線等待期間連續三次確認 `docker ps` 無 #48 或 Rust spike 量測容器，`nvidia-smi` 無可見 compute 程序，啟動前的量測入口再次檢查。

Rust 重測使用 `just deploy-quant-runtime`。本表的精簡 Python 數據取自歷史量測。產物為 `output/i44/runtime.json`、`runtime-python-slim.json`、`docker-preflight-python-slim.txt`、`gpu-preflight-python-slim.txt`、`gpu-wait-python-slim.log` 與各模式日誌。

## 重現

在 repo 根目錄執行。需要 `seggpt-rust-spike:local`、#35 的 `data/testset` 與 `output/onnx/seggpt_n1.onnx`、`model/seggpt_vit_large.pth`，及本機 git 物件中的 #43 固定 commit。主機的系統 Python 只使用標準函式庫，負責採集主機 `/proc`、呼叫 Docker 和製表。Rust 建置把該版本解開到本 worktree 的 `.cache`，並另加一個單次推論入口。可以用 `SEGGPT_WORKSPACE` 指定含資料的 workspace。

```sh
just deploy-quant-test
just deploy-quant-build-rust
just deploy-quant-image rust
just deploy-quant-inventory
just deploy-quant-audit
just onnx-export-image
just deploy-quant-load
just deploy-quant-runtime
just deploy-quant-report
```

報表入口把完成的指標彙整為 `output/i44/rows.json`，報表位於 `output/i44/summary.md`。
