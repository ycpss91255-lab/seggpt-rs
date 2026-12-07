mod runtime_options;
use runtime_options::RuntimeEp;

use axum::{
    body::Bytes,
    extract::{
        multipart::{MultipartError, MultipartRejection},
        DefaultBodyLimit, Multipart, State,
    },
    http::StatusCode,
    response::{IntoResponse, Response},
    routing::{get, post},
    Json, Router,
};
use image::{ImageFormat, ImageReader, Limits};
use seggpt_rs::{Inference, Input, Mode, Pixels, SegGpt};
use serde_json::json;
use std::{
    error::Error,
    io::Cursor,
    process::Command,
    sync::{Arc, Mutex},
};
use tokio::{net::TcpListener, sync::Semaphore};

const BODY_LIMIT: usize = 32 * 1024 * 1024;
const PIXEL_LIMIT: usize = 4 * 1024 * 1024;
const CLASS_LIMIT: i64 = 32;
const ORT_INTRA_THREADS: &str = "SEGGPT_ORT_INTRA_OP_THREADS";
const ORT_INTER_THREADS: &str = "SEGGPT_ORT_INTER_OP_THREADS";
type Backend = Box<dyn FnMut(Prompt) -> Result<Inference, HttpError> + Send>;

#[derive(Clone)]
struct App {
    backend: Arc<Mutex<Backend>>,
    admission: Arc<Semaphore>,
}

struct HttpError(StatusCode, String);

impl HttpError {
    fn bad(message: impl Into<String>) -> Self {
        Self(StatusCode::BAD_REQUEST, message.into())
    }

    fn internal(error: impl std::fmt::Display) -> Self {
        eprintln!("推論失敗：{error}");
        Self(StatusCode::INTERNAL_SERVER_ERROR, "推論失敗".into())
    }
}

impl From<MultipartError> for HttpError {
    fn from(error: MultipartError) -> Self {
        Self(error.status(), "無法讀取 multipart 請求".into())
    }
}

impl IntoResponse for HttpError {
    fn into_response(self) -> Response {
        (self.0, Json(json!({"error": self.1}))).into_response()
    }
}

struct Prompt {
    target: Option<Bytes>,
    refs: Vec<Bytes>,
    masks: Vec<Bytes>,
    mode: Mode,
    ids: Option<Vec<Vec<i64>>>,
}

fn mode(text: &str) -> Result<Mode, HttpError> {
    match text {
        "instance" => Ok(Mode::Instance),
        "semantic" => Ok(Mode::Semantic),
        _ => Err(HttpError::bad("mode 必須是 instance 或 semantic")),
    }
}

async fn parse(mut form: Multipart) -> Result<Prompt, HttpError> {
    let mut prompt = Prompt {
        target: None,
        refs: Vec::new(),
        masks: Vec::new(),
        mode: Mode::Instance,
        ids: None,
    };
    let mut has_mode = false;
    while let Some(field) = form.next_field().await? {
        match field.name() {
            Some("target") if prompt.target.is_none() => prompt.target = Some(field.bytes().await?),
            Some("refs") => prompt.refs.push(field.bytes().await?),
            Some("masks") => prompt.masks.push(field.bytes().await?),
            Some("mode") if !has_mode => {
                prompt.mode = mode(&field.text().await?)?;
                has_mode = true;
            }
            Some("class_id") if prompt.ids.is_none() => {
                prompt.ids = Some(
                    serde_json::from_slice(&field.bytes().await?)
                        .map_err(|_| HttpError::bad("class_id 須為 JSON 巢狀整數陣列"))?,
                );
            }
            _ => return Err(HttpError::bad("multipart 欄位未知、缺少名稱或重複")),
        }
    }
    if prompt.target.is_none() || prompt.refs.is_empty() || prompt.refs.len() != prompt.masks.len()
    {
        return Err(HttpError::bad("需要 target 與等量且非空的 refs 和 masks"));
    }
    if let Some(ids) = &prompt.ids {
        if ids.len() != prompt.refs.len()
            || ids
                .iter()
                .any(|row| row.len() != 1 || row[0] >= CLASS_LIMIT)
        {
            return Err(HttpError::bad("每張遮罩須有一個 class_id，最大值為 31"));
        }
    }
    Ok(prompt)
}

