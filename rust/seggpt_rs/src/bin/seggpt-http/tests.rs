use super::*;
use axum::{
    body::Body,
    http::{Request, StatusCode},
    response::Response,
};
use serde_json::Value;
use tower::ServiceExt;

async fn request(request: Request<Body>) -> Response {
    router(Box::new(|prompt| {
        let decoded = Decoded::from_prompt(&prompt)?;
        let class_id = if prompt.mode == Mode::Semantic {
            assert_eq!(decoded.refs[0].bytes, [1; 3]);
            assert_eq!(decoded.refs[1].bytes, [2; 3]);
            assert_eq!(decoded.masks[0].bytes, [1]);
            assert_eq!(decoded.masks[1].bytes, [2]);
            {
                let ids = prompt.ids.unwrap();
                assert_eq!(ids, [vec![0], vec![1]]);
                ids.into_iter().flatten().collect()
            }
        } else {
            vec![0]
        };
        Ok(Inference {
            mask: vec![true; class_id.len()],
            shape: [class_id.len(), 1, 1],
            class_id,
            inference_latency_ms: 1.25,
            gpu_mem_mb: 2.5,
        })
    }))
    .oneshot(request)
    .await
    .unwrap()
}

async fn json_body(response: Response) -> Value {
    assert_eq!(response.headers()["content-type"], "application/json");
    serde_json::from_slice(
        &axum::body::to_bytes(response.into_body(), 1024)
            .await
            .unwrap(),
    )
    .unwrap()
}

fn png(value: u8) -> Vec<u8> {
    let mut bytes = std::io::Cursor::new(Vec::new());
    image::GrayImage::from_pixel(1, 1, image::Luma([value]))
        .write_to(&mut bytes, image::ImageFormat::Png)
        .unwrap();
    bytes.into_inner()
}

fn multipart_request(fields: &[(&str, &[u8])]) -> Request<Body> {
    let mut body = Vec::new();
    for (name, bytes) in fields {
        body.extend(
            format!("--fixture\r\nContent-Disposition: form-data; name=\"{name}\"\r\n\r\n").bytes(),
        );
        body.extend(*bytes);
        body.extend(b"\r\n");
    }
    body.extend(b"--fixture--\r\n");
    Request::post("/infer")
        .header("content-type", "multipart/form-data; boundary=fixture")
        .body(Body::from(body))
        .unwrap()
}

async fn multipart(fields: &[(&str, &[u8])]) -> Response {
    request(multipart_request(fields)).await
}

#[tokio::test]
async fn health_route() {
    let response = request(Request::get("/healthz").body(Body::empty()).unwrap()).await;
    assert_eq!(response.status(), StatusCode::OK);
    assert_eq!(json_body(response).await, json!({"status": "ok"}));
}

#[tokio::test]
async fn multipart_preserves_repeated_pairs() {
    let first = png(1);
    let second = png(2);
    let response = multipart(&[
        ("target", &first),
        ("refs", &first),
        ("refs", &second),
        ("masks", &first),
        ("masks", &second),
        ("mode", b"semantic"),
        ("class_id", b"[[0],[1]]"),
    ])
    .await;
    assert_eq!(response.status(), StatusCode::OK);
    assert_eq!(json_body(response).await["class_id"], json!([0, 1]));
}

#[tokio::test]
async fn bad_requests_are_json() {
    for response in [
        request(
            Request::post("/infer")
                .header("content-type", "text/plain")
                .body(Body::empty())
                .unwrap(),
        )
        .await,
        multipart(&[]).await,
        multipart(&[
            ("target", b"broken"),
            ("refs", b"broken"),
            ("masks", b"broken"),
        ])
        .await,
    ] {
        assert_eq!(response.status(), StatusCode::BAD_REQUEST);
        assert!(json_body(response).await["error"].is_string());
    }
}

#[tokio::test]
async fn response_preserves_inference_fields() {
    let input = png(255);
    let response = multipart(&[("target", &input), ("refs", &input), ("masks", &input)]).await;
    assert_eq!(response.status(), StatusCode::OK);
    assert_eq!(
        json_body(response).await,
        json!({
            "mask": [true], "shape": [1, 1, 1], "class_id": [0],
            "inference_latency_ms": 1.25, "gpu_mem_mb": 2.5
        })
    );
}

