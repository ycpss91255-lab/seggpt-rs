use crate::{api::infer_with, Inference, Input, MemoryExperiment, Mode};
use ort::{
    environment::Environment,
    ep,
    memory::{AllocationDevice, Allocator, AllocatorType, MemoryInfo, MemoryType},
    session::Session,
    value::TensorRef,
    AsPointer,
};
use std::{
    error::Error,
    ffi::CStr,
    path::{Path, PathBuf},
    ptr,
    sync::Mutex,
};

type Result<T> = std::result::Result<T, Box<dyn Error + Send + Sync>>;
const SIDE: usize = 448;
static ENVIRONMENT: Mutex<Option<Environment>> = Mutex::new(None);

fn environment() -> Result<Environment> {
    let mut shared = ENVIRONMENT.lock().map_err(|_| "無法取得 ORT environment")?;
    if let Some(environment) = shared.as_ref() {
        return Ok(environment.clone());
    }
    let environment = ort::init().build()?;
    *shared = Some(environment.clone());
    Ok(environment)
}

pub fn cuda_provider(tf32: bool, n: usize) -> ep::CUDA {
    let mut cuda = ep::CUDA::default().with_tf32(tf32);
    // 與 #35 的大型 sweep 使用相同的分配策略及 cuDNN 搜尋設定。
    if n >= 4 {
        cuda = cuda
            .with_arena_extend_strategy(ep::ArenaExtendStrategy::SameAsRequested)
            .with_conv_algorithm_search(ep::cuda::ConvAlgorithmSearch::Heuristic);
    }
    if n == 8 {
        cuda = cuda
            .with_conv_max_workspace(false)
            .with_memory_limit(15 * 1024 * 1024 * 1024);
    }
    cuda
}

/// 使用固定 prompt 數的模型，只快取目前的模型 session。
pub struct SegGpt {
    directory: PathBuf,
    backend: Backend,
    intra_threads: Option<usize>,
    inter_threads: Option<usize>,
    session: Option<(Mode, usize, Session)>,
}

#[derive(Clone, Copy, PartialEq, Eq)]
enum Backend {
    Cpu,
    Cuda,
    TensorRtContext,
}

impl SegGpt {
    /// 模型目錄須有對應的 `instance_n{N}.onnx` 或 `semantic_n{N}.onnx`。
    pub fn new(directory: impl AsRef<Path>) -> Self {
        Self {
            directory: directory.as_ref().to_owned(),
            backend: Backend::Cuda,
            intra_threads: None,
            inter_threads: None,
            session: None,
        }
    }

    /// 使用 ONNX Runtime 內建的 CPU EP 載入一般 ONNX 模型。
    pub fn with_cpu(directory: impl AsRef<Path>) -> Self {
        Self {
            backend: Backend::Cpu,
            ..Self::new(directory)
        }
    }

    /// 載入離線產出的 `instance_n{N}_ctx.onnx` 或 `semantic_n{N}_ctx.onnx`。
    /// 保留 EPContext 與其相對 engine 路徑。
    pub fn with_tensorrt_context(directory: impl AsRef<Path>) -> Self {
        Self {
            backend: Backend::TensorRtContext,
            ..Self::new(directory)
        }
    }

    /// 在接收推論前載入指定模型，並完成 session 載入後的記憶體回收。
    pub fn prepare(&mut self, mode: Mode, n: usize) -> Result<()> {
        self.session(mode, n).map(|_| ())
    }

    /// 設定後續 session 的 ORT 執行緒數。設定 inter-op 時同時啟用平行圖執行。
    pub fn with_ort_threads(mut self, intra: Option<usize>, inter: Option<usize>) -> Self {
        if (self.intra_threads, self.inter_threads) != (intra, inter) {
            self.session = None;
            self.intra_threads = intra;
            self.inter_threads = inter;
        }
        self
    }

