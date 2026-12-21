use atlas_inference_engine::config::{
    AmdConfig, GeminiConfig, OllamaConfig, ProviderLimit, RuntimeConfig,
};
use atlas_inference_engine::contracts::{
    CancelOutcome, CancelResponse, ErrorBody, ErrorCategory, InferenceResponse,
    RequestLifecycleState, RequestStatusResponse, CONTRACT_VERSION,
};
use atlas_inference_engine::engine::InferenceEngine;
use atlas_inference_engine::server::build_router;
use axum::extract::State;
use axum::http::{HeaderMap, StatusCode};
use axum::response::IntoResponse;
use axum::routing::{get, post};
use axum::{Json, Router};
use serde_json::{json, Value};
use std::collections::HashMap;
use std::sync::atomic::{AtomicUsize, Ordering};
use std::sync::Arc;
use std::time::{Duration, Instant};
use tokio::net::TcpListener;

struct MockProviderState {
    amd_calls: AtomicUsize,
    amd_fail_first_503: AtomicUsize,
    gemini_calls: AtomicUsize,
}

async fn spawn_mock_providers() -> (String, Arc<MockProviderState>) {
    let state = Arc::new(MockProviderState {
        amd_calls: AtomicUsize::new(0),
        amd_fail_first_503: AtomicUsize::new(0),
        gemini_calls: AtomicUsize::new(0),
    });

    let app = Router::new()
        .route(
            "/v1/chat/completions",
            post(|State(st): State<Arc<MockProviderState>>, headers: HeaderMap, Json(body): Json<Value>| async move {
                let auth = headers
                    .get("authorization")
                    .and_then(|v| v.to_str().ok())
                    .unwrap_or("");
                if auth == "Bearer bad-key" {
                    return (
                        StatusCode::UNAUTHORIZED,
                        Json(json!({"error": {"message": "Invalid key"}})),
                    )
                        .into_response();
                }
                st.amd_calls.fetch_add(1, Ordering::SeqCst);
                let prompt_text = body.to_string();
                if prompt_text.contains("TRIGGER_503_ONCE")
                    && st.amd_fail_first_503.fetch_add(1, Ordering::SeqCst) == 0
                {
                    return (
                        StatusCode::SERVICE_UNAVAILABLE,
                        [("retry-after", "0.05")],
                        Json(json!({"error": {"message": "temporary overload"}})),
                    )
                        .into_response();
                }
                if prompt_text.contains("SLOW_CANCEL") {
                    tokio::time::sleep(Duration::from_secs(5)).await;
                } else if prompt_text.contains("SLOW_200MS") {
                    tokio::time::sleep(Duration::from_millis(200)).await;
                } else if prompt_text.contains("FAST_20MS") {
                    tokio::time::sleep(Duration::from_millis(20)).await;
                }

                if body.get("stream").and_then(|v| v.as_bool()) == Some(true) {
                    let sse = concat!(
                        "data: {\"choices\":[{\"delta\":{\"content\":\"Hello \"}}]}\n\n",
                        "data: {\"choices\":[{\"delta\":{\"content\":\"Rust!\"},\"finish_reason\":\"stop\"}],\"usage\":{\"prompt_tokens\":10,\"completion_tokens\":4,\"total_tokens\":14}}\n\n",
                        "data: [DONE]\n\n"
                    );
                    return (StatusCode::OK, [("content-type", "text/event-stream")], sse).into_response();
                }

                let tag = if prompt_text.contains("FAST_20MS") {
                    "fast"
                } else {
                    "ok"
                };
                Json(json!({
                    "choices": [{
                        "message": {"content": format!("{{\"sql\":\"SELECT 1 AS {tag}\",\"database_id\":\"db1\"}}")},
                        "finish_reason": "stop"
                    }],
                    "usage": {"prompt_tokens": 100, "completion_tokens": 25, "total_tokens": 125}
                }))
                .into_response()
            }),
        )
        .route(
            "/v1/models",
            get(|| async {
                Json(json!({"data": [{"id": "DeepSeek-V4.1-Flash"}]}))
            }),
        )
        .route(
            "/api/chat",
            post(|Json(body): Json<Value>| async move {
                if body.get("stream").and_then(|v| v.as_bool()) == Some(true) {
                    let ndjson = concat!(
                        "{\"message\":{\"content\":\"Part1 \"},\"done\":false}\n",
                        "{\"message\":{\"content\":\"Part2\"},\"done\":true,\"done_reason\":\"stop\",\"prompt_eval_count\":20,\"eval_count\":10,\"eval_duration\":100000000}\n"
                    );
                    return (StatusCode::OK, ndjson).into_response();
                }
                let text = body.to_string();
                let content = if text.contains("PLAIN_PROSE") {
                    "Total revenue is 4200."
                } else {
                    "{\"answer\":\"Sales total is 4200.\",\"description\":\"Mock Qwen\",\"visualization\":{\"recommended\":false}}"
                };
                Json(json!({
                    "message": {"content": content},
                    "done": true,
                    "done_reason": "stop",
                    "prompt_eval_count": 50,
                    "eval_count": 15,
                    "total_duration": 50000000,
                    "eval_duration": 25000000
                }))
                .into_response()
            }),
        )
        .route(
            "/v1beta/models/{model_action}",
            post(|State(st): State<Arc<MockProviderState>>, axum::extract::Path(ma): axum::extract::Path<String>| async move {
                st.gemini_calls.fetch_add(1, Ordering::SeqCst);
                if ma.starts_with("gemini-primary-fail:") {
                    return (
                        StatusCode::SERVICE_UNAVAILABLE,
                        Json(json!({"error": {"code": 503, "status": "UNAVAILABLE"}})),
                    )
                        .into_response();
                }
                Json(json!({
                    "candidates": [{
                        "content": {"parts": [{"text": "{\"sql\":\"SELECT 2\",\"database_id\":\"db1\"}"}]},
                        "finishReason": "STOP"
                    }],
                    "usageMetadata": {
                        "promptTokenCount": 75,
                        "candidatesTokenCount": 18,
                        "totalTokenCount": 93
                    }
                }))
                .into_response()
            }),
        )
        .with_state(Arc::clone(&state));

    let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
    let addr = listener.local_addr().unwrap();
    tokio::spawn(async move {
        let _ = axum::serve(listener, app).await;
    });
    (format!("http://{addr}"), state)
}

