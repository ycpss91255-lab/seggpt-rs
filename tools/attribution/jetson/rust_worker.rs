//! Jetson 的 Rust＋ORT 量測程序，沿用批次推論的輸入與前後處理。

use super::*;
use std::io::{self, Write};
use std::time::{Duration, SystemTime, UNIX_EPOCH};

#[path = "counts.rs"]
mod counts;
#[path = "effective.rs"]
mod effective;
#[path = "../dgx/fast.rs"]
mod fast;

fn event(name: &str, mut fields: Value) -> Result<()> {
    if matches!(name, "stage" | "ready" | "done") {
        for line in fs::read_to_string("/proc/self/status")?.lines() {
            if let Some((key @ ("VmHWM" | "VmRSS" | "RssAnon" | "RssFile"), value)) =
                line.split_once(':')
            {
                let kib = value
                    .split_whitespace()
                    .next()
                    .ok_or("RSS 缺值")?
                    .parse::<u64>()?;
                fields[key] = json!(kib);
            }
        }
    }
    fields["event"] = json!(name);
    fields["time"] = json!(SystemTime::now().duration_since(UNIX_EPOCH)?.as_secs_f64());
    let mut output = io::stdout().lock();
    writeln!(output, "I35 {fields}")?;
    output.flush()?;
    Ok(())
}

fn stage(name: &str) -> Result<()> {
    event("stage", json!({ "name": name }))
}

fn minor_faults() -> i64 {
    // 結構由核心填寫，RUSAGE_SELF 對目前程序永遠有效。
    unsafe {
        let mut usage = std::mem::zeroed::<libc::rusage>();
        libc::getrusage(libc::RUSAGE_SELF, &mut usage);
        usage.ru_minflt
    }
}

