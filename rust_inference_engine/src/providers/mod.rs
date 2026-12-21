pub mod amd;
pub mod gemini;
pub mod ollama;

use crate::contracts::{ErrorCategory, InferenceChunk, TokenUsage};
use crate::error::{classify_http_status, EngineError};
use reqwest::Response;
use std::future::Future;
use std::time::{Duration, Instant};
use tokio::sync::mpsc;
use tokio_util::sync::CancellationToken;

#[derive(Debug, Clone)]
pub struct ProviderOutput {
    pub model: String,
    pub content: String,
    pub usage: TokenUsage,
    pub finish_reason: Option<String>,
    pub retry_count: u32,
    pub provider_latency_ms: f64,
    pub ttft_ms: Option<f64>,
    pub tokens_per_second: Option<f64>,
    pub ollama_total_ms: Option<f64>,
    pub ollama_load_ms: Option<f64>,
    pub ollama_prompt_eval_ms: Option<f64>,
    pub ollama_eval_ms: Option<f64>,
}

pub type StreamSender = mpsc::Sender<InferenceChunk>;

/// Execute an async HTTP future with real `tokio::select!` cancellation & deadline abortion.
/// Dropping the `reqwest` future immediately aborts the underlying TCP/HTTP socket read.
pub async fn run_cancellable<F, T>(
    fut: F,
    cancel: &CancellationToken,
    timeout: Duration,
    deadline: Option<Instant>,
    provider: &str,
    model: &str,
    request_id: &str,
    correlation_id: &str,
) -> Result<T, EngineError>
where
    F: Future<Output = Result<T, reqwest::Error>>,
{
    let effective = match deadline {
        Some(dl) => {
            let rem = dl.saturating_duration_since(Instant::now());
            if rem.is_zero() {
                return Err(EngineError::new(
                    ErrorCategory::DeadlineExceeded,
                    "Request deadline exceeded before upstream call",
                    provider,
                    model,
                )
                .with_ids(request_id, correlation_id));
            }
            rem.min(timeout)
        }
        None => timeout,
    };

    tokio::select! {
        biased;
        _ = cancel.cancelled() => {
            Err(EngineError::new(
                ErrorCategory::Cancelled,
                "Request cancelled in flight",
                provider,
                model,
            ).with_ids(request_id, correlation_id))
        }
        _ = tokio::time::sleep(effective) => {
            let is_deadline = deadline
                .map(|dl| Instant::now() >= dl)
                .unwrap_or(false);
            let cat = if is_deadline {
                ErrorCategory::DeadlineExceeded
            } else {
                ErrorCategory::Timeout
            };
            Err(EngineError::new(
                cat,
                format!("{provider} request timed out"),
                provider,
                model,
            ).with_ids(request_id, correlation_id).with_retryable(!is_deadline))
        }
        res = fut => {
            res.map_err(|err| {
                let (cat, kind, retryable) = if err.is_timeout() {
                    (ErrorCategory::Timeout, "timeout", true)
                } else if err.is_connect() {
                    (ErrorCategory::ProviderUnavailable, "connect", true)
                } else if err.is_decode() {
                    (ErrorCategory::InvalidOutput, "decode", false)
                } else if err.is_body() {
                    (ErrorCategory::TransportError, "body", true)
                } else if err.is_request() {
                    (ErrorCategory::TransportError, "request", true)
                } else {
                    (ErrorCategory::TransportError, "transport", true)
                };
                // Strip any query string from embedded URLs (e.g. Gemini ?key=...) before logging.
                let sanitized = sanitize_reqwest_error(&err);
                tracing::error!(
                    request_id = %request_id,
                    correlation_id = %correlation_id,
                    provider = %provider,
                    model = %model,
                    category = %cat.as_str(),
                    transport_kind = %kind,
                    detail = %sanitized,
                    "PROVIDER_TRANSPORT_FAILURE"
                );
                EngineError::new(
                    cat,
                    format!("{provider} {} ({kind})", cat.as_str()),
                    provider,
                    model,
                )
                .with_ids(request_id, correlation_id)
                .with_retryable(retryable)
            })
        }
    }
}

