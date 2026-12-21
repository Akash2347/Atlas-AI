use std::collections::HashMap;
use std::env;
use std::path::Path;

#[derive(Debug, Clone)]
pub struct ProviderLimit {
    pub max_concurrency: usize,
    pub max_queue: usize,
    pub queue_timeout_ms: u64,
}

#[derive(Debug, Clone)]
pub struct AmdConfig {
    pub api_key: String,
    pub base_url: String,
    pub default_model: String,
    pub timeout_ms: u64,
    pub connect_timeout_ms: u64,
    pub max_retries: u32,
    pub limit: ProviderLimit,
}

#[derive(Debug, Clone)]
pub struct GeminiConfig {
    pub api_key: String,
    pub base_url: String,
    pub primary_model: String,
    pub fallback_models: Vec<String>,
    pub fallback_enabled: bool,
    pub max_retries_per_model: u32,
    pub retry_base_delay_ms: u64,
    pub retry_max_delay_ms: u64,
    pub max_total_attempts: u32,
    pub timeout_ms: u64,
    pub connect_timeout_ms: u64,
    pub limit: ProviderLimit,
}

#[derive(Debug, Clone)]
pub struct OllamaConfig {
    pub host: String,
    pub default_model: String,
    pub headers: HashMap<String, String>,
    pub timeout_ms: u64,
    pub connect_timeout_ms: u64,
    pub default_num_ctx: u32,
    pub default_max_tokens: u32,
    pub max_retries: u32,
    pub limit: ProviderLimit,
}

#[derive(Debug, Clone)]
pub struct RuntimeConfig {
    pub bind_addr: String,
    pub internal_auth_token: String,
    pub max_request_body_bytes: usize,
    pub max_completed_history: usize,
    pub amd: AmdConfig,
    pub gemini: GeminiConfig,
    pub ollama: OllamaConfig,
}

fn env_str(key: &str, default: &str) -> String {
    env::var(key)
        .ok()
        .map(|v| v.trim().to_string())
        .filter(|v| !v.is_empty())
        .unwrap_or_else(|| default.to_string())
}

fn env_u64(key: &str, default: u64, min_val: u64) -> u64 {
    env::var(key)
        .ok()
        .and_then(|v| v.trim().parse::<f64>().ok())
        .map(|v| (v.max(0.0) as u64).max(min_val))
        .unwrap_or(default)
}

fn env_secs_to_ms(key: &str, default_secs: f64, min_ms: u64) -> u64 {
    env::var(key)
        .ok()
        .and_then(|v| v.trim().parse::<f64>().ok())
        .map(|s| ((s * 1000.0).max(min_ms as f64)) as u64)
        .unwrap_or((default_secs * 1000.0) as u64)
}

fn env_usize(key: &str, default: usize, min_val: usize) -> usize {
    env::var(key)
        .ok()
        .and_then(|v| v.trim().parse::<usize>().ok())
        .map(|v| v.max(min_val))
        .unwrap_or(default)
}

fn env_bool(key: &str, default: bool) -> bool {
    match env::var(key) {
        Ok(v) => matches!(v.trim().to_ascii_lowercase().as_str(), "1" | "true" | "yes"),
        Err(_) => default,
    }
}

