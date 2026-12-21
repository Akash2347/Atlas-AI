use crate::config::GeminiConfig;
use crate::contracts::{
    ErrorCategory, InferenceChunk, InferenceRequest, ProviderCheckResponse, TokenUsage,
};
use crate::error::EngineError;
use crate::providers::{cancellable_sleep, map_http_error, run_cancellable, ProviderOutput, StreamSender};
use futures_util::StreamExt;
use reqwest::Client;
use serde_json::{json, Value};
use std::time::{Duration, Instant};
use tokio_util::sync::CancellationToken;

pub struct GeminiAdapter {
    config: GeminiConfig,
    client: Client,
    secrets: Vec<String>,
}

impl GeminiAdapter {
    pub fn new(config: GeminiConfig, secrets: Vec<String>) -> Self {
        let client = Client::builder()
            .connect_timeout(Duration::from_millis(config.connect_timeout_ms))
            .pool_max_idle_per_host(config.limit.max_concurrency.max(4))
            .tcp_nodelay(true)
            .build()
            .expect("Failed to construct Gemini reqwest client");
        Self {
            config,
            client,
            secrets,
        }
    }

    pub fn is_configured(&self) -> bool {
        !self.config.api_key.is_empty() && !self.config.primary_model.is_empty()
    }

    fn model_chain(&self, req: &InferenceRequest) -> Vec<String> {
        let primary = if !req.model.trim().is_empty() {
            req.model.trim().to_string()
        } else {
            self.config.primary_model.clone()
        };
        if primary.is_empty() {
            return Vec::new();
        }
        if !self.config.fallback_enabled {
            return vec![primary];
        }
        let mut chain = vec![primary.clone()];
        for fb in &self.config.fallback_models {
            if !fb.is_empty() && !chain.contains(fb) {
                chain.push(fb.clone());
            }
        }
        chain
    }

    fn build_payload(&self, req: &InferenceRequest) -> Value {
        let mut system_parts = Vec::new();
        let mut contents = Vec::new();
        for msg in &req.messages {
            if msg.role.eq_ignore_ascii_case("system") {
                system_parts.push(json!({"text": msg.content}));
            } else {
                let role = if msg.role.eq_ignore_ascii_case("assistant") {
                    "model"
                } else {
                    "user"
                };
                contents.push(json!({
                    "role": role,
                    "parts": [{"text": msg.content}],
                }));
            }
        }
        let mut gen_cfg = json!({
            "temperature": req.temperature,
        });
        if req.response_format.eq_ignore_ascii_case("json") {
            gen_cfg["responseMimeType"] = json!("application/json");
        }
        if let Some(mt) = req.max_tokens {
            gen_cfg["maxOutputTokens"] = json!(mt);
        }
        let mut payload = json!({
            "contents": contents,
            "generationConfig": gen_cfg,
        });
        if !system_parts.is_empty() {
            payload["systemInstruction"] = json!({"parts": system_parts});
        }
        payload
    }