fn sanitize_reqwest_error(err: &reqwest::Error) -> String {
    let mut parts: Vec<String> = Vec::new();
    let msg = strip_url_query(&err.to_string());
    if !msg.is_empty() {
        parts.push(msg);
    }
    let mut source = std::error::Error::source(err);
    let mut depth = 0usize;
    while let Some(s) = source {
        if depth >= 4 {
            break;
        }
        parts.push(strip_url_query(&s.to_string()));
        source = s.source();
        depth += 1;
    }
    let joined = parts.join(" | ");
    if joined.len() > 360 {
        format!("{}...", &joined[..360])
    } else {
        joined
    }
}

fn strip_url_query(input: &str) -> String {
    let mut out = String::with_capacity(input.len());
    let mut chars = input.chars().peekable();
    while let Some(c) = chars.next() {
        if c == '?' {
            out.push_str("?[REDACTED]");
            while let Some(&nc) = chars.peek() {
                if nc.is_whitespace() || nc == ')' || nc == '"' || nc == '\'' {
                    break;
                }
                chars.next();
            }
        } else {
            out.push(c);
        }
    }
    out
}

/// Sleep for `delay` while immediately aborting on cancellation or deadline expiry.
pub async fn cancellable_sleep(
    delay: Duration,
    cancel: &CancellationToken,
    deadline: Option<Instant>,
    provider: &str,
    model: &str,
    request_id: &str,
    correlation_id: &str,
) -> Result<(), EngineError> {
    if delay.is_zero() {
        if cancel.is_cancelled() {
            return Err(EngineError::new(
                ErrorCategory::Cancelled,
                "Request cancelled during retry backoff",
                provider,
                model,
            )
            .with_ids(request_id, correlation_id));
        }
        return Ok(());
    }
    if let Some(dl) = deadline {
        if Instant::now() + delay >= dl {
            return Err(EngineError::new(
                ErrorCategory::DeadlineExceeded,
                "Request deadline insufficient for retry backoff",
                provider,
                model,
            )
            .with_ids(request_id, correlation_id));
        }
    }
    tokio::select! {
        biased;
        _ = cancel.cancelled() => {
            Err(EngineError::new(
                ErrorCategory::Cancelled,
                "Request cancelled during retry backoff",
                provider,
                model,
            ).with_ids(request_id, correlation_id))
        }
        _ = tokio::time::sleep(delay) => Ok(()),
    }
}

/// Parse HTTP error status + Retry-After + provider_code cleanly without leaking raw secrets.
pub async fn map_http_error(
    resp: Response,
    provider: &str,
    model: &str,
    request_id: &str,
    correlation_id: &str,
    secrets: &[String],
) -> EngineError {
    let status = resp.status().as_u16();
    let content_type = resp
        .headers()
        .get("content-type")
        .and_then(|v| v.to_str().ok())
        .map(|s| s.to_string());
    let retry_after = resp
        .headers()
        .get("retry-after")
        .and_then(|v| v.to_str().ok())
        .and_then(|s| s.trim().parse::<f64>().ok())
        .map(|v| v.max(0.0));
    let raw_body = resp.text().await.unwrap_or_default();
    let provider_code = serde_json::from_str::<serde_json::Value>(&raw_body)
        .ok()
        .and_then(|v| {
            v.get("error")
                .and_then(|e| e.get("status").or_else(|| e.get("code")))
                .and_then(|c| c.as_str().map(|s| s.to_string()).or_else(|| c.as_i64().map(|n| n.to_string())))
        });
    let (category, retryable) = classify_http_status(
        status,
        provider_code.as_deref(),
        content_type.as_deref(),
        &raw_body,
    );
    let redacted = crate::error::redact_secrets(&raw_body, secrets);
    tracing::error!(
        request_id = %request_id,
        correlation_id = %correlation_id,
        provider = %provider,
        model = %model,
        status_code = status,
        category = %category.as_str(),
        provider_code = ?provider_code,
        detail = %redacted,
        "MODEL_GATEWAY_FAILURE"
    );
    EngineError::new(
        category,
        format!("{provider} request failed ({})", category.as_str()),
        provider,
        model,
    )
    .with_ids(request_id, correlation_id)
    .with_retryable(retryable)
    .with_status(status)
    .with_provider_code(provider_code)
    .with_retry_after(retry_after)
}