#[tokio::test]
async fn rejects_mismatched_refs_and_masks() {
    let input = png(255);
    let response = multipart(&[
        ("target", &input),
        ("refs", &input),
        ("masks", &input),
        ("refs", &input),
    ])
    .await;
    assert_eq!(response.status(), StatusCode::BAD_REQUEST);
    assert_eq!(
        json_body(response).await,
        json!({"error": "需要 target 與等量且非空的 refs 和 masks"})
    );
}

#[tokio::test]
async fn rejects_unsupported_mode() {
    let input = png(255);
    let response = multipart(&[
        ("target", &input),
        ("refs", &input),
        ("masks", &input),
        ("mode", b"foo"),
    ])
    .await;
    assert_eq!(response.status(), StatusCode::BAD_REQUEST);
    assert_eq!(
        json_body(response).await,
        json!({"error": "mode 必須是 instance 或 semantic"})
    );
}

#[tokio::test]
async fn rejects_unloaded_model_combination() {
    let mut loaded = [((Mode::Instance, 1), ()), ((Mode::Semantic, 2), ())];
    let app = router(Box::new(move |prompt| {
        loaded_model(&mut loaded, &prompt)?;
        Ok(Inference {
            mask: vec![],
            shape: [0, 1, 1],
            class_id: vec![],
            inference_latency_ms: 0.0,
            gpu_mem_mb: 0.0,
        })
    }));
    let input = png(255);
    let response = app
        .oneshot(multipart_request(&[
            ("target", &input),
            ("refs", &input),
            ("masks", &input),
            ("mode", b"semantic"),
        ]))
        .await
        .unwrap();
    assert_eq!(response.status(), StatusCode::BAD_REQUEST);
    assert_eq!(
        json_body(response).await,
        json!({"error": "服務未載入此模式與 prompt 數對應的模型"})
    );
}

#[tokio::test]
async fn rejects_invalid_class_id_format() {
    let input = png(255);
    let response = multipart(&[
        ("target", &input),
        ("refs", &input),
        ("masks", &input),
        ("class_id", b"[0]"),
    ])
    .await;
    assert_eq!(response.status(), StatusCode::BAD_REQUEST);
    assert_eq!(
        json_body(response).await,
        json!({"error": "class_id 須為 JSON 巢狀整數陣列"})
    );
}

#[tokio::test]
async fn rejects_out_of_range_class_id() {
    let input = png(255);
    let response = multipart(&[
        ("target", &input),
        ("refs", &input),
        ("masks", &input),
        ("class_id", b"[[99]]"),
    ])
    .await;
    assert_eq!(response.status(), StatusCode::BAD_REQUEST);
    assert_eq!(
        json_body(response).await,
        json!({"error": "每張遮罩須有一個 class_id，最大值為 31"})
    );
}

#[tokio::test]
async fn rejects_body_over_32_mib() {
    let input = png(255);
    let oversized = vec![0; 32 * 1024 * 1024 + 1];
    let response = multipart(&[("target", &oversized), ("refs", &input), ("masks", &input)]).await;
    assert_eq!(response.status(), StatusCode::PAYLOAD_TOO_LARGE);
    assert_eq!(
        json_body(response).await,
        json!({"error": "無法讀取 multipart 請求"})
    );
}

#[tokio::test]
async fn rejects_concurrent_inference_and_keeps_health_ready() {
    let (started, waiting) = tokio::sync::oneshot::channel();
    let (release, blocked) = std::sync::mpsc::channel();
    let mut started = Some(started);
    let app = router(Box::new(move |_| {
        started.take().unwrap().send(()).unwrap();
        let _ = blocked.recv_timeout(std::time::Duration::from_secs(5));
        Ok(Inference {
            mask: vec![],
            shape: [0, 1, 1],
            class_id: vec![],
            inference_latency_ms: 0.0,
            gpu_mem_mb: 0.0,
        })
    }));
    let input = png(255);
    let fields = [
        ("target", input.as_slice()),
        ("refs", &input),
        ("masks", &input),
    ];
    let first = tokio::spawn(app.clone().oneshot(multipart_request(&fields)));
    waiting.await.unwrap();

    let busy = app
        .clone()
        .oneshot(multipart_request(&fields))
        .await
        .unwrap();
    let health = app
        .oneshot(Request::get("/healthz").body(Body::empty()).unwrap())
        .await
        .unwrap();
    release.send(()).unwrap();
    assert_eq!(first.await.unwrap().unwrap().status(), StatusCode::OK);
    assert_eq!(health.status(), StatusCode::OK);
    assert_eq!(json_body(health).await, json!({"status": "ok"}));
    assert_eq!(busy.status(), StatusCode::TOO_MANY_REQUESTS);
    assert_eq!(
        json_body(busy).await,
        json!({"error": "服務忙碌，請稍後重試"})
    );
}