    pub async fn generate(
        &self,
        req: &InferenceRequest,
        cancel: &CancellationToken,
        deadline: Option<Instant>,
    ) -> Result<ProviderOutput, EngineError> {
        let models = self.model_chain(req);
        if self.config.api_key.is_empty() || models.is_empty() {
            return Err(EngineError::new(
                ErrorCategory::Configuration,
                "Gemini is not configured; set GEMINI_API_KEY and GEMINI_MODEL",
                "gemini",
                models.first().map(|s| s.as_str()).unwrap_or("<unset>"),
            )
            .with_ids(&req.request_id, &req.correlation_id));
        }

        let payload = self.build_payload(req);
        let max_retries_per_model = req
            .max_retries
            .unwrap_or(self.config.max_retries_per_model);
        let total_limit = if self.config.max_total_attempts > 0 {
            self.config.max_total_attempts
        } else {
            (models.len() as u32) * (max_retries_per_model + 1)
        };
        let timeout = Duration::from_millis(
            req.read_timeout_s
                .map(|s| (s.max(0.5) * 1000.0) as u64)
                .unwrap_or(self.config.timeout_ms),
        );

        let mut total_attempts = 0u32;
        let mut attempted_models = Vec::new();
        let mut last_error: Option<EngineError> = None;

        for model in &models {
            for retry_num in 0..=max_retries_per_model {
                if total_attempts >= total_limit {
                    break;
                }
                total_attempts += 1;
                if !attempted_models.contains(model) {
                    attempted_models.push(model.clone());
                }
                let endpoint = format!(
                    "{}/models/{}:generateContent?key={}",
                    self.config.base_url, model, self.config.api_key
                );

                let started = Instant::now();
                let resp = match run_cancellable(
                    self.client.post(&endpoint).json(&payload).send(),
                    cancel,
                    timeout,
                    deadline,
                    "gemini",
                    model,
                    &req.request_id,
                    &req.correlation_id,
                )
                .await
                {
                    Ok(r) => r,
                    Err(err) => {
                        if !err.retryable || err.category == ErrorCategory::Cancelled {
                            return Err(err);
                        }
                        last_error = Some(err.clone());
                        if retry_num < max_retries_per_model && total_attempts < total_limit {
                            let delay = self.retry_delay(&err, retry_num);
                            cancellable_sleep(
                                delay,
                                cancel,
                                deadline,
                                "gemini",
                                model,
                                &req.request_id,
                                &req.correlation_id,
                            )
                            .await?;
                        }
                        continue;
                    }
                };

                if !resp.status().is_success() {
                    let err = map_http_error(
                        resp,
                        "gemini",
                        model,
                        &req.request_id,
                        &req.correlation_id,
                        &self.secrets,
                    )
                    .await;
                    if !err.retryable {
                        return Err(err);
                    }
                    last_error = Some(err.clone());
                    if retry_num < max_retries_per_model && total_attempts < total_limit {
                        let delay = self.retry_delay(&err, retry_num);
                        cancellable_sleep(
                            delay,
                            cancel,
                            deadline,
                            "gemini",
                            model,
                            &req.request_id,
                            &req.correlation_id,
                        )
                        .await?;
                    }
                    continue;
                }

                let val: Value = run_cancellable(
                    resp.json::<Value>(),
                    cancel,
                    timeout,
                    deadline,
                    "gemini",
                    model,
                    &req.request_id,
                    &req.correlation_id,
                )
                .await?;

                let elapsed_ms = started.elapsed().as_secs_f64() * 1000.0;
                let content = extract_gemini_text(&val).ok_or_else(|| {
                    EngineError::new(
                        ErrorCategory::InvalidOutput,
                        "Gemini returned no candidate content",
                        "gemini",
                        model,
                    )
                    .with_ids(&req.request_id, &req.correlation_id)
                })?;
                let usage = extract_gemini_usage(&val);
                let finish_reason = val
                    .get("candidates")
                    .and_then(|c| c.as_array())
                    .and_then(|a| a.first())
                    .and_then(|c| c.get("finishReason"))
                    .and_then(|v| v.as_str())
                    .map(|s| s.to_string());
                let tps = usage
                    .completion_tokens
                    .filter(|&c| c > 0 && elapsed_ms > 0.0)
                    .map(|c| (c as f64) / (elapsed_ms / 1000.0));

                return Ok(ProviderOutput {
                    model: model.clone(),
                    content,
                    usage,
                    finish_reason,
                    retry_count: total_attempts.saturating_sub(1),
                    provider_latency_ms: elapsed_ms,
                    ttft_ms: None,
                    tokens_per_second: tps,
                    ollama_total_ms: None,
                    ollama_load_ms: None,
                    ollama_prompt_eval_ms: None,
                    ollama_eval_ms: None,
                });
            }
            if total_attempts >= total_limit {
                break;
            }
        }

        let last = last_error.unwrap_or_else(|| {
            EngineError::new(
                ErrorCategory::Configuration,
                "Gemini fallback chain has no available attempts",
                "gemini",
                &self.config.primary_model,
            )
            .with_ids(&req.request_id, &req.correlation_id)
        });
        Err(EngineError::new(
            ErrorCategory::TemporaryProviderError,
            "All configured Gemini models are temporarily unavailable",
            "gemini",
            &last.model,
        )
        .with_ids(&req.request_id, &req.correlation_id)
        .with_attempted_models(attempted_models))
    }

