use seggpt_rs::SegGpt;
use std::path::Path;

#[derive(Clone, Copy)]
pub enum RuntimeEp {
    Cpu,
    Cuda,
    TensorRtContext,
}

impl RuntimeEp {
    // 在啟動工作執行緒及載入 ORT 前設定，與預建引擎的 TF32 設定一致。
    pub fn configure_process(self) {
        if matches!(self, Self::TensorRtContext) {
            std::env::set_var("NVIDIA_TF32_OVERRIDE", "0");
        }
    }

    pub fn parse_ep(name: Option<&str>) -> Result<Self, &'static str> {
        match name {
            Some("cpu") => Ok(Self::Cpu),
            Some("cuda") => Ok(Self::Cuda),
            _ => Err("--ep 需要指定 cpu 或 cuda"),
        }
    }

    pub fn select(slot: &mut Option<Self>, backend: Self) -> Result<(), &'static str> {
        if slot.is_some() {
            return Err("執行提供者只能指定一次（--ep 或 --tensorrt-context）");
        }
        *slot = Some(backend);
        Ok(())
    }

    pub fn model(self, directory: impl AsRef<Path>) -> SegGpt {
        match self {
            Self::Cpu => SegGpt::with_cpu(directory),
            Self::Cuda => SegGpt::new(directory),
            Self::TensorRtContext => SegGpt::with_tensorrt_context(directory),
        }
    }
}

#[cfg(test)]
mod tests {
    use super::RuntimeEp;
    use std::process::Command;

    const TF32: &str = "NVIDIA_TF32_OVERRIDE";

    #[test]
    fn check_tf32_in_child() {
        let Ok(backend) = std::env::var("SEGGPT_TEST_TF32_BACKEND") else {
            return;
        };
        let backend = match backend.as_str() {
            "trt" => RuntimeEp::TensorRtContext,
            name => RuntimeEp::parse_ep(Some(name)).unwrap(),
        };
        backend.configure_process();
        assert_eq!(
            std::env::var(TF32).ok(),
            std::env::var("SEGGPT_TEST_TF32_EXPECTED").ok()
        );
    }

    fn check_tf32(backend: &str, input: Option<&str>, expected: Option<&str>) {
        let mut child = Command::new(std::env::current_exe().unwrap());
        child
            .args([
                "--exact",
                "runtime_options::tests::check_tf32_in_child",
                "--nocapture",
            ])
            .env("SEGGPT_TEST_TF32_BACKEND", backend)
            .env_remove("SEGGPT_TEST_TF32_EXPECTED")
            .env_remove(TF32);
        if let Some(input) = input {
            child.env(TF32, input);
        }
        if let Some(expected) = expected {
            child.env("SEGGPT_TEST_TF32_EXPECTED", expected);
        }
        let output = child.output().unwrap();
        let stdout = String::from_utf8_lossy(&output.stdout);
        assert!(
            output.status.success() && stdout.contains("1 passed"),
            "{backend}, {input:?}: {stdout}\n{}",
            String::from_utf8_lossy(&output.stderr)
        );
    }

    #[test]
    fn tensorrt_context_sets_tf32_before_runtime_start() {
        check_tf32("trt", None, Some("0"));
        check_tf32("trt", Some("1"), Some("0"));
    }

    #[test]
    fn cpu_and_cuda_preserve_tf32_override() {
        for backend in ["cpu", "cuda"] {
            check_tf32(backend, None, None);
            check_tf32(backend, Some("1"), Some("1"));
        }
    }
}