#[tokio::test]
async fn inference_recovers_after_backend_panics() {
    let mut first = true;
    let app = router(Box::new(move |_| {
        assert!(!std::mem::take(&mut first), "測試用 backend panic");
        Ok(Inference {
            mask: vec![],
            shape: [0, 1, 1],
            class_id: vec![],
            inference_latency_ms: 0.0,
            gpu_mem_mb: 0.0,
        })
    }));
    let input = png(255);
    let fields = [
        ("target", input.as_slice()),
        ("refs", &input),
        ("masks", &input),
    ];
    let failure = app
        .clone()
        .oneshot(multipart_request(&fields))
        .await
        .unwrap();
    assert_eq!(failure.status(), StatusCode::INTERNAL_SERVER_ERROR);
    assert!(json_body(failure).await["error"].is_string());
    let next = app.oneshot(multipart_request(&fields)).await.unwrap();
    assert_eq!(next.status(), StatusCode::OK);
}

#[tokio::test(start_paused = true)]
async fn slow_upload_times_out_and_releases_admission() {
    use std::{convert::Infallible, time::Duration};

    let app = router(Box::new(|_| unreachable!()));
    let upload = Request::post("/infer")
        .header("content-type", "multipart/form-data; boundary=fixture")
        .body(Body::from_stream(futures_util::stream::pending::<
            Result<Bytes, Infallible>,
        >()))
        .unwrap();
    let response = tokio::time::timeout(Duration::from_secs(16), app.clone().oneshot(upload))
        .await
        .ok()
        .map(Result::unwrap);
    assert_eq!(
        response.as_ref().map(Response::status),
        Some(StatusCode::REQUEST_TIMEOUT)
    );
    assert_eq!(
        json_body(response.unwrap()).await,
        json!({"error": "上傳 multipart 逾時"})
    );

    let next = app.oneshot(multipart_request(&[])).await.unwrap();
    assert_eq!(next.status(), StatusCode::BAD_REQUEST);
}
#[test]
fn http_ort_thread_options_are_optional() {
    assert_eq!(
        super::ort_thread_count("SEGGPT_ORT_INTRA_OP_THREADS", None),
        Ok(None)
    );
    assert_eq!(
        super::ort_thread_count("SEGGPT_ORT_INTER_OP_THREADS", None),
        Ok(None)
    );
}

#[test]
fn http_parses_intra_and_inter_op_independently() {
    assert_eq!(
        super::ort_thread_count("SEGGPT_ORT_INTRA_OP_THREADS", Some("4")),
        Ok(Some(4))
    );
    assert_eq!(
        super::ort_thread_count("SEGGPT_ORT_INTER_OP_THREADS", Some("2")),
        Ok(Some(2))
    );
}

#[test]
fn startup_vram_warning_sums_cuda_sessions() {
    let configs = [(Mode::Instance, 1), (Mode::Instance, 2)];
    let warning = startup_vram_warning(RuntimeEp::Cuda, &configs, || Ok(6832));
    assert!(warning
        .as_deref()
        .is_some_and(|message| message.contains("6833 MiB")));
    assert!(startup_vram_warning(RuntimeEp::Cuda, &configs, || Ok(6833)).is_none());
}

#[test]
fn startup_vram_warning_reports_unknown_estimates_or_probe_failure() {
    let unknown = startup_vram_warning(RuntimeEp::Cuda, &[(Mode::Semantic, 1)], || Ok(8192));
    assert!(unknown
        .as_deref()
        .is_some_and(|message| message.contains("缺少")));
    let trt = startup_vram_warning(RuntimeEp::TensorRtContext, &[(Mode::Instance, 1)], || {
        Ok(8192)
    });
    assert!(trt
        .as_deref()
        .is_some_and(|message| message.contains("缺少")));
    let failed = startup_vram_warning(RuntimeEp::Cuda, &[(Mode::Instance, 1)], || {
        Err("逾時".into())
    });
    assert!(failed
        .as_deref()
        .is_some_and(|message| message.contains("逾時")));
}

#[test]
fn cpu_startup_skips_vram_probe() {
    assert!(
        startup_vram_warning(RuntimeEp::Cpu, &[(Mode::Instance, 1)], || panic!(
            "CPU 探測 GPU"
        ))
        .is_none()
    );
}