struct Raster {
    shape: Vec<usize>,
    bytes: Vec<u8>,
}

impl Raster {
    fn png(bytes: &[u8], rgb: bool) -> Result<Self, HttpError> {
        let mut reader = ImageReader::with_format(Cursor::new(bytes), ImageFormat::Png);
        let mut limits = Limits::default();
        limits.max_image_width = Some(4096);
        limits.max_image_height = Some(4096);
        limits.max_alloc = Some(64 * 1024 * 1024);
        reader.limits(limits);
        let image = reader
            .decode()
            .map_err(|_| HttpError::bad("無法解碼 PNG 或影像超出尺寸限制"))?;
        let width = image.width() as usize;
        let height = image.height() as usize;
        if width * height > PIXEL_LIMIT {
            return Err(HttpError::bad("每張 PNG 最多可有 4194304 個像素"));
        }
        let mut shape = vec![height, width];
        let bytes = if rgb {
            shape.push(3);
            image.into_rgb8().into_raw()
        } else {
            image.into_luma8().into_raw()
        };
        Ok(Self { shape, bytes })
    }

    fn input(&self) -> Input<'_> {
        Input {
            shape: &self.shape,
            data: Pixels::U8(&self.bytes),
        }
    }
}

struct Decoded {
    target: Raster,
    refs: Vec<Raster>,
    masks: Vec<Raster>,
}

impl Decoded {
    fn from_prompt(prompt: &Prompt) -> Result<Self, HttpError> {
        let target = Raster::png(
            prompt
                .target
                .as_deref()
                .ok_or_else(|| HttpError::bad("缺少 target"))?,
            true,
        )?;
        let classes = prompt.ids.as_ref().map_or(1, |ids| {
            ids.iter()
                .flatten()
                .copied()
                .filter(|&id| id >= 0)
                .max()
                .map_or(0, |id| id + 1)
        }) as usize;
        if classes * target.shape[0] * target.shape[1] > PIXEL_LIMIT {
            return Err(HttpError::bad("輸出遮罩最多可有 4194304 個布林值"));
        }
        let mut refs = Vec::new();
        let mut masks = Vec::new();
        for (reference, mask) in prompt.refs.iter().zip(&prompt.masks) {
            let reference = Raster::png(reference, true)?;
            let mask = Raster::png(mask, false)?;
            if reference.shape[..2] != mask.shape {
                return Err(HttpError::bad("參考影像與遮罩解析度不符"));
            }
            refs.push(reference);
            masks.push(mask);
        }
        Ok(Self {
            target,
            refs,
            masks,
        })
    }
}

async fn infer(
    State(app): State<App>,
    form: Result<Multipart, MultipartRejection>,
) -> Result<Response, HttpError> {
    let form = form.map_err(|_| HttpError::bad("需使用 multipart/form-data 並指定 boundary"))?;
    let permit = app
        .admission
        .try_acquire_owned()
        .map_err(|_| HttpError(StatusCode::TOO_MANY_REQUESTS, "服務忙碌，請稍後重試".into()))?;
    let prompt = tokio::time::timeout(std::time::Duration::from_secs(15), parse(form))
        .await
        .map_err(|_| HttpError(StatusCode::REQUEST_TIMEOUT, "上傳 multipart 逾時".into()))??;
    tokio::task::spawn_blocking(move || {
        let _permit = permit;
        let mut backend = app.backend.lock().unwrap_or_else(|poisoned| {
            eprintln!("上一筆推論中斷，恢復 backend 鎖");
            app.backend.clear_poison();
            poisoned.into_inner()
        });
        let result = backend(prompt)?;
        Ok(Json(result).into_response())
    })
    .await
    .map_err(HttpError::internal)?
}