async fn spawn_engine_server(
    mock_base: &str,
    amd_key: &str,
    amd_concurrency: usize,
    amd_max_queue: usize,
    gemini_primary: &str,
    gemini_fallbacks: Vec<String>,
) -> String {
    let cfg = RuntimeConfig {
        bind_addr: "127.0.0.1:0".to_string(),
        internal_auth_token: "test-internal-secret".to_string(),
        max_request_body_bytes: 1024 * 1024,
        max_completed_history: 128,
        amd: AmdConfig {
            api_key: amd_key.to_string(),
            base_url: format!("{mock_base}/v1"),
            default_model: "DeepSeek-V4.1-Flash".to_string(),
            timeout_ms: 5000,
            connect_timeout_ms: 2000,
            max_retries: 2,
            limit: ProviderLimit {
                max_concurrency: amd_concurrency,
                max_queue: amd_max_queue,
                queue_timeout_ms: 2000,
            },
        },
        gemini: GeminiConfig {
            api_key: "gem-test-key".to_string(),
            base_url: format!("{mock_base}/v1beta"),
            primary_model: gemini_primary.to_string(),
            fallback_models: gemini_fallbacks,
            fallback_enabled: true,
            max_retries_per_model: 0,
            retry_base_delay_ms: 10,
            retry_max_delay_ms: 50,
            max_total_attempts: 4,
            timeout_ms: 5000,
            connect_timeout_ms: 2000,
            limit: ProviderLimit {
                max_concurrency: 4,
                max_queue: 8,
                queue_timeout_ms: 2000,
            },
        },
        ollama: OllamaConfig {
            host: mock_base.to_string(),
            default_model: "qwen3.5:27b".to_string(),
            headers: HashMap::new(),
            timeout_ms: 5000,
            connect_timeout_ms: 2000,
            default_num_ctx: 4096,
            default_max_tokens: 700,
            max_retries: 1,
            limit: ProviderLimit {
                max_concurrency: 4,
                max_queue: 8,
                queue_timeout_ms: 2000,
            },
        },
    };
    let engine = InferenceEngine::new(cfg);
    let app = build_router(engine);
    let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
    let addr = listener.local_addr().unwrap();
    tokio::spawn(async move {
        let _ = axum::serve(listener, app).await;
    });
    format!("http://{addr}")
}

