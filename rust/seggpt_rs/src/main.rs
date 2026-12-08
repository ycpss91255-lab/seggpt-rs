use image::{GrayImage, RgbImage};
use ort::{ep, session::Session, value::TensorRef};
use seggpt_rs::{
    cuda_provider, normalize_pairs, postprocess, resize_linear, resize_mask, MemoryExperiment,
};
use serde_json::{json, Value};
use std::error::Error;
use std::fs::{self, File};
use std::io::{BufWriter, Write};
use std::path::{Path, PathBuf};
use std::time::Instant;

type Result<T> = std::result::Result<T, Box<dyn Error>>;
#[cfg(feature = "jetson")]
#[path = "../../../tools/attribution/jetson/rust_worker.rs"]
mod jetson_worker;

const SIDE: usize = 448;
const PROMPT_COUNTS: [usize; 4] = [1, 2, 4, 8];

struct Case {
    id: String,
    target: RgbImage,
    refs: Vec<(RgbImage, GrayImage)>,
}

fn field<'a>(value: &'a Value, key: &str) -> Result<&'a str> {
    value[key]
        .as_str()
        .ok_or_else(|| format!("{key} 必須是字串").into())
}

impl Case {
    fn load(data: &Path, value: &Value) -> Result<Self> {
        let target = image::open(data.join(field(value, "target")?))?.into_rgb8();
        let refs = value["refs"]
            .as_array()
            .ok_or("refs 必須是陣列")?
            .iter()
            .map(|reference| {
                let rgb = image::open(data.join(field(reference, "image")?))?.into_rgb8();
                let mask = image::open(data.join(field(reference, "mask")?))?.into_luma8();
                Ok((rgb, mask))
            })
            .collect::<Result<_>>()?;
        Ok(Self {
            id: field(value, "id")?.into(),
            target,
            refs,
        })
    }
}

struct Prepared {
    target: Vec<u8>,
    refs: Vec<Vec<u8>>,
    masks: Vec<Vec<u8>>,
    images: Vec<f32>,
    labels: Vec<f32>,
}

impl Prepared {
    fn new(case: &Case) -> Self {
        let resize_rgb = |rgb: &RgbImage| {
            resize_linear(
                rgb.as_raw(),
                rgb.width() as usize,
                rgb.height() as usize,
                SIDE,
                SIDE,
            )
        };
        let target = resize_rgb(&case.target);
        let (refs, masks): (Vec<_>, Vec<_>) = case
            .refs
            .iter()
            .map(|(rgb, mask)| {
                let mask = resize_mask(
                    mask.as_raw(),
                    mask.width() as usize,
                    mask.height() as usize,
                    SIDE,
                    SIDE,
                );
                (resize_rgb(rgb), mask)
            })
            .unzip();
        let (images, labels) = normalize_pairs(&target, &refs, &masks);
        Self {
            target,
            refs,
            masks,
            images,
            labels,
        }
    }

    fn dump(&self, out: &Path) -> Result<()> {
        fs::create_dir_all(out)?;
        fs::write(out.join("target.rgb"), &self.target)?;
        for (i, (reference, mask)) in self.refs.iter().zip(&self.masks).enumerate() {
            fs::write(out.join(format!("ref-{i}.rgb")), reference)?;
            fs::write(out.join(format!("mask-{i}.u8")), mask)?;
        }
        write_f32(&out.join("images.f32"), &self.images)?;
        write_f32(&out.join("masks.f32"), &self.labels)?;
        Ok(())
    }
}

