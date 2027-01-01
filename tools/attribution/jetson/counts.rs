pub fn counts(mode: &str) -> Option<(usize, usize, u64)> {
    match mode {
        "warm" => Some((5, 100, 0)),
        "long" => Some((5, 1000, 0)),
        "cold" => Some((0, 1, 0)),
        "sustain" => Some((5, 0, 600)),
        _ => None,
    }
}

#[cfg(test)]
mod tests {
    use super::counts;

    #[test]
    fn long_mode_records_1000_after_warmup() {
        assert_eq!(counts("long"), Some((5, 1000, 0)));
    }

    #[test]
    fn uses_the_same_warmup_sample_count_and_duration_as_python() {
        assert_eq!(counts("warm"), Some((5, 100, 0)));
        assert_eq!(counts("cold"), Some((0, 1, 0)));
        assert_eq!(counts("sustain"), Some((5, 0, 600)));
        assert_eq!(counts("other"), None);
    }
}