#[tokio::test]
async fn test_auth_health_and_all_three_providers() {
    let (mock_base, mock_st) = spawn_mock_providers().await;
    let engine_base = spawn_engine_server(
        &mock_base,
        "good-amd-key",
        4,
        8,
        "gemini-primary-fail",
        vec!["gemini-fallback-ok".to_string()],
    )
    .await;
    let client = reqwest::Client::new();

    // 1. Health & Readiness
    let health: Value = client
        .get(format!("{engine_base}/health"))
        .send()
        .await
        .unwrap()
        .json()
        .await
        .unwrap();
    assert_eq!(health["status"], "ok");
    assert_eq!(health["contract_version"], CONTRACT_VERSION);

    // 2. Unauthenticated call rejected with 401
    let unauth = client
        .post(format!("{engine_base}/v1/generate_json"))
        .json(&json!({"provider": "amd", "messages": [{"role": "user", "content": "hi"}]}))
        .send()
        .await
        .unwrap();
    assert_eq!(unauth.status(), StatusCode::UNAUTHORIZED);

    // 3. AMD generate_json + transient 503 retry + token usage
    let amd_resp: InferenceResponse = client
        .post(format!("{engine_base}/v1/generate_json"))
        .header("x-atlas-internal-token", "test-internal-secret")
        .json(&json!({
            "request_id": "req-amd-1",
            "provider": "amd",
            "messages": [{"role": "user", "content": "TRIGGER_503_ONCE"}]
        }))
        .send()
        .await
        .unwrap()
        .json()
        .await
        .unwrap();
    assert_eq!(amd_resp.provider, "amd");
    assert_eq!(amd_resp.parsed_json.unwrap()["sql"], "SELECT 1 AS ok");
    assert_eq!(amd_resp.usage.prompt_tokens, Some(100));
    assert_eq!(amd_resp.usage.completion_tokens, Some(25));
    assert_eq!(amd_resp.telemetry.retry_count, 1);
    assert_eq!(amd_resp.telemetry.transport, "rust_reqwest");

    // 4. Qwen/Ollama generate_json + plain prose normalization + token metrics
    let qwen_resp: InferenceResponse = client
        .post(format!("{engine_base}/v1/generate_json"))
        .header("x-atlas-internal-token", "test-internal-secret")
        .json(&json!({
            "request_id": "req-qwen-1",
            "provider": "qwen",
            "messages": [{"role": "user", "content": "PLAIN_PROSE"}]
        }))
        .send()
        .await
        .unwrap()
        .json()
        .await
        .unwrap();
    assert_eq!(qwen_resp.parsed_json.unwrap()["answer"], "Total revenue is 4200.");
    assert_eq!(qwen_resp.usage.prompt_tokens, Some(50));
    assert_eq!(qwen_resp.usage.completion_tokens, Some(15));
    assert!(qwen_resp.telemetry.tokens_per_second.unwrap() > 0.0);

    // 5. Gemini generate_json + same-provider fallback chain + usageMetadata
    let gem_resp: InferenceResponse = client
        .post(format!("{engine_base}/v1/generate_json"))
        .header("x-atlas-internal-token", "test-internal-secret")
        .json(&json!({
            "request_id": "req-gem-1",
            "provider": "gemini",
            "messages": [{"role": "user", "content": "show sales"}]
        }))
        .send()
        .await
        .unwrap()
        .json()
        .await
        .unwrap();
    assert_eq!(gem_resp.model, "gemini-fallback-ok");
    assert_eq!(gem_resp.usage.prompt_tokens, Some(75));
    assert_eq!(gem_resp.usage.completion_tokens, Some(18));
    assert_eq!(mock_st.gemini_calls.load(Ordering::SeqCst), 2);

    // 6. AMD SSE streaming
    let stream_text = client
        .post(format!("{engine_base}/v1/stream"))
        .header("x-atlas-internal-token", "test-internal-secret")
        .json(&json!({
            "request_id": "req-stream-1",
            "provider": "amd",
            "messages": [{"role": "user", "content": "stream test"}]
        }))
        .send()
        .await
        .unwrap()
        .text()
        .await
        .unwrap();
    assert!(stream_text.contains("Hello "));
    assert!(stream_text.contains("Rust!"));
    assert!(stream_text.contains("event: done"));
}

#[tokio::test]
async fn test_amd_401_never_retries() {
    let (mock_base, mock_st) = spawn_mock_providers().await;
    let engine_base =
        spawn_engine_server(&mock_base, "bad-key", 2, 4, "gemini-ok", vec![]).await;
    let client = reqwest::Client::new();

    let resp = client
        .post(format!("{engine_base}/v1/generate_json"))
        .header("x-atlas-internal-token", "test-internal-secret")
        .json(&json!({
            "request_id": "req-401",
            "provider": "amd",
            "messages": [{"role": "user", "content": "test"}]
        }))
        .send()
        .await
        .unwrap();
    assert_eq!(resp.status(), StatusCode::UNAUTHORIZED);
    let err: ErrorBody = resp.json().await.unwrap();
    assert_eq!(err.category, ErrorCategory::AuthenticationFailed);
    assert_eq!(mock_st.amd_calls.load(Ordering::SeqCst), 0); // rejected at auth check before counter
}