pub(super) fn run(args: Vec<String>) -> Result<()> {
    if let [flag, path] = args.as_slice() {
        if flag == "--png" {
            println!("{}", json!(decode_png(&fs::read(path)?)?));
            return Ok(());
        }
    }
    let [provider, prompts, mode, model] = args.as_slice() else {
        return Err("用法：--i35-worker EP N MODE MODEL".into());
    };
    let n: usize = prompts.parse()?;
    if !PROMPT_COUNTS.contains(&n) {
        return Err("N 必須為 1、2、4 或 8".into());
    }
    let (warmup, count, duration) = counts::counts(mode).ok_or("不支援的量測模式")?;
    // 依序記錄各載入步驟的完成時間與記憶體，供冷啟動與 RSS 拆解。
    stage("process")?;
    let data = PathBuf::from(std::env::var("SEGGPT_TESTSET")?);
    let cases: Vec<Value> = serde_json::from_reader(File::open(data.join("cases.json"))?)?;
    let first = cases.first().ok_or("測試集沒有案例")?;
    let reference = first["refs"].get(0).ok_or("案例沒有 prompt")?;
    let case = Case::load(
        &data,
        &json!({"id": "sweep", "target": first["target"], "refs": vec![reference; n]}),
    )?;

    stage("decode")?;
    let audit = std::env::var_os("I48_AUDIT").is_some();
    if audit {
        effective::install()?;
    }
    let environment = ort::init().build()?;
    stage("onnxruntime")?;
    let execution = counts::execution(provider).ok_or("不支援的執行提供者")?;
    let mut cuda = cuda_provider(execution.tf32, n);
    if n == 8 {
        if let Some(limit) = std::env::var_os("I35_N8_ARENA_BYTES") {
            let bytes = limit
                .to_str()
                .ok_or("N=8 CUDA arena 上限不是有效文字")?
                .parse()?;
            if bytes == 0 {
                return Err("N=8 CUDA arena 上限必須大於零".into());
            }
            cuda = cuda.with_memory_limit(bytes);
        }
    }
    let mut providers = Vec::new();
    if execution.tensorrt {
        providers.push(
            ep::TensorRT::default()
                .with_fp16(false)
                .build()
                .error_on_failure(),
        );
    }
    let mut builder = Session::builder(&environment)?;
    if execution.gpu {
        providers.push(cuda.build().error_on_failure());
        builder = builder
            .with_config_entry("session.disable_cpu_ep_fallback", "1")
            .map_err(|error| error.to_string())?;
    }
    builder = builder
        .with_execution_providers(providers)
        .map_err(|error| error.to_string())?;
    if let Some(threads) = counts::threads(std::env::var("I48_THREADS").ok().as_deref())? {
        builder = builder
            .with_intra_threads(threads)
            .map_err(|error| error.to_string())?;
    }
    if audit {
        builder = builder
            .with_log_level(ort::logging::LogLevel::Info)
            .map_err(|error| error.to_string())?;
    }
    let profile = std::env::var_os("I35_PROFILE");
    if let Some(prefix) = &profile {
        builder = builder
            .with_profiling(PathBuf::from(prefix))
            .map_err(|error| error.to_string())?;
    }
    let mut session = builder.commit_from_file(model)?;
    stage("session")?;
    let pre = std::env::var("I48_PREPROCESS").as_deref() == Ok("preallocated");
    let post_fast = std::env::var("I48_POSTPROCESS").as_deref() == Ok("fast");
    let prepare = if pre { fast::prepare } else { Prepared::new };
    let width = case.target.width() as usize;
    let height = case.target.height() as usize;
    let finish = |pred: &[f32]| {
        if post_fast {
            fast::finish(pred, width, height)
        } else {
            postprocess(pred, SIDE, SIDE, width, height)
        }
    };
    if pre || post_fast {
        let baseline = Prepared::new(&case);
        if pre && !fast::identical(&baseline, &prepare(&case)) {
            return Err("前處理與基準不符".into());
        }
        if post_fast {
            // 用實際影像的正規化通道驗證，避免提前執行 session。
            let pred: Vec<_> = baseline
                .images
                .chunks_exact(2 * SIDE * SIDE)
                .take(3)
                .flat_map(|pair| &pair[SIDE * SIDE..])
                .copied()
                .collect();
            if finish(&pred) != postprocess(&pred, SIDE, SIDE, width, height) {
                return Err("後處理與基準不符".into());
            }
        }
    }
    MemoryExperiment::Trim.after_load()?;
    let mut ready = json!({"pid": std::process::id()});
    if audit {
        ready["provider_options"] = effective::provider_options();
        ready["build_info"] = json!(effective::build_info());
    }
    event("ready", ready)?;

    let shape = [n, 3, SIDE * 2, SIDE];
    let mut last_mask = Vec::new();
    let mut last_prediction = Vec::new();
    let keep_prediction = std::env::var_os("I35_MASK").is_some();
    let count_faults = std::env::var_os("I48_FAULTS").is_some();
    let faults = || if count_faults { minor_faults() } else { 0 };
    let mut infer = || -> Result<Value> {
        // 前次遮罩在計時前釋放，與 Python 的邊界相同。
        drop(std::mem::take(&mut last_mask));
        let fault_start = faults();
        let start = Instant::now();
        let prepared = prepare(&case);
        let images = TensorRef::from_array_view((shape, prepared.images.as_slice()))?;
        let masks = TensorRef::from_array_view((shape, prepared.labels.as_slice()))?;
        let fault_run = faults();
        let run = Instant::now();
        let outputs = session.run(ort::inputs!["images" => images, "masks" => masks])?;
        let (pred_shape, pred) = outputs["pred"].try_extract_tensor::<f32>()?;
        if pred_shape[..] != [1, 3, SIDE as i64, SIDE as i64] {
            return Err(format!("pred 尺寸異常：{pred_shape:?}").into());
        }
        let fault_post = faults();
        let post = Instant::now();
        last_mask = finish(pred);
        let done = Instant::now();
        let fault_done = faults();
        if keep_prediction {
            last_prediction = pred.iter().flat_map(|value| value.to_le_bytes()).collect();
        }
        let mut row = json!({
            "preprocess_ms": (run - start).as_secs_f64() * 1000.0,
            "session_ms": (post - run).as_secs_f64() * 1000.0,
            "postprocess_ms": (done - post).as_secs_f64() * 1000.0,
        });
        if count_faults {
            row["minor_faults"] = json!([
                fault_run - fault_start,
                fault_post - fault_run,
                fault_done - fault_post
            ]);
        }
        Ok(row)
    };
    for _ in 0..warmup {
        infer()?;
    }
    event("begin", json!({}))?;
    let deadline = Instant::now() + Duration::from_secs(duration);
    let mut index = 0;
    while index < count || Instant::now() < deadline {
        event("sample", infer()?)?;
        index += 1;
    }
    event("done", json!({}))?;
    if let Some(output) = std::env::var_os("I35_MASK") {
        let output = PathBuf::from(output);
        fs::write(output.with_extension("f32"), &last_prediction)?;
        fs::write(output, &last_mask)?;
    }
    if profile.is_some() {
        session.end_profiling()?;
    }
    Ok(())
}

fn decode_png(data: &[u8]) -> Result<Vec<f64>> {
    let mut times = Vec::with_capacity(31);
    for _ in 0..31 {
        let start = Instant::now();
        let rgb = image::load_from_memory_with_format(data, image::ImageFormat::Png)?.into_rgb8();
        times.push(start.elapsed().as_secs_f64() * 1000.0);
        drop(rgb);
    }
    Ok(times)
}

#[cfg(test)]
mod png_tests {
    use super::*;

    #[test]
    fn decodes_png_thirty_one_times() {
        let mut data = io::Cursor::new(Vec::new());
        RgbImage::new(7, 3)
            .write_to(&mut data, image::ImageFormat::Png)
            .unwrap();
        assert_eq!(decode_png(data.get_ref()).unwrap().len(), 31);
        assert!(decode_png(b"").is_err());
    }
}
