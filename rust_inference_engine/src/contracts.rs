use serde::{Deserialize, Serialize};
use serde_json::Value;
use std::collections::HashMap;

pub const CONTRACT_VERSION: &str = "1.0.0";

#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash, Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum ProviderKind {
    Amd,
    Gemini,
    #[serde(alias = "ollama")]
    Qwen,
}

impl ProviderKind {
    pub fn as_str(&self) -> &'static str {
        match self {
            ProviderKind::Amd => "amd",
            ProviderKind::Gemini => "gemini",
            ProviderKind::Qwen => "qwen",
        }
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum OperationKind {
    Generate,
    GenerateJson,
    Stream,
}

impl Default for OperationKind {
    fn default() -> Self {
        Self::GenerateJson
    }
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct ChatMessage {
    pub role: String,
    pub content: String,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct InferenceRequest {
    #[serde(default = "default_contract_version")]
    pub contract_version: String,
    #[serde(default)]
    pub request_id: String,
    #[serde(default)]
    pub correlation_id: String,
    #[serde(default)]
    pub user_id: Option<String>,
    #[serde(default)]
    pub chat_id: Option<String>,
    pub provider: ProviderKind,
    #[serde(default)]
    pub model: String,
    #[serde(default)]
    pub operation: OperationKind,
    #[serde(default = "default_call_kind")]
    pub call_kind: String,
    pub messages: Vec<ChatMessage>,
    #[serde(default)]
    pub temperature: f32,
    #[serde(default)]
    pub max_tokens: Option<u32>,
    #[serde(default)]
    pub num_ctx: Option<u32>,
    #[serde(default = "default_response_format")]
    pub response_format: String,
    #[serde(default)]
    pub stream: bool,
    #[serde(default)]
    pub connect_timeout_s: Option<f64>,
    #[serde(default)]
    pub read_timeout_s: Option<f64>,
    #[serde(default)]
    pub deadline_epoch_s: Option<f64>,
    #[serde(default)]
    pub max_retries: Option<u32>,
    #[serde(default)]
    pub keep_alive: Option<String>,
    #[serde(default)]
    pub provider_options: HashMap<String, Value>,
}

fn default_contract_version() -> String {
    CONTRACT_VERSION.to_string()
}

fn default_call_kind() -> String {
    "sql_generation".to_string()
}

fn default_response_format() -> String {
    "json".to_string()
}

#[derive(Debug, Clone, Default, Serialize, Deserialize, PartialEq, Eq)]
pub struct TokenUsage {
    pub prompt_tokens: Option<u64>,
    pub completion_tokens: Option<u64>,
    pub total_tokens: Option<u64>,
}

#[derive(Debug, Clone, Default, Serialize, Deserialize)]
pub struct InferenceTelemetry {
    pub queue_wait_ms: f64,
    pub provider_latency_ms: f64,
    pub total_duration_ms: f64,
    pub ttft_ms: Option<f64>,
    pub tokens_per_second: Option<f64>,
    pub retry_count: u32,
    pub finish_reason: Option<String>,
    pub transport: String,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub ollama_total_ms: Option<f64>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub ollama_load_ms: Option<f64>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub ollama_prompt_eval_ms: Option<f64>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub ollama_eval_ms: Option<f64>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct InferenceResponse {
    pub contract_version: String,
    pub request_id: String,
    pub correlation_id: String,
    pub provider: String,
    pub model: String,
    pub content: String,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub parsed_json: Option<Value>,
    pub usage: TokenUsage,
    pub telemetry: InferenceTelemetry,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct InferenceChunk {
    pub request_id: String,
    pub delta: String,
    pub done: bool,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub usage: Option<TokenUsage>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub finish_reason: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub telemetry: Option<InferenceTelemetry>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub error: Option<ErrorBody>,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum ErrorCategory {
    #[serde(alias = "authentication")]
    AuthenticationFailed,
    #[serde(alias = "permission")]
    AuthorizationFailed,
    InvalidRequest,
    Configuration,
    #[serde(alias = "rate_limit")]
    RateLimited,
    QuotaExhaustion,
    Timeout,
    ProviderUnavailable,
    #[serde(alias = "network_failure")]
    TransportError,
    UnavailableModel,
    TemporaryProviderError,
    #[serde(alias = "malformed_response")]
    InvalidOutput,
    TruncatedResponse,
    EmptyResponse,
    Cancelled,
    DeadlineExceeded,
    UnsupportedCapability,
    UnexpectedProviderError,
    Backpressure,
    InternalRuntimeError,
}

impl ErrorCategory {
    pub fn as_str(&self) -> &'static str {
        match self {
            ErrorCategory::AuthenticationFailed => "authentication_failed",
            ErrorCategory::AuthorizationFailed => "authorization_failed",
            ErrorCategory::InvalidRequest => "invalid_request",
            ErrorCategory::Configuration => "configuration",
            ErrorCategory::RateLimited => "rate_limited",
            ErrorCategory::QuotaExhaustion => "quota_exhaustion",
            ErrorCategory::Timeout => "timeout",
            ErrorCategory::ProviderUnavailable => "provider_unavailable",
            ErrorCategory::TransportError => "transport_error",
            ErrorCategory::UnavailableModel => "unavailable_model",
            ErrorCategory::TemporaryProviderError => "temporary_provider_error",
            ErrorCategory::InvalidOutput => "invalid_output",
            ErrorCategory::TruncatedResponse => "truncated_response",
            ErrorCategory::EmptyResponse => "empty_response",
            ErrorCategory::Cancelled => "cancelled",
            ErrorCategory::DeadlineExceeded => "deadline_exceeded",
            ErrorCategory::UnsupportedCapability => "unsupported_capability",
            ErrorCategory::UnexpectedProviderError => "unexpected_provider_error",
            ErrorCategory::Backpressure => "backpressure",
            ErrorCategory::InternalRuntimeError => "internal_runtime_error",
        }
    }
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct ErrorBody {
    pub contract_version: String,
    pub request_id: String,
    pub correlation_id: String,
    pub provider: String,
    pub model: String,
    pub category: ErrorCategory,
    pub message: String,
    pub retryable: bool,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub status_code: Option<u16>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub provider_code: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub retry_after_s: Option<f64>,
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub attempted_models: Vec<String>,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum RequestLifecycleState {
    Queued,
    Running,
    Cancelling,
    Cancelled,
    Completed,
    Failed,
    TimedOut,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct RequestStatusResponse {
    pub request_id: String,
    pub correlation_id: String,
    pub provider: String,
    pub model: String,
    pub state: RequestLifecycleState,
    pub elapsed_ms: f64,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub cancel_reason: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub error_category: Option<ErrorCategory>,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum CancelOutcome {
    CancelledQueued,
    CancelledInFlight,
    AlreadyCompleted,
    AlreadyCancelled,
    NotFound,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct CancelResponse {
    pub request_id: String,
    pub outcome: CancelOutcome,
    pub terminated: bool,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct ProviderMetricsSnapshot {
    pub active: usize,
    pub queued: usize,
    pub max_concurrency: usize,
    pub max_queue: usize,
    pub completed_total: u64,
    pub failed_total: u64,
    pub cancelled_total: u64,
    pub rejected_total: u64,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct ProviderCheckResponse {
    pub provider: String,
    pub configured: bool,
    pub reachable: bool,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub model_available: Option<bool>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub error_category: Option<ErrorCategory>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct HealthResponse {
    pub status: String,
    pub service: String,
    pub contract_version: String,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct ReadinessResponse {
    pub ready: bool,
    pub contract_version: String,
    pub providers: HashMap<String, bool>,
}