fn router(backend: Backend) -> Router {
    Router::new()
        .route("/healthz", get(|| async { Json(json!({"status": "ok"})) }))
        .route("/infer", post(infer))
        .fallback(|| async { HttpError(StatusCode::NOT_FOUND, "路由不存在".into()) })
        .method_not_allowed_fallback(|| async {
            HttpError(StatusCode::METHOD_NOT_ALLOWED, "不支援此 HTTP 方法".into())
        })
        .layer(DefaultBodyLimit::max(BODY_LIMIT))
        .with_state(App {
            backend: Arc::new(Mutex::new(backend)),
            admission: Arc::new(Semaphore::new(1)),
        })
}

fn loaded_model<'a, T>(
    models: &'a mut [((Mode, usize), T)],
    prompt: &Prompt,
) -> Result<&'a mut T, HttpError> {
    let key = (prompt.mode, prompt.refs.len());
    models
        .iter_mut()
        .find(|(config, _)| *config == key)
        .map(|(_, model)| model)
        .ok_or_else(|| HttpError::bad("服務未載入此模式與 prompt 數對應的模型"))
}

fn ort_thread_count(name: &str, value: Option<&str>) -> Result<Option<usize>, String> {
    value
        .map(|value| {
            value
                .parse::<i32>()
                .ok()
                .filter(|&threads| threads > 0)
                .map(|threads| threads as usize)
                .ok_or_else(|| format!("{name} 必須是 1 到 {} 的整數", i32::MAX))
        })
        .transpose()
}

fn ort_threads_from_env(name: &str) -> Result<Option<usize>, String> {
    match std::env::var(name) {
        Ok(value) => ort_thread_count(name, Some(&value)),
        Err(std::env::VarError::NotPresent) => ort_thread_count(name, None),
        Err(error) => Err(format!("{name}：{error}")),
    }
}

fn main() -> Result<(), Box<dyn Error + Send + Sync>> {
    let mut args = std::env::args().skip(1).peekable();
    let mut backend = None;
    loop {
        if args.next_if_eq("--tensorrt-context").is_some() {
            RuntimeEp::select(&mut backend, RuntimeEp::TensorRtContext)?;
        } else if args.next_if_eq("--ep").is_some() {
            RuntimeEp::select(&mut backend, RuntimeEp::parse_ep(args.next().as_deref())?)?;
        } else {
            break;
        }
    }
    let backend = backend.unwrap_or(RuntimeEp::Cuda);
    let usage = "用法：seggpt-http [--ep cpu|cuda | --tensorrt-context] MODEL_DIR [MODE N ...]";
    let directory = args.next().ok_or(usage)?;
    if matches!(directory.as_str(), "--help" | "-h") {
        println!("{usage}");
        return Ok(());
    }
    let mut configs = Vec::new();
    while let Some(kind) = args.next() {
        let kind = mode(&kind).map_err(|error| error.1)?;
        let count = args.next().ok_or(usage)?.parse::<usize>()?;
        if count == 0 || configs.contains(&(kind, count)) {
            return Err(usage.into());
        }
        configs.push((kind, count));
    }
    if configs.is_empty() {
        configs.push((Mode::Instance, 1));
    }
    backend.configure_process();
    tokio::runtime::Builder::new_multi_thread()
        .enable_all()
        .build()?
        .block_on(serve(backend, directory, configs))
}