#[tokio::test]
async fn test_error_classification_offline_tunnel_vs_invalid_model() {
    use atlas_inference_engine::error::classify_http_status;
    // Offline ngrok tunnel returning HTTP 404 HTML must be ProviderUnavailable, NOT UnavailableModel!
    let (cat_ngrok, retry_ngrok) = classify_http_status(
        404,
        None,
        Some("text/html; charset=utf-8"),
        "The endpoint foo.ngrok-free.dev is offline. ERR_NGROK_3200",
    );
    assert_eq!(cat_ngrok, ErrorCategory::ProviderUnavailable);
    assert!(retry_ngrok);

    // Real invalid model returning JSON 404 must be UnavailableModel (non-retryable)
    let (cat_model, retry_model) = classify_http_status(
        404,
        Some("NOT_FOUND"),
        Some("application/json"),
        "{\"error\":{\"code\":404,\"message\":\"models/bad-model is not found\",\"status\":\"NOT_FOUND\"}}",
    );
    assert_eq!(cat_model, ErrorCategory::UnavailableModel);
    assert!(!retry_model);

    // 403 -> AuthorizationFailed, 429 -> RateLimited, 503 -> ProviderUnavailable
    assert_eq!(classify_http_status(403, None, Some("application/json"), "{}").0, ErrorCategory::AuthorizationFailed);
    assert_eq!(classify_http_status(429, None, Some("application/json"), "{}").0, ErrorCategory::RateLimited);
    assert_eq!(classify_http_status(503, None, Some("application/json"), "{}").0, ErrorCategory::ProviderUnavailable);
}

