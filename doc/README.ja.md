# seggpt-rs

**[English](../README.md)** | **[繁體中文](README.zh-TW.md)** | **[简体中文](README.zh-CN.md)** | **[日本語](README.ja.md)**

## アーキテクチャ

SegGPT は 1 組以上の参照画像とマスクを使って対象画像をセグメント化します。BAAI SegGPT ViT-Large の重みをモードと参照組数ごとに ONNX へエクスポートします。Rust が前処理と後処理を行い、ONNX Runtime（`ort`）で CUDA FP32 またはビルド済みの TensorRT EP context を使用します。HTTP API はマスク、クラス ID、推論時間、GPU arena のメモリ使用量を返します。

## クイックスタート

Linux x86-64 では Docker（Buildx を含む）、`just`、`curl` が必要です。この手順では CPU を使用します。`SEGGPT_WORKSPACE` にクローン先を含む作業ディレクトリを指定し、`output/onnx/seggpt_n2.onnx` と `data/testset` 内の hmbb PNG を用意します。この例では参照画像とマスクを 2 組使います。

```bash
export SEGGPT_WORKSPACE=/path/to/workspace
```

入力を生成する場合は、作業ディレクトリ内の `model/` に `seggpt_vit_large.pth` を、`data/davis/` に `DAVIS-2017-trainval-480p.zip` を置き、リポジトリのルートで次のコマンドを実行します。

```bash
just onnx-export-image
just onnx-export "$SEGGPT_WORKSPACE/model" "$SEGGPT_WORKSPACE/output"
just --justfile tools/spike/justfile onnx-build-image
just --justfile tools/spike/justfile onnx-testset
```

[ONNX エクスポートと FP32 golden](onnx-export.md)

x86-64 イメージをビルドし、CPU テストを実行してから、HTTP サービスを起動します。

```bash
just build
just test
MODEL_DIR="$SEGGPT_WORKSPACE/output/onnx" just run instance 2
```

別の端末で同じ作業ディレクトリを指定します。`/healthz` が `{"status":"ok"}` を返したら、hmbb のリクエストを送信します。

```bash
export SEGGPT_WORKSPACE=/path/to/workspace
TESTSET="$SEGGPT_WORKSPACE/data/testset"
curl --fail-with-body --silent --show-error http://127.0.0.1:8888/healthz
curl --fail-with-body --silent --show-error http://127.0.0.1:8888/infer \
    -F "target=@$TESTSET/hmbb_3.png" \
    -F "refs=@$TESTSET/hmbb_1.png" -F "refs=@$TESTSET/hmbb_2.png" \
    -F "masks=@$TESTSET/hmbb_1_mask.png" -F "masks=@$TESTSET/hmbb_2_mask.png" \
    -o http-mask.json
```

レスポンスは `http-mask.json` に保存されます。モデルの引数を省略すると、`just run` は Instance N=1 モデルを読み込みます。リクエストの項目、TensorRT EP context の起動方法、CLI とのピクセル単位の比較は HTTP API ガイドを参照してください。 [HTTP API](rust-http.md)

SegGPT の HTTP イメージは `docker/` で定義されています。`just run` は既定で `--ep cpu` を渡します。`SEGGPT_HTTP_EP=cuda` を指定すると CUDA を使えます。WSL2 では `just run` が `/dev/dxg` を検出し、`/usr/lib/wsl` を読み取り専用でマウントします。それ以外のホストでは `--gpus all` を使います。Docker の GPU 引数は `SEGGPT_HTTP_GPU_FLAGS` で上書きできます。 [WSL2 と TensorRT の設定](rust-http.md#tensorrt-epcontext) · [Docker イメージガイド（繁体字中国語）](../docker/README.md)

## CPU モード

`seggpt-infer` と `seggpt-http` の `--ep cpu` は、GPU を使わない受け入れテスト用です。Ryzen 9 5950X で参照画像とマスクを 1 組使用した場合、推論だけで画像 1 枚あたり約 4.5 秒かかるため、デプロイには適していません。テストの実行前に、評価データと PyTorch FP32 の参照結果を用意してください。[CPU の設定と測定結果](rust-cpu.md)

```bash
just cpu-accept
```

## Jetson AGX Orin

Jetson では `rust/jetson/` の専用 L4T イメージを使用します。このイメージは `docker/` の HTTP イメージから独立しています。JetPack 6 aarch64 では Jetson ガイドに従ってクローン先とモデルを準備し、L4T コンテナと Rust バイナリをビルドします。CUDA と TensorRT の実行手順および実機測定については Jetson ガイドと次の issue を参照してください。 [Jetson](rust-jetson.md) · [seggpt-rs #11](https://github.com/ycpss91255-lab/seggpt-rs/issues/11)

```bash
just jetson-image
just jetson-build
```

## 精度と性能

RTX 5070 Ti では Rust の CUDA と TensorRT FP32 の両方で、全 36 ケースのマスクが PyTorch FP32 とのピクセル一致率 ≥0.999 を達成しました。参照 2 組のデスクトップ sweep では、処理全体の中央値は CUDA で 239.03 ms、ビルド済み TensorRT で 204.76 ms でした。Orin の精度と処理時間は Jetson ガイドを参照してください。 [デスクトップの測定結果](rust-spike-report.md) · [実行イメージの測定結果](rust-runtime.md)

## ライセンス

Apache-2.0. 参照 [LICENSE](../LICENSE).
