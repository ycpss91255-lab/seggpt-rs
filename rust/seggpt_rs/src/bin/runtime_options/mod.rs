use seggpt_rs::SegGpt;
use std::path::Path;

#[derive(Clone, Copy)]
pub enum RuntimeEp {
    Cpu,
    Cuda,
    TensorRtContext,
}

impl RuntimeEp {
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
