use crate::contracts::{ErrorBody, ErrorCategory, CONTRACT_VERSION};
use axum::http::StatusCode;
use axum::response::{IntoResponse, Response};
use axum::Json;

#[derive(Debug, Clone)]
pub struct EngineError {
    pub category: ErrorCategory,
    pub message: String,
    pub provider: String,
    pub model: String,
    pub request_id: String,
    pub correlation_id: String,
    pub retryable: bool,
    pub status_code: Option<u16>,
    pub provider_code: Option<String>,
    pub retry_after_s: Option<f64>,
    pub attempted_models: Vec<String>,
}

impl EngineError {
    pub fn new(
        category: ErrorCategory,
        message: impl Into<String>,
        provider: impl Into<String>,
        model: impl Into<String>,
    ) -> Self {
        Self {
            category,
            message: message.into(),
            provider: provider.into(),
            model: model.into(),
            request_id: String::new(),
            correlation_id: String::new(),
            retryable: false,
            status_code: None,
            provider_code: None,
            retry_after_s: None,
            attempted_models: Vec::new(),
        }
    }

    pub fn with_ids(mut self, request_id: &str, correlation_id: &str) -> Self {
        self.request_id = request_id.to_string();
        self.correlation_id = correlation_id.to_string();
        self
    }

    pub fn with_retryable(mut self, retryable: bool) -> Self {
        self.retryable = retryable;
        self
    }

    pub fn with_status(mut self, status_code: u16) -> Self {
        self.status_code = Some(status_code);
        self
    }

    pub fn with_provider_code(mut self, code: Option<String>) -> Self {
        self.provider_code = code;
        self
    }

    pub fn with_retry_after(mut self, retry_after_s: Option<f64>) -> Self {
        self.retry_after_s = retry_after_s;
        self
    }

    pub fn with_attempted_models(mut self, models: Vec<String>) -> Self {
        self.attempted_models = models;
        self
    }

    pub fn http_status(&self) -> StatusCode {
        match self.category {
            ErrorCategory::AuthenticationFailed => StatusCode::UNAUTHORIZED,
            ErrorCategory::AuthorizationFailed => StatusCode::FORBIDDEN,
            ErrorCategory::InvalidRequest | ErrorCategory::UnsupportedCapability => {
                StatusCode::BAD_REQUEST
            }
            ErrorCategory::Configuration | ErrorCategory::ProviderUnavailable => {
                StatusCode::SERVICE_UNAVAILABLE
            }
            ErrorCategory::RateLimited | ErrorCategory::Backpressure => {
                StatusCode::TOO_MANY_REQUESTS
            }
            ErrorCategory::QuotaExhaustion => StatusCode::PAYMENT_REQUIRED,
            ErrorCategory::Timeout | ErrorCategory::DeadlineExceeded => StatusCode::GATEWAY_TIMEOUT,
            ErrorCategory::Cancelled => StatusCode::from_u16(499).unwrap_or(StatusCode::CONFLICT),
            ErrorCategory::UnavailableModel => StatusCode::BAD_GATEWAY,
            ErrorCategory::TemporaryProviderError
            | ErrorCategory::TransportError
            | ErrorCategory::InvalidOutput
            | ErrorCategory::TruncatedResponse
            | ErrorCategory::EmptyResponse
            | ErrorCategory::UnexpectedProviderError => StatusCode::BAD_GATEWAY,
            ErrorCategory::InternalRuntimeError => StatusCode::INTERNAL_SERVER_ERROR,
        }
    }

    pub fn to_body(&self) -> ErrorBody {
        ErrorBody {
            contract_version: CONTRACT_VERSION.to_string(),
            request_id: self.request_id.clone(),
            correlation_id: self.correlation_id.clone(),
            provider: self.provider.clone(),
            model: self.model.clone(),
            category: self.category,
            message: self.message.clone(),
            retryable: self.retryable,
            status_code: self.status_code,
            provider_code: self.provider_code.clone(),
            retry_after_s: self.retry_after_s,
            attempted_models: self.attempted_models.clone(),
        }
    }
}

