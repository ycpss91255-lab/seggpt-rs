use axum::{
    http::StatusCode,
    routing::{get, post},
    Json, Router,
};
use serde_json::json;
use tokio::net::TcpListener;

fn router() -> Router {
    Router::new()
        .route("/healthz", get(|| async { Json(json!({"status": "ok"})) }))
        .route("/infer", post(|| async { StatusCode::NOT_IMPLEMENTED }))
}

#[tokio::main]
async fn main() -> std::io::Result<()> {
    let bind = std::env::var("SEGGPT_HTTP_BIND").unwrap_or_else(|_| "0.0.0.0:8888".into());
    axum::serve(TcpListener::bind(bind).await?, router()).await
}

#[cfg(test)]
#[path = "seggpt-http/tests.rs"]
mod tests;