fn startup_vram_warning(
    backend: RuntimeEp,
    configs: &[(Mode, usize)],
    probe: impl FnOnce() -> Result<u64, String>,
) -> Option<String> {
    if matches!(backend, RuntimeEp::Cpu) {
        return None;
    }
    let (known_mib, unknown) =
        configs
            .iter()
            .fold((0, 0), |(total, unknown), config| match (backend, config) {
                (RuntimeEp::Cuda, (Mode::Instance, 1)) => (total + 2753, unknown),
                (RuntimeEp::Cuda, (Mode::Instance, 2)) => (total + 4080, unknown),
                _ => (total, unknown + 1),
            });
    let free_mib = match probe() {
        Ok(free_mib) => free_mib,
        Err(error) => return Some(format!("無法檢查 GPU 0 可用 VRAM：{error}")),
    };
    if unknown > 0 {
        return Some(format!(
            "GPU 0 可用 VRAM 為 {free_mib} MiB，已知 CUDA arena 合計 {known_mib} MiB，缺少 {unknown} 個 session 的估計"
        ));
    }
    (free_mib < known_mib)
        .then(|| format!("GPU 0 可用 VRAM 為 {free_mib} MiB，低於 CUDA arena 估計 {known_mib} MiB"))
}

fn free_vram_mib() -> Result<u64, String> {
    let query = |program: &str| {
        let output = Command::new("timeout")
            .args([
                "--kill-after=1s",
                "2s",
                program,
                "--id=0",
                "--query-gpu=memory.free",
                "--format=csv,noheader,nounits",
            ])
            .output()
            .map_err(|error| error.to_string())?;
        if !output.status.success() {
            return Err(format!("{program}：{}", output.status));
        }
        String::from_utf8_lossy(&output.stdout)
            .trim()
            .parse::<u64>()
            .map_err(|error| format!("{program}：無法解析 VRAM 數值（{error}）"))
    };
    query("nvidia-smi").or_else(|primary_error| {
        query("/usr/lib/wsl/lib/nvidia-smi")
            .map_err(|wsl_error| format!("{primary_error}，{wsl_error}"))
    })
}

async fn serve(
    backend: RuntimeEp,
    directory: String,
    configs: Vec<(Mode, usize)>,
) -> Result<(), Box<dyn Error + Send + Sync>> {
    let intra_threads = ort_threads_from_env(ORT_INTRA_THREADS)?;
    let inter_threads = ort_threads_from_env(ORT_INTER_THREADS)?;
    if let Some(warning) = startup_vram_warning(backend, &configs, free_vram_mib) {
        eprintln!("警告：{warning}");
    }
    let prepare = move |kind, count| -> Result<SegGpt, Box<dyn Error + Send + Sync>> {
        let mut model = backend
            .model(&directory)
            .with_ort_threads(intra_threads, inter_threads);
        model.prepare(kind, count)?;
        Ok(model)
    };
    let mut models = Vec::new();
    for (kind, count) in configs {
        models.push(((kind, count), Some(prepare(kind, count)?)));
    }
    let app = router(Box::new(move |prompt| {
        let slot = loaded_model(&mut models, &prompt)?;
        let decoded = Decoded::from_prompt(&prompt)?;
        let refs: Vec<_> = decoded.refs.iter().map(Raster::input).collect();
        let masks: Vec<_> = decoded.masks.iter().map(Raster::input).collect();
        let ids = prompt
            .ids
            .as_ref()
            .map(|ids| ids.iter().map(Vec::as_slice).collect::<Vec<_>>());
        // 若推論 panic，session 會隨區域變數釋放，下次請求重新載入。
        let mut model = match slot.take() {
            Some(model) => model,
            None => prepare(prompt.mode, prompt.refs.len()).map_err(HttpError::internal)?,
        };
        let result = model
            .infer(
                decoded.target.input(),
                &refs,
                &masks,
                prompt.mode,
                ids.as_deref(),
            )
            .map_err(HttpError::internal);
        *slot = Some(model);
        result
    }));
    let bind = std::env::var("SEGGPT_HTTP_BIND").unwrap_or_else(|_| "0.0.0.0:8888".into());
    let listener = TcpListener::bind(bind).await?;
    eprintln!("HTTP 服務監聽 {}", listener.local_addr()?);
    axum::serve(listener, app).await?;
    Ok(())
}

#[cfg(test)]
#[path = "seggpt-http/tests.rs"]
mod tests;