fn write_f32(path: &Path, values: &[f32]) -> Result<()> {
    let mut file = BufWriter::new(File::create(path)?);
    for value in values {
        file.write_all(&value.to_le_bytes())?;
    }
    file.flush()?;
    Ok(())
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
enum Provider {
    Cpu,
    Cuda,
    CudaTf32,
    TensorRt,
    TensorRtOnly,
    TensorRtFp16,
    TensorRtLayerNorm,
    TensorRtMixed,
}

impl Provider {
    fn uses_cuda_fallback(self) -> bool {
        self != Self::TensorRtOnly
    }
}

fn parse_ep(name: &str) -> Result<Provider> {
    match name {
        "cpu" => Ok(Provider::Cpu),
        "cuda" => Ok(Provider::Cuda),
        "cuda-tf32" => Ok(Provider::CudaTf32),
        "tensorrt" => Ok(Provider::TensorRt),
        "tensorrt-only" => Ok(Provider::TensorRtOnly),
        "tensorrt-fp16" => Ok(Provider::TensorRtFp16),
        "tensorrt-fp16-layernorm" => Ok(Provider::TensorRtLayerNorm),
        "tensorrt-mixed" => Ok(Provider::TensorRtMixed),
        _ => Err(format!("不支援的執行提供者 {name}").into()),
    }
}

fn tensorrt_provider(
    provider: &str,
    n: usize,
    detailed_log: bool,
    profile: Option<&str>,
) -> Result<(&'static str, ep::TensorRT)> {
    let layernorm = provider == "tensorrt-fp16-layernorm";
    let fp16 = layernorm || provider == "tensorrt-fp16";
    let cache = match provider {
        "tensorrt-fp16-layernorm" => "/ws/.cache/trt-fp16-layernorm-fp32",
        "tensorrt-fp16" => "/ws/.cache/trt-fp16",
        "tensorrt-mixed" => "/ws/.cache/trt-fp16-mixed",
        _ => "/ws/.cache/trt",
    };
    let options = ep::TensorRT::default()
        .with_fp16(fp16)
        .with_detailed_build_log(detailed_log)
        .with_engine_cache(true)
        .with_engine_cache_path(cache)
        .with_engine_cache_prefix(format!("seggpt_n{n}"));
    let options = if cfg!(feature = "jetson") && matches!(provider, "tensorrt" | "tensorrt-only") {
        match profile {
            Some("default") => options,
            None | Some("level0") => options
                .with_builder_optimization_level(0)
                .with_max_workspace_size(2 * 1024 * 1024 * 1024),
            Some("level3") => options
                .with_builder_optimization_level(3)
                .with_max_workspace_size(2 * 1024 * 1024 * 1024),
            Some(other) => return Err(format!("未知的 SEGGPT_JETSON_TRT_PROFILE：{other}").into()),
        }
    } else {
        options
    };
    let options = if layernorm {
        options.with_layer_norm_fp32_fallback(true)
    } else {
        options
    };
    Ok((cache, options))
}

fn resolve_model_path(kind: Provider, directory: Option<&Path>, n: usize) -> Result<PathBuf> {
    if kind == Provider::TensorRtMixed && directory.is_none() {
        return Err("tensorrt-mixed 需要 --model-dir".into());
    }
    Ok(directory
        .unwrap_or_else(|| Path::new("/ws/output/onnx"))
        .join(format!("seggpt_n{n}.onnx")))
}

fn create_session(
    environment: &ort::environment::Environment,
    provider: &str,
    n: usize,
    profile: Option<&Path>,
    model_dir: Option<&Path>,
    engine_cache: Option<&Path>,
) -> Result<Session> {
    let kind = parse_ep(provider)?;
    let providers = if kind == Provider::Cpu {
        Vec::new()
    } else if !matches!(kind, Provider::Cuda | Provider::CudaTf32) {
        let jetson_profile = std::env::var("SEGGPT_JETSON_TRT_PROFILE").ok();
        let (cache, options) =
            tensorrt_provider(provider, n, profile.is_some(), jetson_profile.as_deref())?;
        let cache = engine_cache.unwrap_or_else(|| Path::new(cache));
        fs::create_dir_all(cache)?;
        let options = options.with_engine_cache_path(cache.to_string_lossy());
        let mut providers = vec![options.build().error_on_failure()];
        if kind.uses_cuda_fallback() {
            providers.push(
                ep::CUDA::default()
                    .with_tf32(false)
                    .build()
                    .error_on_failure(),
            );
        }
        providers
    } else {
        vec![cuda_provider(provider == "cuda-tf32", n)
            .build()
            .error_on_failure()]
    };
    let path = resolve_model_path(kind, model_dir, n)?;
    let mut builder = Session::builder(environment)?;
    if kind != Provider::Cpu {
        builder = builder
            .with_config_entry("session.disable_cpu_ep_fallback", "1")
            .map_err(|error| error.to_string())?;
    }
    if let Some(profile) = profile {
        let mut prefix = profile.as_os_str().to_os_string();
        prefix.push(format!("-n{n}"));
        builder = builder
            .with_profiling(PathBuf::from(prefix))
            .map_err(|error| error.to_string())?
            .with_log_level(ort::logging::LogLevel::Info)
            .map_err(|error| error.to_string())?;
    }
    let memory = MemoryExperiment::from_env()?;
    let session = memory
        .configure(builder)?
        .with_execution_providers(providers)
        .map_err(|error| format!("{provider} N={n}: {error}"))?
        .commit_from_file(path)
        .map_err(|error| format!("{provider} N={n}: {error}"))?;
    memory.after_load()?;
    Ok(session)
}

fn run_case(session: &mut Session, case: &Case, out: &Path, dump: bool) -> Result<()> {
    const WARMUP: usize = 3;
    const SAMPLES: usize = 10;
    let shape = [case.refs.len(), 3, 2 * SIDE, SIDE];
    let mut session_ms = Vec::with_capacity(SAMPLES);
    let mut end_to_end_ms = Vec::with_capacity(SAMPLES);
    let (width, height) = case.target.dimensions();
    println!("執行 {}", case.id);
    for iteration in 0..WARMUP + SAMPLES {
        let start = Instant::now();
        let prepared = Prepared::new(case);
        let images = TensorRef::from_array_view((shape, prepared.images.as_slice()))?;
        let masks = TensorRef::from_array_view((shape, prepared.labels.as_slice()))?;
        let run = Instant::now();
        let outputs = session.run(ort::inputs!["images" => images, "masks" => masks])?;
        let elapsed = run.elapsed().as_secs_f64() * 1000.0;
        let (pred_shape, pred) = outputs["pred"].try_extract_tensor::<f32>()?;
        if pred_shape[..] != [1, 3, SIDE as i64, SIDE as i64] {
            return Err(format!("pred 尺寸異常：{pred_shape:?}").into());
        }
        let mask = postprocess(pred, SIDE, SIDE, width as usize, height as usize);
        if iteration >= WARMUP {
            session_ms.push(elapsed);
            end_to_end_ms.push(start.elapsed().as_secs_f64() * 1000.0);
        }
        if iteration + 1 == WARMUP + SAMPLES {
            fs::create_dir_all(out)?;
            image::save_buffer(
                out.join("mask.png"),
                &mask,
                width,
                height,
                image::ColorType::L8,
            )?;
            write_f32(&out.join("pred.f32"), pred)?;
            if dump {
                prepared.dump(out)?;
            }
            serde_json::to_writer_pretty(
                File::create(out.join("latency.json"))?,
                &json!({"session_ms": session_ms, "end_to_end_ms": end_to_end_ms}),
            )?;
        }
    }
    Ok(())
}

fn main() -> Result<()> {
    let mut args = std::env::args().skip(1).peekable();
    #[cfg(feature = "jetson")]
    if args.peek().is_some_and(|arg| arg == "--i35-worker") {
        args.next();
        return jetson_worker::run(args.collect());
    }
    let mut dump = false;
    let mut out = None;
    let mut provider = None;
    let mut case_id = None;
    let mut prompt_count = None;
    let mut sweep = false;
    let mut model_dir = None;
    let mut engine_cache = None;
    while let Some(arg) = args.next() {
        match arg.as_str() {
            "--dump-preproc" => dump = true,
            "--output" => out = Some(PathBuf::from(args.next().ok_or("--output 需要路徑")?)),
            "--ep" => provider = Some(args.next().ok_or("--ep 需要執行提供者")?),
            "--model-dir" => {
                model_dir = Some(PathBuf::from(args.next().ok_or("--model-dir 需要路徑")?))
            }
            "--engine-cache" => {
                engine_cache = Some(PathBuf::from(args.next().ok_or("--engine-cache 需要路徑")?))
            }
            "--case" => case_id = Some(args.next().ok_or("--case 需要案例 ID")?),
            "--n" => {
                let n = args.next().ok_or("--n 需要 prompt 數量")?.parse()?;
                if !PROMPT_COUNTS.contains(&n) {
                    return Err("--n 必須為 1、2、4 或 8".into());
                }
                prompt_count = Some(n);
            }
            "--sweep" => sweep = true,
            _ => return Err(format!("不支援的參數 {arg}").into()),
        }
    }
    match provider.as_deref().map(parse_ep).transpose()? {
        Some(Provider::Cpu | Provider::Cuda | Provider::CudaTf32) => {}
        Some(kind) => {
            resolve_model_path(kind, model_dir.as_deref(), 1)?;
            std::env::set_var("NVIDIA_TF32_OVERRIDE", "0");
        }
        None if dump => {}
        None => return Err("請指定 --ep 或使用 --dump-preproc".into()),
    }
    let out = out.unwrap_or_else(|| {
        PathBuf::from(format!(
            "/ws/output/rust-{}",
            provider.as_deref().unwrap_or("preproc")
        ))
    });
    let testset = std::env::var_os("SEGGPT_TESTSET");
    let data = testset
        .as_deref()
        .map(Path::new)
        .unwrap_or_else(|| Path::new("/ws/data/testset"));
    let mut cases: Vec<Value> = serde_json::from_reader(File::open(data.join("cases.json"))?)?;
    if let Some(id) = case_id {
        cases.retain(|case| case["id"] == id);
    }
    if cases.is_empty() {
        return Err("找不到測試案例".into());
    }
    if sweep {
        let first = &cases[0];
        let reference = first["refs"].get(0).ok_or("延遲 sweep 需要一組 prompt")?;
        cases = PROMPT_COUNTS
            .map(|n| {
                json!({
                    "id": format!("sweep-n{n}"),
                    "target": first["target"],
                    "refs": vec![reference; n],
                })
            })
            .into();
    }
    if let Some(n) = prompt_count {
        cases.retain(|case| case["refs"].as_array().is_some_and(|refs| refs.len() == n));
        if cases.is_empty() {
            return Err(format!("找不到 N={n} 的案例").into());
        }
    }

    if let Some(provider) = provider {
        let environment = ort::init().build()?;
        let profile = std::env::var_os("SEGGPT_ORT_PROFILE_PREFIX").map(PathBuf::from);
        for n in PROMPT_COUNTS {
            let mut group = cases
                .iter()
                .filter(|case| case["refs"].as_array().is_some_and(|refs| refs.len() == n))
                .peekable();
            if group.peek().is_none() {
                continue;
            }
            let mut session = create_session(
                &environment,
                &provider,
                n,
                profile.as_deref(),
                model_dir.as_deref(),
                engine_cache.as_deref(),
            )?;
            for value in group {
                let case = Case::load(data, value)?;
                run_case(&mut session, &case, &out.join(&case.id), dump)?;
            }
            if profile.is_some() {
                println!("ORT profile {}", session.end_profiling()?);
            }
        }
    } else {
        for value in &cases {
            let case = Case::load(data, value)?;
            Prepared::new(&case).dump(&out.join(&case.id))?;
        }
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::{cuda_provider, tensorrt_provider};

    #[test]
    fn tensorrt_fp16_sets_provider_option_and_uses_separate_engine_cache() {
        let (fp32_cache, fp32) = tensorrt_provider("tensorrt", 1, false, None).unwrap();
        let (fp16_cache, fp16) = tensorrt_provider("tensorrt-fp16", 1, false, None).unwrap();
        let fp32 = format!("{fp32:?}");
        let fp16 = format!("{fp16:?}");
        assert!(fp32.contains(r#""trt_fp16_enable": "false""#), "{fp32}");
        assert!(fp16.contains(r#""trt_fp16_enable": "true""#), "{fp16}");
        assert_eq!(fp32_cache, "/ws/.cache/trt");
        assert_eq!(fp16_cache, "/ws/.cache/trt-fp16");
        assert!(fp32.contains(&format!(r#""trt_engine_cache_path": "{fp32_cache}""#)));
        assert!(fp16.contains(&format!(r#""trt_engine_cache_path": "{fp16_cache}""#)));
    }

    #[test]
    fn jetson_tensorrt_bounds_the_fp32_engine_builder() {
        let (_, options) = tensorrt_provider("tensorrt", 1, false, None).unwrap();
        let options = format!("{options:?}");
        if cfg!(feature = "jetson") {
            assert!(
                options.contains(r#""trt_builder_optimization_level": "0""#),
                "{options}"
            );
            assert!(
                options.contains(r#""trt_max_workspace_size": "2147483648""#),
                "{options}"
            );
        } else {
            assert!(!options.contains("trt_builder_optimization_level"));
            assert!(!options.contains("trt_max_workspace_size"));
        }
    }

    #[cfg(feature = "jetson")]
    #[test]
    fn selects_experimental_tensorrt_profiles() {
        let default = format!(
            "{:?}",
            tensorrt_provider("tensorrt", 1, false, Some("default"))
                .unwrap()
                .1
        );
        assert!(!default.contains("trt_builder_optimization_level"));
        assert!(!default.contains("trt_max_workspace_size"));

        let level3 = format!(
            "{:?}",
            tensorrt_provider("tensorrt", 1, false, Some("level3"))
                .unwrap()
                .1
        );
        assert!(level3.contains(r#""trt_builder_optimization_level": "3""#));
        assert!(level3.contains(r#""trt_max_workspace_size": "2147483648""#));
        assert!(tensorrt_provider("tensorrt", 1, false, Some("bogus")).is_err());
    }

    #[test]
    fn large_cuda_graphs_use_memory_bounded_allocator_options() {
        let small = format!("{:?}", cuda_provider(false, 2));
        assert!(small.contains("use_tf32"));
        assert!(!small.contains("arena_extend_strategy"));

        let four = format!("{:?}", cuda_provider(true, 4));
        assert!(four.contains("kSameAsRequested"));
        assert!(four.contains("HEURISTIC"));
        assert!(!four.contains("gpu_mem_limit"));

        let eight = format!("{:?}", cuda_provider(true, 8));
        assert!(eight.contains("gpu_mem_limit"));
        assert!(eight.contains("16106127360"));
        assert!(eight.contains("cudnn_conv_use_max_workspace"));
    }
}

#[cfg(test)]
mod precision_tests {
    use super::{parse_ep, tensorrt_provider, Provider};

    #[test]
    fn parses_cpu_provider() {
        assert_eq!(parse_ep("cpu").unwrap(), Provider::Cpu);
    }

    #[test]
    fn parses_experimental_tensorrt_providers() {
        assert_eq!(
            parse_ep("tensorrt-fp16-layernorm").unwrap(),
            Provider::TensorRtLayerNorm
        );
        assert_eq!(parse_ep("tensorrt-mixed").unwrap(), Provider::TensorRtMixed);
        assert!(parse_ep("tensorrt-unknown").is_err());
    }

    #[test]
    fn tensorrt_only_disables_cuda_fallback() {
        let kind = parse_ep("tensorrt-only").unwrap();
        assert_eq!(kind, Provider::TensorRtOnly);
        assert!(!kind.uses_cuda_fallback());
        assert!(Provider::TensorRt.uses_cuda_fallback());
    }

    #[test]
    fn sets_layernorm_fallback_and_separates_engine_caches() {
        let (cache, options) =
            tensorrt_provider("tensorrt-fp16-layernorm", 1, false, None).unwrap();
        assert_ne!(
            cache,
            tensorrt_provider("tensorrt-fp16", 1, false, None)
                .unwrap()
                .0
        );
        let options = format!("{options:?}");
        assert!(options.contains(r#""trt_fp16_enable": "true""#));
        assert!(options.contains(r#""trt_layer_norm_fp32_fallback": "true""#));
        let (_, mixed) = tensorrt_provider("tensorrt-mixed", 1, false, None).unwrap();
        assert!(format!("{mixed:?}").contains(r#""trt_fp16_enable": "false""#));
    }
}

#[cfg(test)]
mod model_path_tests {
    use super::{resolve_model_path, Path, Provider};

    #[test]
    fn selects_explicit_mixed_context_for_prompt_count() {
        let dir = Path::new("/workspace/contexts");
        assert_eq!(
            resolve_model_path(Provider::TensorRtMixed, Some(dir), 2).unwrap(),
            dir.join("seggpt_n2.onnx")
        );
        assert!(resolve_model_path(Provider::TensorRtMixed, None, 1).is_err());
        assert_eq!(
            resolve_model_path(Provider::TensorRt, None, 1).unwrap(),
            Path::new("/ws/output/onnx/seggpt_n1.onnx")
        );
    }
}