    pub async fn stream(
        &self,
        req: &InferenceRequest,
        tx: StreamSender,
        cancel: &CancellationToken,
        deadline: Option<Instant>,
    ) -> Result<ProviderOutput, EngineError> {
        let models = self.model_chain(req);
        let Some(model) = models.first().cloned() else {
            return Err(EngineError::new(
                ErrorCategory::Configuration,
                "Gemini is not configured",
                "gemini",
                "<unset>",
            )
            .with_ids(&req.request_id, &req.correlation_id));
        };
        if self.config.api_key.is_empty() {
            return Err(EngineError::new(
                ErrorCategory::Configuration,
                "Gemini API key not configured",
                "gemini",
                &model,
            )
            .with_ids(&req.request_id, &req.correlation_id));
        }

        let payload = self.build_payload(req);
        let timeout = Duration::from_millis(
            req.read_timeout_s
                .map(|s| (s.max(0.5) * 1000.0) as u64)
                .unwrap_or(self.config.timeout_ms),
        );
        let endpoint = format!(
            "{}/models/{}:streamGenerateContent?alt=sse&key={}",
            self.config.base_url, model, self.config.api_key
        );
        let started = Instant::now();
        let resp = run_cancellable(
            self.client.post(&endpoint).json(&payload).send(),
            cancel,
            timeout,
            deadline,
            "gemini",
            &model,
            &req.request_id,
            &req.correlation_id,
        )
        .await?;

        if !resp.status().is_success() {
            return Err(map_http_error(
                resp,
                "gemini",
                &model,
                &req.request_id,
                &req.correlation_id,
                &self.secrets,
            )
            .await);
        }

        let mut stream = resp.bytes_stream();
        let mut buf = String::new();
        let mut full_content = String::new();
        let mut ttft_ms: Option<f64> = None;
        let mut usage = TokenUsage::default();
        let mut finish_reason: Option<String> = None;

        loop {
            let next_chunk = tokio::select! {
                biased;
                _ = cancel.cancelled() => {
                    return Err(EngineError::new(
                        ErrorCategory::Cancelled,
                        "Gemini stream cancelled in flight",
                        "gemini",
                        &model,
                    ).with_ids(&req.request_id, &req.correlation_id));
                }
                _ = tokio::time::sleep(timeout) => {
                    return Err(EngineError::new(
                        ErrorCategory::Timeout,
                        "Gemini stream timed out",
                        "gemini",
                        &model,
                    ).with_ids(&req.request_id, &req.correlation_id));
                }
                item = stream.next() => item,
            };
            let Some(item) = next_chunk else {
                break;
            };
            let bytes = item.map_err(|_| {
                EngineError::new(
                    ErrorCategory::TransportError,
                    "Gemini stream interrupted",
                    "gemini",
                    &model,
                )
                .with_ids(&req.request_id, &req.correlation_id)
            })?;
            buf.push_str(&String::from_utf8_lossy(&bytes));
            while let Some(pos) = buf.find('\n') {
                let line = buf[..pos].trim().to_string();
                buf.drain(..=pos);
                let Some(data) = line.strip_prefix("data:") else {
                    continue;
                };
                let data = data.trim();
                if data.is_empty() {
                    continue;
                }
                if let Ok(val) = serde_json::from_str::<Value>(data) {
                    let u = extract_gemini_usage(&val);
                    if u.prompt_tokens.is_some() || u.completion_tokens.is_some() {
                        usage = u;
                    }
                    if let Some(fr) = val
                        .get("candidates")
                        .and_then(|c| c.as_array())
                        .and_then(|a| a.first())
                        .and_then(|c| c.get("finishReason"))
                        .and_then(|v| v.as_str())
                    {
                        finish_reason = Some(fr.to_string());
                    }
                    if let Some(delta) = extract_gemini_text(&val) {
                        if !delta.is_empty() {
                            if ttft_ms.is_none() {
                                ttft_ms = Some(started.elapsed().as_secs_f64() * 1000.0);
                            }
                            full_content.push_str(&delta);
                            let _ = tx
                                .send(InferenceChunk {
                                    request_id: req.request_id.clone(),
                                    delta,
                                    done: false,
                                    usage: None,
                                    finish_reason: None,
                                    telemetry: None,
                                    error: None,
                                })
                                .await;
                        }
                    }
                }
            }
        }

        let elapsed_ms = started.elapsed().as_secs_f64() * 1000.0;
        let tps = usage
            .completion_tokens
            .filter(|&c| c > 0 && elapsed_ms > 0.0)
            .map(|c| (c as f64) / (elapsed_ms / 1000.0));

        Ok(ProviderOutput {
            model,
            content: full_content,
            usage,
            finish_reason,
            retry_count: 0,
            provider_latency_ms: elapsed_ms,
            ttft_ms,
            tokens_per_second: tps,
            ollama_total_ms: None,
            ollama_load_ms: None,
            ollama_prompt_eval_ms: None,
            ollama_eval_ms: None,
        })
    }

