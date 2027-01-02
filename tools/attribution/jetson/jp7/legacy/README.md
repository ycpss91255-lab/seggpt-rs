# #46 歷史實驗

- `baseline.sh` 對應早期小型 baseline，測量 CUDA、TensorRT 的 N=1、8。暖機三對、冷啟動五對取決於當時 runner 的預設值。
- `trt-l3.sh` 對應 TensorRT builder optimization level 3 重建，從同目錄的 baseline 腳本產生 TensorRT 重跑版本。它會搬移既有 level 0 的 engine、模型及 baseline 結果，並清除重建用的快取目錄。

這兩份為去識別的歷史紀錄，已移除主機快照中的登入清單。舊版 worker 的環境變數及配對預設與目前不同。引用主矩陣數字時以 v2 為準。

若要重現，請用獨立的歷史實驗工作區設定 `SEGGPT_JETSON_WORKSPACE`，用 `SEGGPT_LEGACY_REPO` 指向當時版本的 repo，映像可由 `SEGGPT_JETSON_IMAGE` 指定。請勿在現行量測工作區執行。
