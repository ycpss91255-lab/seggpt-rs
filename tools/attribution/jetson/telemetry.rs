//! 逐筆記錄執行核心、cpufreq 與 EMC 頻率，以及單一變因的對照開關；與 Python worker 相同欄位。

use serde_json::{json, Value};
use std::path::Path;

fn read_int(path: &Path) -> Option<u64> {
    std::fs::read_to_string(path).ok()?.trim().parse().ok()
}

/// 指定核心的 cpufreq 與 EMC 頻率；讀不到記為 null。
pub fn cpu_state(core: usize, cpus: &Path, emc: &Path) -> Value {
    json!({
        "cpu": core,
        "cpu_khz": read_int(&cpus.join(format!("cpu{core}/cpufreq/scaling_cur_freq"))),
        "emc_hz": read_int(emc),
    })
}

pub fn current_cpu_state() -> Value {
    // SAFETY: sched_getcpu 不讀寫記憶體，只回傳目前核心或 -1。
    let core = unsafe { libc::sched_getcpu() };
    cpu_state(
        usize::try_from(core).unwrap_or(usize::MAX),
        Path::new("/sys/devices/system/cpu"),
        Path::new("/sys/class/devfreq/bwmgr/cur_freq"),
    )
}

/// I35_IOBINDING：0（預設）或 1。
pub fn iobinding(value: Option<&str>) -> Result<bool, String> {
    match value.unwrap_or("0") {
        "0" => Ok(false),
        "1" => Ok(true),
        other => Err(format!("I35_IOBINDING 須為 0 或 1：{other:?}")),
    }
}

#[cfg(test)]
mod tests {
    use super::{cpu_state, iobinding};

    #[test]
    fn reads_core_frequency_and_emc_or_reports_missing() {
        let root = std::env::temp_dir().join(format!("i46-telemetry-{}", std::process::id()));
        let freq = root.join("cpu3/cpufreq");
        std::fs::create_dir_all(&freq).unwrap();
        std::fs::write(freq.join("scaling_cur_freq"), "1344000\n").unwrap();
        std::fs::write(root.join("emc"), "3199000000\n").unwrap();
        let state = cpu_state(3, &root, &root.join("emc"));
        assert_eq!(state["cpu"], 3);
        assert_eq!(state["cpu_khz"], 1_344_000);
        assert_eq!(state["emc_hz"], 3_199_000_000u64);
        assert!(cpu_state(5, &root, &root.join("missing"))["cpu_khz"].is_null());
        std::fs::remove_dir_all(root).unwrap();
    }

    #[test]
    fn iobinding_switch_is_strict() {
        assert_eq!(iobinding(None), Ok(false));
        assert_eq!(iobinding(Some("1")), Ok(true));
        assert!(iobinding(Some("yes")).is_err());
    }
}