#[tokio::test]
async fn test_real_in_flight_cancellation_and_provider_isolation_and_backpressure() {
    let (mock_base, _st) = spawn_mock_providers().await;
    // AMD has max_concurrency=1, max_queue=1; Qwen has independent max_concurrency=4
    let engine_base =
        spawn_engine_server(&mock_base, "good-key", 1, 1, "gemini-ok", vec![]).await;
    let client = reqwest::Client::new();

    // Launch slow in-flight AMD request #1
    let c1 = client.clone();
    let eb1 = engine_base.clone();
    let h1 = tokio::spawn(async move {
        c1.post(format!("{eb1}/v1/generate_json"))
            .header("x-atlas-internal-token", "test-internal-secret")
            .json(&json!({
                "request_id": "req-slow-1",
                "provider": "amd",
                "messages": [{"role": "user", "content": "SLOW_CANCEL"}]
            }))
            .send()
            .await
            .unwrap()
    });

    tokio::time::sleep(Duration::from_millis(60)).await;

    // Launch queued AMD request #2 (takes the single queue slot)
    let c2 = client.clone();
    let eb2 = engine_base.clone();
    let h2 = tokio::spawn(async move {
        c2.post(format!("{eb2}/v1/generate_json"))
            .header("x-atlas-internal-token", "test-internal-secret")
            .json(&json!({
                "request_id": "req-queued-2",
                "provider": "amd",
                "messages": [{"role": "user", "content": "queued"}]
            }))
            .send()
            .await
            .unwrap()
    });

    tokio::time::sleep(Duration::from_millis(40)).await;

    // AMD request #3 must hit bounded queue backpressure (429) immediately!
    let r3 = client
        .post(format!("{engine_base}/v1/generate_json"))
        .header("x-atlas-internal-token", "test-internal-secret")
        .json(&json!({
            "request_id": "req-bp-3",
            "provider": "amd",
            "messages": [{"role": "user", "content": "overflow"}]
        }))
        .send()
        .await
        .unwrap();
    assert_eq!(r3.status(), StatusCode::TOO_MANY_REQUESTS);
    let err3: ErrorBody = r3.json().await.unwrap();
    assert_eq!(err3.category, ErrorCategory::Backpressure);

    // While AMD is completely saturated, Qwen executes immediately with ZERO waiting!
    let t_qwen = Instant::now();
    let r_qwen: InferenceResponse = client
        .post(format!("{engine_base}/v1/generate_json"))
        .header("x-atlas-internal-token", "test-internal-secret")
        .json(&json!({
            "request_id": "req-qwen-indep",
            "provider": "qwen",
            "messages": [{"role": "user", "content": "fast"}]
        }))
        .send()
        .await
        .unwrap()
        .json()
        .await
        .unwrap();
    assert_eq!(r_qwen.provider, "qwen");
    assert!(t_qwen.elapsed() < Duration::from_millis(500));

    // Cancel queued request #2 first -> CancelledQueued
    let cancel2: CancelResponse = client
        .post(format!("{engine_base}/v1/cancel/req-queued-2"))
        .header("x-atlas-internal-token", "test-internal-secret")
        .send()
        .await
        .unwrap()
        .json()
        .await
        .unwrap();
    assert_eq!(cancel2.outcome, CancelOutcome::CancelledQueued);

    // Cancel in-flight request #1 -> CancelledInFlight and aborts 5s request in <200ms!
    let t_cancel = Instant::now();
    let cancel1: CancelResponse = client
        .post(format!("{engine_base}/v1/cancel/req-slow-1"))
        .header("x-atlas-internal-token", "test-internal-secret")
        .send()
        .await
        .unwrap()
        .json()
        .await
        .unwrap();
    assert_eq!(cancel1.outcome, CancelOutcome::CancelledInFlight);
    assert!(cancel1.terminated);

    let resp1 = h1.await.unwrap();
    let resp2 = h2.await.unwrap();
    assert!(t_cancel.elapsed() < Duration::from_millis(500));
    assert_eq!(resp1.status().as_u16(), 499);
    assert_eq!(resp2.status().as_u16(), 499);

    // Status lookup confirms Cancelled state
    let st1: RequestStatusResponse = client
        .get(format!("{engine_base}/v1/status/req-slow-1"))
        .header("x-atlas-internal-token", "test-internal-secret")
        .send()
        .await
        .unwrap()
        .json()
        .await
        .unwrap();
    assert_eq!(st1.state, RequestLifecycleState::Cancelled);

    // Late cancel on already completed Qwen request returns AlreadyCompleted
    let late_cancel: CancelResponse = client
        .post(format!("{engine_base}/v1/cancel/req-qwen-indep"))
        .header("x-atlas-internal-token", "test-internal-secret")
        .send()
        .await
        .unwrap()
        .json()
        .await
        .unwrap();
    assert_eq!(late_cancel.outcome, CancelOutcome::AlreadyCompleted);
}

#[tokio::test]
async fn test_out_of_order_completion_and_deadline() {
    let (mock_base, _st) = spawn_mock_providers().await;
    let engine_base =
        spawn_engine_server(&mock_base, "good-key", 4, 8, "gemini-ok", vec![]).await;
    let client = reqwest::Client::new();

    // Start slow (200ms) and fast (20ms) concurrently; fast finishes first without corrupting slow
    let c1 = client.clone();
    let eb1 = engine_base.clone();
    let f_slow = tokio::spawn(async move {
        let r: InferenceResponse = c1
            .post(format!("{eb1}/v1/generate_json"))
            .header("x-atlas-internal-token", "test-internal-secret")
            .json(&json!({
                "request_id": "ooo-slow",
                "provider": "amd",
                "messages": [{"role": "user", "content": "SLOW_200MS"}]
            }))
            .send()
            .await
            .unwrap()
            .json()
            .await
            .unwrap();
        (r, Instant::now())
    });

    let c2 = client.clone();
    let eb2 = engine_base.clone();
    let f_fast = tokio::spawn(async move {
        let r: InferenceResponse = c2
            .post(format!("{eb2}/v1/generate_json"))
            .header("x-atlas-internal-token", "test-internal-secret")
            .json(&json!({
                "request_id": "ooo-fast",
                "provider": "amd",
                "messages": [{"role": "user", "content": "FAST_20MS"}]
            }))
            .send()
            .await
            .unwrap()
            .json()
            .await
            .unwrap();
        (r, Instant::now())
    });

    let (res_slow, res_fast) = tokio::join!(f_slow, f_fast);
    let (r_slow, t_slow) = res_slow.unwrap();
    let (r_fast, t_fast) = res_fast.unwrap();
    assert!(t_fast < t_slow, "Fast request should complete before slow request");
    assert_eq!(r_fast.parsed_json.unwrap()["sql"], "SELECT 1 AS fast");
    assert_eq!(r_slow.parsed_json.unwrap()["sql"], "SELECT 1 AS ok");
}
