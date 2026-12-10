use std::process::Command;

#[test]
fn http_rejects_invalid_ort_thread_counts() {
    for option in ["SEGGPT_ORT_INTRA_OP_THREADS", "SEGGPT_ORT_INTER_OP_THREADS"] {
        for value in ["0", "-1", "bad", "2147483648"] {
            let output = Command::new(env!("CARGO_BIN_EXE_seggpt-http"))
                .args(["--ep", "cpu", "missing-models"])
                .env_remove("SEGGPT_ORT_INTRA_OP_THREADS")
                .env_remove("SEGGPT_ORT_INTER_OP_THREADS")
                .env(option, value)
                .output()
                .unwrap();
            let error = String::from_utf8_lossy(&output.stderr);
            assert!(
                !output.status.success() && error.contains(option),
                "{error}"
            );
        }
    }
}

#[test]
fn runtime_cli_help_and_invalid_arguments() {
    let program = env!("CARGO_BIN_EXE_seggpt-infer");
    let help = Command::new(program).arg("--help").output().unwrap();
    assert!(help.status.success());
    let usage = String::from_utf8(help.stdout).unwrap();
    assert!(usage.contains("MODEL_DIR TARGET OUTPUT REF MASK"));
    assert!(usage.contains("PNG"));

    let invalid = Command::new(program)
        .args(["models", "target.png", "output.png", "ref.png"])
        .output()
        .unwrap();
    assert_eq!(invalid.status.code(), Some(2));
    assert!(String::from_utf8(invalid.stderr)
        .unwrap()
        .contains("REF MASK"));
}

#[test]
fn runtime_cli_advertises_prebuilt_context() {
    let help = Command::new(env!("CARGO_BIN_EXE_seggpt-infer"))
        .arg("--help")
        .output()
        .unwrap();
    let usage = String::from_utf8(help.stdout).unwrap();
    assert!(
        usage.contains("--tensorrt-context"),
        "正式入口應說明預建 TensorRT 選項：{usage}"
    );
}

#[test]
fn runtime_cli_advertises_measurement_protocol() {
    let help = Command::new(env!("CARGO_BIN_EXE_seggpt-infer"))
        .args(["--tensorrt-context", "--help"])
        .output()
        .unwrap();
    let usage = String::from_utf8(help.stdout).unwrap();
    assert!(
        usage.contains("--measure"),
        "正式入口應提供量測握手：{usage}"
    );
}

#[test]
fn runtime_entrypoints_accept_cpu_option() {
    for program in [
        env!("CARGO_BIN_EXE_seggpt-infer"),
        env!("CARGO_BIN_EXE_seggpt-http"),
    ] {
        let help = Command::new(program)
            .args(["--ep", "cpu", "--help"])
            .output()
            .unwrap();
        assert!(
            help.status.success(),
            "{program}: {}",
            String::from_utf8_lossy(&help.stderr)
        );
        assert!(String::from_utf8_lossy(&help.stdout).contains("--ep"));

        for args in [
            &["--ep", "unknown", "--help"][..],
            &["--ep", "cpu", "--tensorrt-context", "--help"],
            &["--tensorrt-context", "--ep", "cpu", "--help"],
        ] {
            assert!(!Command::new(program)
                .args(args)
                .output()
                .unwrap()
                .status
                .success());
        }
    }
}
