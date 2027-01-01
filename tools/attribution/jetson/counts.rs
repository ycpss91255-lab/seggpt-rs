pub fn counts(mode: &str) -> Option<(usize, usize, u64)> {
    match mode {
        "warm" => Some((5, 100, 0)),
        "diagnostic" => Some((5, 30, 0)),
        "cold" => Some((0, 1, 0)),
        "sustain" => Some((5, 0, 600)),
        _ => None,
    }
}

#[derive(Debug, PartialEq)]
pub struct Execution {
    pub gpu: bool,
    pub tensorrt: bool,
    pub tf32: bool,
}

pub fn execution(ep: &str) -> Option<Execution> {
    let (gpu, tensorrt, tf32) = match ep {
        "cuda" => (true, false, false),
        "cuda-tf32" => (true, false, true),
        "tensorrt" => (true, true, false),
        "cpu" => (false, false, false),
        _ => return None,
    };
    Some(Execution {
        gpu,
        tensorrt,
        tf32,
    })
}

pub fn threads(value: Option<&str>) -> Result<Option<usize>, String> {
    value
        .map(|text| match text.parse() {
            Ok(count) if count > 0 => Ok(count),
            _ => Err(format!("I48_THREADS 必須為正整數：{text}")),
        })
        .transpose()
}

#[cfg(test)]
mod tests {
    use super::{counts, execution, threads, Execution};

    #[test]
    fn selects_the_same_execution_providers_as_python() {
        let expected = |gpu, tensorrt, tf32| {
            Some(Execution {
                gpu,
                tensorrt,
                tf32,
            })
        };
        assert_eq!(execution("cuda"), expected(true, false, false));
        assert_eq!(execution("cuda-tf32"), expected(true, false, true));
        assert_eq!(execution("tensorrt"), expected(true, true, false));
        assert_eq!(execution("cpu"), expected(false, false, false));
        assert_eq!(execution("other"), None);
    }

    #[test]
    fn accepts_only_positive_thread_counts() {
        assert_eq!(threads(None), Ok(None));
        assert_eq!(threads(Some("10")), Ok(Some(10)));
        assert!(threads(Some("0")).is_err());
        assert!(threads(Some("many")).is_err());
    }

    #[test]
    fn uses_the_same_warmup_sample_count_and_duration_as_python() {
        assert_eq!(counts("warm"), Some((5, 100, 0)));
        assert_eq!(counts("cold"), Some((0, 1, 0)));
        assert_eq!(counts("diagnostic"), Some((5, 30, 0)));
        assert_eq!(counts("sustain"), Some((5, 0, 600)));
        assert_eq!(counts("other"), None);
    }
}