impl RuntimeConfig {
    /// Load configuration from environment variables (and project `.env` if present).
    pub fn from_env() -> Result<Self, String> {
        // Load parent project .env first if running from rust_inference_engine/, or local .env.
        let parent_env = Path::new("../.env");
        if parent_env.is_file() {
            let _ = dotenvy::from_path(parent_env);
        }
        let _ = dotenvy::dotenv();

        let host = env_str("ATLAS_INFERENCE_HOST", "127.0.0.1");
        let port = env_u64("ATLAS_INFERENCE_PORT", 8790, 1);
        let bind_addr = format!("{host}:{port}");

        // Require an internal service auth token; fall back to a deterministic local secret
        // derived from env only when explicitly running in dev mode with ATLAS_INFERENCE_TOKEN.
        let internal_auth_token = env_str("ATLAS_INFERENCE_TOKEN", "");
        if internal_auth_token.is_empty() {
            return Err(
                "ATLAS_INFERENCE_TOKEN must be set (shared internal bearer secret between Python and Rust)"
                    .to_string(),
            );
        }

        let max_request_body_bytes =
            env_usize("ATLAS_INFERENCE_MAX_BODY_BYTES", 4 * 1024 * 1024, 64 * 1024);
        let max_completed_history = env_usize("ATLAS_INFERENCE_MAX_HISTORY", 512, 32);
        let connect_timeout_ms = env_secs_to_ms("ATLAS_PROVIDER_CONNECT_TIMEOUT_SECONDS", 10.0, 500);
        let default_queue_timeout_ms =
            env_secs_to_ms("ATLAS_INFERENCE_QUEUE_TIMEOUT_SECONDS", 30.0, 500);

        let amd_model = env_str("AMD_MODEL", "DeepSeek-V4.1-Flash");
        let amd = AmdConfig {
            api_key: env_str("AMD_API_KEY", ""),
            base_url: env_str("AMD_BASE_URL", "https://api.tokenlab.amd.com/v1")
                .trim_end_matches('/')
                .to_string(),
            default_model: amd_model,
            timeout_ms: env_secs_to_ms("AMD_TIMEOUT_SECONDS", 90.0, 1000),
            connect_timeout_ms,
            max_retries: env_u64("AMD_MAX_RETRIES", 2, 0) as u32,
            limit: ProviderLimit {
                max_concurrency: env_usize("ATLAS_AMD_CONCURRENCY", 10, 1),
                max_queue: env_usize("ATLAS_AMD_MAX_QUEUE", 64, 1),
                queue_timeout_ms: default_queue_timeout_ms,
            },
        };

        let gemini_model = env_str("GEMINI_PRIMARY_MODEL", &env_str("GEMINI_MODEL", ""));
        let fallback_models: Vec<String> = env::var("GEMINI_FALLBACK_MODELS")
            .unwrap_or_default()
            .split(',')
            .map(|s| s.trim().to_string())
            .filter(|s| !s.is_empty())
            .collect();
        let gemini = GeminiConfig {
            api_key: env_str("GEMINI_API_KEY", ""),
            base_url: env_str(
                "GEMINI_BASE_URL",
                "https://generativelanguage.googleapis.com/v1beta",
            )
            .trim_end_matches('/')
            .to_string(),
            primary_model: gemini_model,
            fallback_models,
            fallback_enabled: env_bool("GEMINI_FALLBACK_ENABLED", true),
            max_retries_per_model: env_u64("GEMINI_MAX_RETRIES_PER_MODEL", 2, 0) as u32,
            retry_base_delay_ms: env_secs_to_ms("GEMINI_RETRY_BASE_DELAY", 2.0, 0),
            retry_max_delay_ms: env_secs_to_ms("GEMINI_RETRY_MAX_DELAY", 8.0, 100),
            max_total_attempts: env_u64("GEMINI_MAX_TOTAL_ATTEMPTS", 0, 0) as u32,
            timeout_ms: env_secs_to_ms("GEMINI_TIMEOUT_SECONDS", 90.0, 1000),
            connect_timeout_ms,
            limit: ProviderLimit {
                max_concurrency: env_usize("ATLAS_GEMINI_CONCURRENCY", 10, 1),
                max_queue: env_usize("ATLAS_GEMINI_MAX_QUEUE", 64, 1),
                queue_timeout_ms: default_queue_timeout_ms,
            },
        };

        let raw_headers = env_str("OLLAMA_HTTP_HEADERS", "{}");
        let headers: HashMap<String, String> =
            serde_json::from_str(&raw_headers).unwrap_or_default();
        let qwen_model = env_str("QWEN_MODEL", &env_str("OLLAMA_SCHEMA_MODEL", ""));
        let ollama = OllamaConfig {
            host: env_str("OLLAMA_HOST", "http://127.0.0.1:11434")
                .trim_end_matches('/')
                .to_string(),
            default_model: qwen_model,
            headers,
            timeout_ms: env_secs_to_ms("QWEN_TIMEOUT_SECONDS", 120.0, 1000),
            connect_timeout_ms,
            default_num_ctx: env_u64("OLLAMA_INTERPRETATION_NUM_CTX", 4096, 1024) as u32,
            default_max_tokens: env_u64("OLLAMA_INTERPRETATION_MAX_TOKENS", 700, 128) as u32,
            max_retries: env_u64("QWEN_MAX_RETRIES", 2, 0) as u32,
            limit: ProviderLimit {
                max_concurrency: env_usize("ATLAS_QWEN_CONCURRENCY", 4, 1),
                max_queue: env_usize("ATLAS_QWEN_MAX_QUEUE", 32, 1),
                queue_timeout_ms: default_queue_timeout_ms,
            },
        };

        Ok(Self {
            bind_addr,
            internal_auth_token,
            max_request_body_bytes,
            max_completed_history,
            amd,
            gemini,
            ollama,
        })
    }

    pub fn redacted_secrets(&self) -> Vec<String> {
        let mut secrets = Vec::new();
        if !self.amd.api_key.is_empty() {
            secrets.push(self.amd.api_key.clone());
        }
        if !self.gemini.api_key.is_empty() {
            secrets.push(self.gemini.api_key.clone());
        }
        if !self.internal_auth_token.is_empty() {
            secrets.push(self.internal_auth_token.clone());
        }
        for v in self.ollama.headers.values() {
            if v.len() >= 12 {
                secrets.push(v.clone());
            }
        }
        secrets
    }
}