impl IntoResponse for EngineError {
    fn into_response(self) -> Response {
        (self.http_status(), Json(self.to_body())).into_response()
    }
}

/// Redact configured secrets and bearer tokens from diagnostic log lines.
pub fn redact_secrets(text: &str, secrets: &[String]) -> String {
    let mut out = text.replace('\n', " ");
    for secret in secrets {
        if !secret.is_empty() {
            out = out.replace(secret, "<redacted>");
        }
    }
    if out.len() > 400 {
        out.truncate(400);
    }
    out
}

/// Parse a JSON object from raw provider output (stripping markdown code fences).
pub fn parse_json_object(
    raw: &str,
    provider: &str,
    model: &str,
) -> Result<serde_json::Value, EngineError> {
    let trimmed = raw.trim();
    let stripped = strip_code_fences(trimmed);
    let parsed: serde_json::Value = serde_json::from_str(stripped).map_err(|_| {
        EngineError::new(
            ErrorCategory::InvalidOutput,
            format!("{provider} returned invalid JSON"),
            provider,
            model,
        )
    })?;
    if !parsed.is_object() {
        return Err(EngineError::new(
            ErrorCategory::InvalidOutput,
            format!("{provider} returned a JSON value instead of an object"),
            provider,
            model,
        ));
    }
    Ok(parsed)
}

pub fn strip_code_fences(text: &str) -> &str {
    let s = text.trim();
    if let Some(rest) = s.strip_prefix("```") {
        let rest = rest.trim_start();
        let after_lang = if let Some(idx) = rest.find('\n') {
            let first_line = rest[..idx].trim();
            if first_line.is_empty() || first_line.eq_ignore_ascii_case("json") {
                &rest[idx + 1..]
            } else {
                rest
            }
        } else {
            rest
        };
        if let Some(inner) = after_lang.strip_suffix("```") {
            return inner.trim();
        }
    }
    s
}

/// Classify an upstream HTTP status + content type + response body into Atlas's normalized ErrorCategory.
///
/// Explicitly distinguishes an offline tunnel / unreachable proxy (e.g. ngrok `ERR_NGROK_3200`,
/// HTML 404/502/503/504 pages) as `ProviderUnavailable` rather than `UnavailableModel`.
pub fn classify_http_status(
    status: u16,
    provider_code: Option<&str>,
    content_type: Option<&str>,
    body: &str,
) -> (ErrorCategory, bool) {
    let lower_body = body.to_ascii_lowercase();
    let is_html = content_type
        .map(|ct| ct.to_ascii_lowercase().contains("text/html"))
        .unwrap_or(false)
        || lower_body.contains("<!doctype html")
        || lower_body.contains("<html");
    let is_offline_tunnel = lower_body.contains("err_ngrok")
        || lower_body.contains("endpoint") && lower_body.contains("offline")
        || lower_body.contains("tunnel") && lower_body.contains("not found")
        || lower_body.contains("bad gateway")
        || lower_body.contains("service unavailable");

    if status == 401 {
        return (ErrorCategory::AuthenticationFailed, false);
    }
    if status == 403 {
        return (ErrorCategory::AuthorizationFailed, false);
    }
    if status == 402 || provider_code == Some("RESOURCE_EXHAUSTED") {
        return (ErrorCategory::QuotaExhaustion, false);
    }
    if status == 400 {
        return (ErrorCategory::InvalidRequest, false);
    }
    if status == 404 {
        if is_offline_tunnel || is_html {
            return (ErrorCategory::ProviderUnavailable, true);
        }
        return (ErrorCategory::UnavailableModel, false);
    }
    if status == 429 {
        return (ErrorCategory::RateLimited, true);
    }
    if matches!(status, 502 | 503 | 504) || is_offline_tunnel {
        return (ErrorCategory::ProviderUnavailable, true);
    }
    if matches!(status, 408 | 500) {
        return (ErrorCategory::TemporaryProviderError, true);
    }
    (ErrorCategory::UnexpectedProviderError, false)
}
