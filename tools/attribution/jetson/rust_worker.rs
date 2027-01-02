//! Jetson 的 Rust＋ORT 量測程序，沿用批次推論的輸入與前後處理。

use super::*;
use std::io::{self, Write};
use std::time::{Duration, SystemTime, UNIX_EPOCH};

#[path = "counts.rs"]
mod counts;
#[path = "telemetry.rs"]
mod telemetry;

fn event(name: &str, mut fields: Value) -> Result<()> {
    if matches!(name, "ready" | "done") {
        for line in fs::read_to_string("/proc/self/status")?.lines() {
            if let Some((key @ ("VmRSS" | "VmHWM"), value)) = line.split_once(':') {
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

fn expect_smaps_token(mut input: impl io::BufRead, expected: &str) -> io::Result<()> {
    let mut line = String::new();
    input.read_line(&mut line)?;
    if line.trim() != expected {
        return Err(io::Error::new(
            io::ErrorKind::InvalidData,
            format!("RSS 取樣器未送出 {expected}"),
        ));
    }
    Ok(())
}

fn smaps_wait(expected: &str) -> io::Result<()> {
    if std::env::var_os("I46_SMAPS").as_deref() == Some(std::ffi::OsStr::new("1")) {
        expect_smaps_token(io::stdin().lock(), expected)?;
    }
    Ok(())
}

pub(super) fn run(args: Vec<String>) -> Result<()> {
    let [provider, prompts, mode, model] = args.as_slice() else {
        return Err("用法：--i35-worker EP N MODE MODEL".into());
    };
    let ms = prewarm_ms(&std::env::var("I35_CPU_PREWARM_MS").unwrap_or_else(|_| "0".into()))?;
    let n: usize = prompts.parse()?;
    if !PROMPT_COUNTS.contains(&n) {
        return Err("N 必須為 1、2、4 或 8".into());
    }
    let (warmup, count, duration) = counts::counts(mode).ok_or("不支援的量測模式")?;
    let data = PathBuf::from(std::env::var("SEGGPT_TESTSET")?);
    let cases: Vec<Value> = serde_json::from_reader(File::open(data.join("cases.json"))?)?;
    let first = cases.first().ok_or("測試集沒有案例")?;
    let reference = first["refs"].get(0).ok_or("案例沒有 prompt")?;
    let case = Case::load(
        &data,
        &json!({"id": "sweep", "target": first["target"], "refs": vec![reference; n]}),
    )?;

    // 與 Python worker 共用 SEGGPT_N8_ARENA_BYTES（cuda_provider 讀取）；舊名稱只有一端讀過，直接拒絕。
    if std::env::var_os("I35_N8_ARENA_BYTES").is_some() {
        return Err("I35_N8_ARENA_BYTES 已改名為 SEGGPT_N8_ARENA_BYTES，兩端共用".into());
    }
    let binding_enabled = telemetry::iobinding(std::env::var("I35_IOBINDING").ok().as_deref())?;
    let environment = ort::init().build()?;
    let cuda = cuda_provider(false, n);
    let mut providers = vec![cuda.build().error_on_failure()];
    match provider.as_str() {
        "cuda" => {}
        "tensorrt" => providers.insert(
            0,
            ep::TensorRT::default()
                .with_fp16(false)
                .build()
                .error_on_failure(),
        ),
        _ => return Err("不支援的執行提供者".into()),
    }
    let mut builder = Session::builder(&environment)?
        .with_config_entry("session.disable_cpu_ep_fallback", "1")
        .map_err(|error| error.to_string())?
        .with_execution_providers(providers)
        .map_err(|error| error.to_string())?;
    let profile = std::env::var_os("I35_PROFILE");
    if let Some(prefix) = &profile {
        builder = builder
            .with_profiling(PathBuf::from(prefix))
            .map_err(|error| error.to_string())?;
    }
    let mut session = builder.commit_from_file(model)?;
    MemoryExperiment::Trim.after_load()?;
    let affinity: Vec<usize> = {
        // SAFETY: cpu_set_t 以零初始化，sched_getaffinity 只寫入這個結構。
        let mut set: libc::cpu_set_t = unsafe { std::mem::zeroed() };
        let size = std::mem::size_of::<libc::cpu_set_t>();
        if unsafe { libc::sched_getaffinity(0, size, &mut set) } == 0 {
            (0..libc::CPU_SETSIZE as usize)
                .filter(|&cpu| unsafe { libc::CPU_ISSET(cpu, &set) })
                .collect()
        } else {
            Vec::new()
        }
    };
    let mut controls = json!({"iobinding": binding_enabled});
    if ms != 0 {
        controls["cpu_prewarm_ms"] = json!(ms);
    }
    event(
        "ready",
        json!({
            "pid": std::process::id(),
            "ort_build_info": ort::info(),
            "rustc": option_env!("SEGGPT_RUSTC_VERSION").unwrap_or("unrecorded"),
            "affinity": affinity,
            "controls": controls,
        }),
    )?;

    smaps_wait("RUN")?;
    let shape = [n, 3, SIDE * 2, SIDE];
    let mut last_mask = Vec::new();
    let mut infer = || -> Result<Value> {
        let initial = prewarm(ms);
        let before = telemetry::current_cpu_state();
        let start = Instant::now();
        let prepared = Prepared::new(&case);
        let images = TensorRef::from_array_view((shape, prepared.images.as_slice()))?;
        let masks = TensorRef::from_array_view((shape, prepared.labels.as_slice()))?;
        let mut binding = if binding_enabled {
            // IOBinding：輸入綁定算前處理，session 只含 ORT 執行，與 Python IOBinding 相同邊界。
            let mut binding = session.create_binding()?;
            binding.bind_input("images", &images)?;
            binding.bind_input("masks", &masks)?;
            binding.bind_output_to_device("pred", &ort::memory::MemoryInfo::default())?;
            Some(binding)
        } else {
            None
        };
        let prepared_at = Instant::now();
        // 讀頻率放在兩個計時窗之間，不計入任何階段。
        let after = telemetry::current_cpu_state();
        let run = Instant::now();
        let outputs = match binding.as_mut() {
            Some(binding) => session.run_binding(binding)?,
            None => session.run(ort::inputs!["images" => images, "masks" => masks])?,
        };
        let post = Instant::now();
        let (pred_shape, pred) = outputs["pred"].try_extract_tensor::<f32>()?;
        if pred_shape[..] != [1, 3, SIDE as i64, SIDE as i64] {
            return Err(format!("pred 尺寸異常：{pred_shape:?}").into());
        }
        last_mask = postprocess(
            pred,
            SIDE,
            SIDE,
            case.target.width() as usize,
            case.target.height() as usize,
        );
        let done = Instant::now();
        let mut row = json!({
            "pre_cpu": before["cpu"], "pre_cpu_khz": before["cpu_khz"], "pre_emc_hz": before["emc_hz"],
            "post_cpu": after["cpu"], "post_cpu_khz": after["cpu_khz"], "post_emc_hz": after["emc_hz"],
            "preprocess_ms": (prepared_at - start).as_secs_f64() * 1000.0,
            "session_ms": (post - run).as_secs_f64() * 1000.0,
            "postprocess_ms": (done - post).as_secs_f64() * 1000.0,
        });
        if let Some(state) = initial {
            row["prewarm_cpu"] = state["cpu"].clone();
            row["prewarm_cpu_khz"] = state["cpu_khz"].clone();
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
    smaps_wait("EXIT")?;
    if let Some(output) = std::env::var_os("I35_MASK") {
        fs::write(output, &last_mask)?;
    }
    if profile.is_some() {
        session.end_profiling()?;
    }
    Ok(())
}

fn prewarm_ms(raw: &str) -> Result<u32> {
    if !raw.bytes().all(|b| b.is_ascii_digit()) {
        return Err("I35_CPU_PREWARM_MS 須為非負整數".into());
    }
    Ok(raw.parse()?)
}

fn prewarm(ms: u32) -> Option<Value> {
    if ms == 0 {
        return None;
    }
    let state = telemetry::current_cpu_state();
    let duration = Duration::from_millis(ms.into());
    let start = Instant::now();
    while start.elapsed() < duration {
        std::hint::spin_loop();
    }
    Some(state)
}

#[test]
fn prewarm_validates_milliseconds() {
    assert_eq!(prewarm_ms("0").unwrap(), 0);
    assert_eq!(prewarm_ms("50").unwrap(), 50);
    for invalid in ["-1", "+1", " ", "", "1.5", "4294967296"] {
        assert!(prewarm_ms(invalid).is_err());
    }
}

#[test]
fn prewarm_records_cpu_before_spin() {
    assert!(prewarm(0).is_none());
    let start = Instant::now();
    let state = prewarm(1).expect("缺少忙等前的 CPU 狀態");
    assert!(start.elapsed() >= Duration::from_millis(1));
    assert!(state.get("cpu").is_some());
    assert!(state.get("cpu_khz").is_some());
}

#[cfg(test)]
mod tests {
    use super::expect_smaps_token;

    #[test]
    fn smaps_rejects_eof() {
        assert!(expect_smaps_token(&b""[..], "RUN").is_err());
    }

    #[test]
    fn smaps_requires_ordered_commands() {
        let mut input = &b"RUN\nEXIT\n"[..];
        expect_smaps_token(&mut input, "RUN").unwrap();
        expect_smaps_token(&mut input, "EXIT").unwrap();
        assert!(input.is_empty());
        assert!(expect_smaps_token(&b"EXIT\n"[..], "RUN").is_err());
    }
}
