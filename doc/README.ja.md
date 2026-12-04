# seggpt

**[English](../README.md)** | **[繁體中文](README.zh-TW.md)** | **[简体中文](README.zh-CN.md)** | **[日本語](README.ja.md)**

SegGPT visual prompt セグメンテーション backend。target image と 1 つ以上の `(reference_image, reference_mask)` ペアを与えると、安定した Python API もしくは HTTP wrapper を介して raw mask を返す。モデル重みは BAAI SegGPT ViT-Large を使用。

このリポジトリは純粋な推論のみを担う。Mask の完全性判定、bbox 計算、RLE エンコード、status code は下流 consumer の責任。

## アーキテクチャ

3 層レイヤ、下から積み上がる:

| Layer | パス | 役割 |
|---|---|---|
| Layer 1 | `src/seggpt/runtime/` | カーネル — SegGPT model + service code（stateful `target` / `prompt` / `reset`）。内部利用、外部に露出しない。 |
| Layer 2 | `src/seggpt/api/` | 安定した Python API: `SegGPTBackend.infer(target, refs, masks)` -> raw `{mask, class_id, inference_latency_ms, gpu_mem_mb}`。Stateless one-shot。下流 consumer が import すべきエントリポイント。 |
| Layer 3 | `rust/seggpt_rs/src/bin/seggpt-http.rs` | 外部クライアント向けの Rust HTTP サービス。 |

## Quick Start

```bash
cd docker
just docker build        # devel image をビルド
just docker build test   # lint + smoke test
just docker run          # コンテナ起動（model + prompts をマウント）
```

コンテナ内で Python API:

```python
from seggpt.api import SegGPTBackend

backend = SegGPTBackend(
    model_path="/workspace/model/seggpt_vit_large.pth",
    config_path="/workspace/config/seggpt_vit_large.yaml",
)
result = backend.infer(target_image, reference_images, reference_masks)
# {'mask': ndarray (C,H,W), 'class_id': ndarray, 'inference_latency_ms': float, 'gpu_mem_mb': float}
```

HTTP（Layer 3）の起動方法は [HTTP API](rust-http.md) を参照。

`TESTSET` を hmbb PNG を含むテストセットのディレクトリに設定し、`instance 2` でサービスを起動します。

```bash
curl --fail-with-body --silent --show-error http://localhost:8888/healthz
curl --fail-with-body --silent --show-error http://localhost:8888/infer \
    -F "target=@$TESTSET/hmbb_3.png" \
    -F "refs=@$TESTSET/hmbb_1.png" -F "refs=@$TESTSET/hmbb_2.png" \
    -F "masks=@$TESTSET/hmbb_1_mask.png" -F "masks=@$TESTSET/hmbb_2_mask.png" \
    -o http-mask.json
```

## ディレクトリ構造

```
seggpt/
├── docker/                      Docker 環境（base subtree）
│   ├── .base/                   ycpss91255-lab/base からの git subtree
│   ├── Dockerfile               per-repo Dockerfile
│   ├── compose.yaml             setup.sh が自動生成（手動編集不可）
│   ├── setup.toml               per-repo runtime 設定（.base/dist/setup.toml に重ねる）
│   └── test/bats/smoke/         docker image smoke tests（bats）
├── src/
│   └── seggpt/                  Python package（`seggpt` として install）
│       ├── runtime/             Layer 1 kernel（旧 SegGPT model + service から移植）
│       ├── api/                 Layer 2 Python API（安定契約）
│       └── server/              Python server の予約ディレクトリ
├── third_party/
│   └── detectron2/              detectron2 v0.6（git subtree）
├── test/
│   ├── unit/                    pytest unit tests
│   ├── integration/             pytest integration tests
│   └── smoke/                   pytest smoke tests
└── doc/
    ├── changelog/CHANGELOG.md
    ├── test/TEST.md
    └── README.{zh-TW,zh-CN,ja}.md
```

## Linux x86-64 向け Rust 実行イメージ

Rust の aarch64／Jetson 向け実行イメージは実機での検証が必要です。[#41](https://github.com/ycpss91255-lab/seggpt/issues/41) を参照してください。

Docker で実行イメージをビルドし、別のコンテナで CPU テストを実行します。テストにはリポジトリ内の golden fixture を使用し、実行時はネットワークを無効にします。ビルドにはネットワーク接続が必要です。

```bash
just rust-runtime-image --no-cache
just rust-runtime-test --no-cache
```

WSL2 で GPU スモークテストを実行する前に、`SEGGPT_WORKSPACE` 内のモデルディレクトリに `instance_n2.onnx` を配置します。既存の成果物を使うか、ワークスペースに `model/seggpt_vit_large.pth` を置いて次のコマンドでエクスポートします。

```bash
# SEGGPT_WORKSPACE must contain this checkout.
export SEGGPT_WORKSPACE=/path/to/workspace
just --justfile tools/spike/justfile onnx-build-image
just --justfile rust/justfile api-model instance 2
```

スモークテストにモデルディレクトリを渡します。実行時に ONNX をマウントし、GPU がアイドル状態であることを確認してから、出力マスクを hmbb の期待マスクと比較します。合格基準は mIoU > 0.9 です。

```bash
just rust-runtime-smoke "$SEGGPT_WORKSPACE/output/i39/models"
```

結果は [Rust 実行イメージの計測](rust-runtime.md) を参照してください。

## テスト

詳細なテストインベントリは [TEST.md](test/TEST.md) を参照。

## ライセンス

Apache-2.0。[LICENSE](../LICENSE) を参照。