    /// 輸入影像為 HWC RGB，輸入遮罩為 CHW 或 HW。每次推論獨立處理 prompt。
    pub fn infer(
        &mut self,
        target: Input<'_>,
        refs: &[Input<'_>],
        masks: &[Input<'_>],
        mode: Mode,
        class_id: Option<&[&[i64]]>,
    ) -> Result<Inference> {
        infer_with(
            target,
            refs,
            masks,
            mode,
            class_id,
            |mode, n, images, masks| self.forward(mode, n, images, masks),
        )
    }

    fn model_path(&self, mode: Mode, n: usize) -> Result<PathBuf> {
        let name = match mode {
            Mode::Instance => "instance",
            Mode::Semantic => "semantic",
        };
        let suffix = if self.backend == Backend::TensorRtContext {
            "_ctx"
        } else {
            ""
        };
        let path = self.directory.join(format!("{name}_n{n}{suffix}.onnx"));
        if path.is_file() {
            return Ok(path);
        }
        if mode == Mode::Instance && self.backend != Backend::TensorRtContext {
            let exported = self.directory.join(format!("seggpt_n{n}.onnx"));
            if exported.is_file() {
                return Ok(exported);
            }
        }
        Err(format!("找不到 ONNX 模型：{}", path.display()).into())
    }

    fn session(&mut self, mode: Mode, n: usize) -> Result<&mut Session> {
        if !self
            .session
            .as_ref()
            .is_some_and(|(kind, count, _)| *kind == mode && *count == n)
        {
            let path = self.model_path(mode, n)?;
            // 先釋放上一個 session，避免切換模型時同時載入兩份權重。
            self.session = None;
            let environment = environment()?;
            let memory = MemoryExperiment::from_env()?;
            let mut builder = memory.configure(Session::builder(&environment)?)?;
            if let Some(threads) = self.intra_threads {
                builder = builder
                    .with_intra_threads(threads)
                    .map_err(|error| error.to_string())?;
            }
            if let Some(threads) = self.inter_threads {
                builder = builder
                    .with_parallel_execution(true)
                    .and_then(|builder| builder.with_inter_threads(threads))
                    .map_err(|error| error.to_string())?;
            }
            if self.backend != Backend::Cpu {
                let cuda = cuda_provider(false, n).build().error_on_failure();
                let providers = if self.backend == Backend::TensorRtContext {
                    vec![ep::TensorRT::default().build().error_on_failure(), cuda]
                } else {
                    vec![cuda]
                };
                builder = builder
                    .with_config_entry("session.disable_cpu_ep_fallback", "1")
                    .map_err(|error| error.to_string())?
                    .with_execution_providers(providers)
                    .map_err(|error| error.to_string())?;
            }
            let session = builder
                .commit_from_file(&path)
                .map_err(|error| format!("{}：{error}", path.display()))?;
            memory.after_load()?;
            self.session = Some((mode, n, session));
        }
        Ok(&mut self.session.as_mut().expect("已載入模型").2)
    }

    fn forward(
        &mut self,
        mode: Mode,
        n: usize,
        images: &[f32],
        masks: &[f32],
    ) -> Result<(Vec<f32>, f64)> {
        let backend = self.backend;
        let session = self.session(mode, n)?;
        let shape = [n, 3, 2 * SIDE, SIDE];
        let images = TensorRef::from_array_view((shape, images))?;
        let masks = TensorRef::from_array_view((shape, masks))?;
        let outputs = session.run(ort::inputs!["images" => images, "masks" => masks])?;
        let (shape, prediction) = outputs
            .get("pred")
            .ok_or("ONNX 缺少 pred 輸出")?
            .try_extract_tensor::<f32>()?;
        if shape[..] != [1, 3, SIDE as i64, SIDE as i64] {
            return Err(format!("ONNX pred 尺寸異常：{shape:?}").into());
        }
        let prediction = prediction.to_vec();
        drop(outputs);
        let cuda_arena_mib = if backend == Backend::Cuda {
            cuda_arena_peak_mb(session)?
        } else {
            0.0
        };
        Ok((prediction, cuda_arena_mib))
    }
}

fn cuda_arena_peak_mb(session: &Session) -> Result<f64> {
    let memory = MemoryInfo::new(
        AllocationDevice::CUDA,
        0,
        AllocatorType::Arena,
        MemoryType::Default,
    )?;
    let allocator = Allocator::new(session, memory)?;
    let api = ort::api();
    let mut stats = ptr::null_mut();
    // allocator 仍在作用域內，GetStats 回傳的鍵值表由呼叫者釋放。
    unsafe {
        ort::Error::result_from_status((api.AllocatorGetStats)(allocator.ptr(), &mut stats))?;
        if stats.is_null() {
            return Err("ORT CUDA allocator 未回傳記憶體統計".into());
        }
        let value = (api.GetKeyValue)(stats, c"MaxInUse".as_ptr());
        let bytes = if value.is_null() {
            None
        } else {
            CStr::from_ptr(value)
                .to_str()
                .ok()
                .and_then(|value| value.parse::<u64>().ok())
        };
        (api.ReleaseKeyValuePairs)(stats);
        Ok(bytes.ok_or("ORT CUDA allocator 未回傳 MaxInUse")? as f64 / (1024.0 * 1024.0))
    }
}

#[cfg(test)]
mod tests {
    use super::{cuda_provider, Mode, SegGpt};
    use std::{fs, path::PathBuf};

    struct ModelDirectory(PathBuf);

    impl ModelDirectory {
        fn new(name: &str) -> Self {
            let path = std::env::temp_dir().join(format!("seggpt-{}-{name}", std::process::id()));
            fs::create_dir(&path).unwrap();
            Self(path)
        }

        fn file(&self, name: &str) -> PathBuf {
            let path = self.0.join(name);
            fs::File::create(&path).unwrap();
            path
        }
    }

    impl Drop for ModelDirectory {
        fn drop(&mut self) {
            let _ = fs::remove_dir_all(&self.0);
        }
    }

    #[test]
    fn instance_model_falls_back_to_exported_name() {
        let directory = ModelDirectory::new("exported");
        let exported = directory.file("seggpt_n2.onnx");
        for model in [SegGpt::new(&directory.0), SegGpt::with_cpu(&directory.0)] {
            assert_eq!(
                model
                    .model_path(Mode::Instance, 2)
                    .map_err(|error| error.to_string()),
                Ok(exported.clone())
            );
        }
    }

    #[test]
    fn canonical_model_names_keep_priority() {
        let directory = ModelDirectory::new("canonical");
        directory.file("seggpt_n2.onnx");
        let canonical = directory.file("instance_n2.onnx");
        assert_eq!(
            SegGpt::new(&directory.0)
                .model_path(Mode::Instance, 2)
                .unwrap(),
            canonical
        );
    }

    #[test]
    fn semantic_and_context_do_not_use_fp32_instance_alias() {
        let directory = ModelDirectory::new("other-modes");
        directory.file("seggpt_n2.onnx");
        assert!(SegGpt::new(&directory.0)
            .model_path(Mode::Semantic, 2)
            .is_err());
        assert!(SegGpt::with_tensorrt_context(&directory.0)
            .model_path(Mode::Instance, 2)
            .is_err());
    }

    #[test]
    fn api_cuda_provider_matches_spike_thresholds() {
        let small = format!("{:?}", cuda_provider(false, 3));
        assert!(small.contains("\"use_tf32\": \"false\""), "{small}");
        assert!(!small.contains("arena_extend_strategy"), "{small}");
        for n in [4, 8, 9] {
            let options = format!("{:?}", cuda_provider(false, n));
            assert!(options.contains("kSameAsRequested"), "N={n}: {options}");
            assert!(options.contains("HEURISTIC"), "N={n}: {options}");
            assert_eq!(
                options.contains("cudnn_conv_use_max_workspace"),
                n == 8,
                "N={n}: {options}"
            );
            assert_eq!(
                options.contains("gpu_mem_limit"),
                n == 8,
                "N={n}: {options}"
            );
            if n == 8 {
                assert!(
                    options.contains("\"cudnn_conv_use_max_workspace\": \"false\""),
                    "{options}"
                );
                assert!(options.contains("16106127360"), "{options}");
            }
        }
    }
}