    pub async fn check_connection(&self) -> ProviderCheckResponse {
        if !self.is_configured() {
            return ProviderCheckResponse {
                provider: "gemini".to_string(),
                configured: false,
                reachable: false,
                model_available: None,
                error_category: Some(ErrorCategory::Configuration),
            };
        }
        let endpoint = format!(
            "{}/models/{}?key={}",
            self.config.base_url, self.config.primary_model, self.config.api_key
        );
        match self
            .client
            .get(&endpoint)
            .timeout(Duration::from_secs(10))
            .send()
            .await
        {
            Ok(r) if r.status().is_success() => ProviderCheckResponse {
                provider: "gemini".to_string(),
                configured: true,
                reachable: true,
                model_available: Some(true),
                error_category: None,
            },
            Ok(r) => {
                let status = r.status().as_u16();
                let ct = r.headers().get("content-type").and_then(|v| v.to_str().ok()).map(|s| s.to_string());
                let body = r.text().await.unwrap_or_default();
                let (cat, _) = crate::error::classify_http_status(status, None, ct.as_deref(), &body);
                ProviderCheckResponse {
                    provider: "gemini".to_string(),
                    configured: true,
                    reachable: false,
                    model_available: None,
                    error_category: Some(cat),
                }
            }
            Err(_) => ProviderCheckResponse {
                provider: "gemini".to_string(),
                configured: true,
                reachable: false,
                model_available: None,
                error_category: Some(ErrorCategory::ProviderUnavailable),
            },
        }
    }

    fn retry_delay(&self, err: &EngineError, retry_num: u32) -> Duration {
        let ms = if let Some(ra) = err.retry_after_s {
            ((ra.max(0.0) * 1000.0) as u64).min(self.config.retry_max_delay_ms)
        } else {
            self.config
                .retry_base_delay_ms
                .saturating_mul(1u64 << retry_num.min(6))
                .min(self.config.retry_max_delay_ms)
        };
        Duration::from_millis(ms)
    }
}

fn extract_gemini_text(val: &Value) -> Option<String> {
    let parts = val
        .get("candidates")?
        .as_array()?
        .first()?
        .get("content")?
        .get("parts")?
        .as_array()?;
    let mut out = String::new();
    for part in parts {
        if let Some(t) = part.get("text").and_then(|v| v.as_str()) {
            out.push_str(t);
        }
    }
    if out.is_empty() {
        None
    } else {
        Some(out)
    }
}

fn extract_gemini_usage(val: &Value) -> TokenUsage {
    let Some(u) = val.get("usageMetadata").and_then(|v| v.as_object()) else {
        return TokenUsage::default();
    };
    let prompt_tokens = u.get("promptTokenCount").and_then(|v| v.as_u64());
    let completion_tokens = u.get("candidatesTokenCount").and_then(|v| v.as_u64());
    let total_tokens = u
        .get("totalTokenCount")
        .and_then(|v| v.as_u64())
        .or_else(|| match (prompt_tokens, completion_tokens) {
            (Some(p), Some(c)) => Some(p + c),
            _ => None,
        });
    TokenUsage {
        prompt_tokens,
        completion_tokens,
        total_tokens,
    }
}
