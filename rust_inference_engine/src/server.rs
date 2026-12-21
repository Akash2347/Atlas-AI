use crate::contracts::{
    CancelResponse, ErrorCategory, HealthResponse, InferenceRequest, InferenceResponse,
    ProviderCheckResponse, ProviderKind, ProviderMetricsSnapshot, ReadinessResponse,
    RequestStatusResponse, CONTRACT_VERSION,
};
use crate::engine::InferenceEngine;
use crate::error::EngineError;
use axum::extract::{DefaultBodyLimit, Path, Request, State};
use axum::http::{HeaderMap, StatusCode};
use axum::middleware::{self, Next};
use axum::response::sse::{Event, KeepAlive, Sse};
use axum::response::{IntoResponse, Response};
use axum::routing::{get, post};
use axum::{Json, Router};
use futures_util::StreamExt;
use std::collections::HashMap;
use std::convert::Infallible;
use std::sync::Arc;
use tokio_stream::wrappers::ReceiverStream;

/// Constant-time string comparison for internal shared service authentication.
fn constant_time_eq(a: &[u8], b: &[u8]) -> bool {
    if a.len() != b.len() {
        return false;
    }
    let mut diff = 0u8;
    for (&x, &y) in a.iter().zip(b.iter()) {
        diff |= x ^ y;
    }
    diff == 0
}

fn extract_token(headers: &HeaderMap) -> Option<&str> {
    if let Some(h) = headers
        .get("x-atlas-internal-token")
        .and_then(|v| v.to_str().ok())
    {
        return Some(h.trim());
    }
    headers
        .get("authorization")
        .and_then(|v| v.to_str().ok())
        .and_then(|v| v.strip_prefix("Bearer ").or_else(|| v.strip_prefix("bearer ")))
        .map(|s| s.trim())
}

async fn require_internal_auth(
    State(engine): State<Arc<InferenceEngine>>,
    req: Request,
    next: Next,
) -> Response {
    let expected = engine.config.internal_auth_token.as_bytes();
    match extract_token(req.headers()) {
        Some(provided) if constant_time_eq(provided.as_bytes(), expected) => next.run(req).await,
        _ => EngineError::new(
            ErrorCategory::AuthenticationFailed,
            "Invalid or missing internal service authentication token",
            "runtime",
            "auth",
        )
        .into_response(),
    }
}

async fn health_handler() -> Json<HealthResponse> {
    Json(HealthResponse {
        status: "ok".to_string(),
        service: "atlas-inference-engine".to_string(),
        contract_version: CONTRACT_VERSION.to_string(),
    })
}

async fn ready_handler(State(engine): State<Arc<InferenceEngine>>) -> Json<ReadinessResponse> {
    Json(engine.readiness())
}

async fn generate_handler(
    State(engine): State<Arc<InferenceEngine>>,
    Json(req): Json<InferenceRequest>,
) -> Result<Json<InferenceResponse>, EngineError> {
    let resp = engine.execute(req, false).await?;
    Ok(Json(resp))
}

async fn generate_json_handler(
    State(engine): State<Arc<InferenceEngine>>,
    Json(req): Json<InferenceRequest>,
) -> Result<Json<InferenceResponse>, EngineError> {
    let resp = engine.execute(req, true).await?;
    Ok(Json(resp))
}

async fn stream_handler(
    State(engine): State<Arc<InferenceEngine>>,
    Json(req): Json<InferenceRequest>,
) -> Result<Sse<impl futures_util::Stream<Item = Result<Event, Infallible>>>, EngineError> {
    let (_req_id, rx) = engine.start_stream(req).await?;
    let stream = ReceiverStream::new(rx).map(|chunk| {
        let ev_name = if chunk.error.is_some() {
            "error"
        } else if chunk.done {
            "done"
        } else {
            "chunk"
        };
        let payload = serde_json::to_string(&chunk).unwrap_or_else(|_| "{}".to_string());
        Ok(Event::default().event(ev_name).data(payload))
    });
    Ok(Sse::new(stream).keep_alive(KeepAlive::default()))
}

async fn cancel_handler(
    State(engine): State<Arc<InferenceEngine>>,
    Path(request_id): Path<String>,
) -> Json<CancelResponse> {
    Json(engine.cancel(&request_id, "explicit_client_cancel"))
}

async fn status_handler(
    State(engine): State<Arc<InferenceEngine>>,
    Path(request_id): Path<String>,
) -> Result<Json<RequestStatusResponse>, StatusCode> {
    engine
        .status(&request_id)
        .map(Json)
        .ok_or(StatusCode::NOT_FOUND)
}

async fn metrics_handler(
    State(engine): State<Arc<InferenceEngine>>,
) -> Json<HashMap<String, ProviderMetricsSnapshot>> {
    Json(engine.metrics())
}

async fn provider_check_handler(
    State(engine): State<Arc<InferenceEngine>>,
    Path(provider): Path<String>,
) -> Result<Json<ProviderCheckResponse>, EngineError> {
    let kind = match provider.trim().to_ascii_lowercase().as_str() {
        "amd" => ProviderKind::Amd,
        "gemini" => ProviderKind::Gemini,
        "qwen" | "ollama" => ProviderKind::Qwen,
        _ => {
            return Err(EngineError::new(
                ErrorCategory::InvalidRequest,
                format!("Unsupported provider: {provider}"),
                &provider,
                "check",
            ));
        }
    };
    Ok(Json(engine.check_provider(kind).await))
}

pub fn build_router(engine: Arc<InferenceEngine>) -> Router {
    let max_body = engine.config.max_request_body_bytes;
    let protected = Router::new()
        .route("/v1/generate", post(generate_handler))
        .route("/v1/generate_json", post(generate_json_handler))
        .route("/v1/stream", post(stream_handler))
        .route("/v1/cancel/{request_id}", post(cancel_handler))
        .route("/v1/status/{request_id}", get(status_handler))
        .route("/v1/metrics", get(metrics_handler))
        .route("/v1/providers/{provider}/check", post(provider_check_handler))
        .layer(middleware::from_fn_with_state(
            Arc::clone(&engine),
            require_internal_auth,
        ));

    Router::new()
        .route("/health", get(health_handler))
        .route("/ready", get(ready_handler))
        .merge(protected)
        .layer(DefaultBodyLimit::max(max_body))
        .with_state(engine)
}
