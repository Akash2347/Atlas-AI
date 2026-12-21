use crate::config::AmdConfig;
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

pub struct AmdAdapter {
    config: AmdConfig,
    client: Client,
    secrets: Vec<String>,
}

impl AmdAdapter {
    pub fn new(config: AmdConfig, secrets: Vec<String>) -> Self {
        let client = Client::builder()
            .connect_timeout(Duration::from_millis(config.connect_timeout_ms))
            .pool_max_idle_per_host(config.limit.max_concurrency.max(4))
            .pool_idle_timeout(Duration::from_secs(60))
            .tcp_keepalive(Duration::from_secs(30))
            .tcp_nodelay(true)
            .build()
            .expect("Failed to construct AMD reqwest client");
        Self {
            config,
            client,
            secrets,
        }
    }

    pub fn is_configured(&self) -> bool {
        !self.config.api_key.is_empty() && !self.config.default_model.is_empty()
    }

    pub fn resolve_model(&self, req: &InferenceRequest) -> String {
        if !req.model.trim().is_empty() {
            req.model.trim().to_string()
        } else {
            self.config.default_model.clone()
        }
    }

    pub async fn generate(
        &self,
        req: &InferenceRequest,
        cancel: &CancellationToken,
        deadline: Option<Instant>,
    ) -> Result<ProviderOutput, EngineError> {
        let model = self.resolve_model(req);
        if self.config.api_key.is_empty() || model.is_empty() {
            return Err(EngineError::new(
                ErrorCategory::Configuration,
                "AMD Token Lab is not configured; set AMD_API_KEY and AMD_MODEL",
                "amd",
                if model.is_empty() { "<unset>" } else { &model },
            )
            .with_ids(&req.request_id, &req.correlation_id));
        }

        let max_tokens = req.max_tokens.unwrap_or(4096);
        let max_retries = req.max_retries.unwrap_or(self.config.max_retries);
        let timeout = Duration::from_millis(
            req.read_timeout_s
                .map(|s| (s.max(0.5) * 1000.0) as u64)
                .unwrap_or(self.config.timeout_ms),
        );
        let endpoint = format!("{}/chat/completions", self.config.base_url);
        let payload = json!({
            "model": model,
            "messages": req.messages,
            "temperature": req.temperature,
            "max_tokens": max_tokens,
            "stream": false,
        });

        let mut retries = 0u32;
        for attempt in 0..=max_retries {
            if cancel.is_cancelled() {
                return Err(EngineError::new(
                    ErrorCategory::Cancelled,
                    "AMD request cancelled",
                    "amd",
                    &model,
                )
                .with_ids(&req.request_id, &req.correlation_id));
            }

            let started = Instant::now();
            let send_fut = self
                .client
                .post(&endpoint)
                .bearer_auth(&self.config.api_key)
                .json(&payload)
                .send();

            let resp = match run_cancellable(
                send_fut,
                cancel,
                timeout,
                deadline,
                "amd",
                &model,
                &req.request_id,
                &req.correlation_id,
            )
            .await
            {
                Ok(r) => r,
                Err(err) => {
                    if err.retryable && attempt < max_retries {
                        retries += 1;
                        let delay = Duration::from_millis((500u64 * (1u64 << attempt)).min(8000));
                        cancellable_sleep(
                            delay,
                            cancel,
                            deadline,
                            "amd",
                            &model,
                            &req.request_id,
                            &req.correlation_id,
                        )
                        .await?;
                        continue;
                    }
                    return Err(if retries > 0 { err.with_retryable(false) } else { err });
                }
            };

            if !resp.status().is_success() {
                let err = map_http_error(
                    resp,
                    "amd",
                    &model,
                    &req.request_id,
                    &req.correlation_id,
                    &self.secrets,
                )
                .await;
                if err.retryable && attempt < max_retries {
                    retries += 1;
                    let delay_ms = err
                        .retry_after_s
                        .map(|s| (s.clamp(0.1, 8.0) * 1000.0) as u64)
                        .unwrap_or_else(|| (500u64 * (1u64 << attempt)).min(8000));
                    cancellable_sleep(
                        Duration::from_millis(delay_ms),
                        cancel,
                        deadline,
                        "amd",
                        &model,
                        &req.request_id,
                        &req.correlation_id,
                    )
                    .await?;
                    continue;
                }
                return Err(if retries > 0 { err.with_retryable(false) } else { err });
            }

            let body_val: Value = match run_cancellable(
                resp.json::<Value>(),
                cancel,
                timeout,
                deadline,
                "amd",
                &model,
                &req.request_id,
                &req.correlation_id,
            )
            .await
            {
                Ok(v) => v,
                Err(err) => {
                    if err.retryable && attempt < max_retries {
                        retries += 1;
                        let delay = Duration::from_millis((500u64 * (1u64 << attempt)).min(8000));
                        cancellable_sleep(
                            delay,
                            cancel,
                            deadline,
                            "amd",
                            &model,
                            &req.request_id,
                            &req.correlation_id,
                        )
                        .await?;
                        continue;
                    }
                    return Err(if retries > 0 { err.with_retryable(false) } else { err });
                }
            };

            let elapsed_ms = started.elapsed().as_secs_f64() * 1000.0;
            let choice = body_val
                .get("choices")
                .and_then(|c| c.as_array())
                .and_then(|arr| arr.first())
                .ok_or_else(|| {
                    EngineError::new(
                        ErrorCategory::InvalidOutput,
                        "AMD returned no choices",
                        "amd",
                        &model,
                    )
                    .with_ids(&req.request_id, &req.correlation_id)
                })?;

            let content = choice
                .get("message")
                .and_then(|m| m.get("content"))
                .and_then(|c| c.as_str())
                .filter(|s| !s.is_empty())
                .ok_or_else(|| {
                    EngineError::new(
                        ErrorCategory::EmptyResponse,
                        "AMD returned empty assistant content",
                        "amd",
                        &model,
                    )
                    .with_ids(&req.request_id, &req.correlation_id)
                })?
                .to_string();

            let finish_reason = choice
                .get("finish_reason")
                .and_then(|v| v.as_str())
                .map(|s| s.to_string());

            let usage = extract_openai_usage(&body_val);
            let tps = usage
                .completion_tokens
                .filter(|&c| c > 0 && elapsed_ms > 0.0)
                .map(|c| (c as f64) / (elapsed_ms / 1000.0));

            return Ok(ProviderOutput {
                model,
                content,
                usage,
                finish_reason,
                retry_count: retries,
                provider_latency_ms: elapsed_ms,
                ttft_ms: None,
                tokens_per_second: tps,
                ollama_total_ms: None,
                ollama_load_ms: None,
                ollama_prompt_eval_ms: None,
                ollama_eval_ms: None,
            });
        }

        Err(EngineError::new(
            ErrorCategory::UnexpectedProviderError,
            "AMD retry loop exhausted",
            "amd",
            &model,
        )
        .with_ids(&req.request_id, &req.correlation_id))
    }

    pub async fn stream(
        &self,
        req: &InferenceRequest,
        tx: StreamSender,
        cancel: &CancellationToken,
        deadline: Option<Instant>,
    ) -> Result<ProviderOutput, EngineError> {
        let model = self.resolve_model(req);
        if self.config.api_key.is_empty() || model.is_empty() {
            return Err(EngineError::new(
                ErrorCategory::Configuration,
                "AMD Token Lab is not configured; set AMD_API_KEY and AMD_MODEL",
                "amd",
                &model,
            )
            .with_ids(&req.request_id, &req.correlation_id));
        }
        let max_tokens = req.max_tokens.unwrap_or(4096);
        let timeout = Duration::from_millis(
            req.read_timeout_s
                .map(|s| (s.max(0.5) * 1000.0) as u64)
                .unwrap_or(self.config.timeout_ms),
        );
        let endpoint = format!("{}/chat/completions", self.config.base_url);
        let payload = json!({
            "model": model,
            "messages": req.messages,
            "temperature": req.temperature,
            "max_tokens": max_tokens,
            "stream": true,
        });

        let started = Instant::now();
        let resp = run_cancellable(
            self.client
                .post(&endpoint)
                .bearer_auth(&self.config.api_key)
                .json(&payload)
                .send(),
            cancel,
            timeout,
            deadline,
            "amd",
            &model,
            &req.request_id,
            &req.correlation_id,
        )
        .await?;

        if !resp.status().is_success() {
            return Err(map_http_error(
                resp,
                "amd",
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
        let mut finish_reason: Option<String> = None;
        let mut usage = TokenUsage::default();

        loop {
            let next_chunk = tokio::select! {
                biased;
                _ = cancel.cancelled() => {
                    return Err(EngineError::new(
                        ErrorCategory::Cancelled,
                        "AMD stream cancelled in flight",
                        "amd",
                        &model,
                    ).with_ids(&req.request_id, &req.correlation_id));
                }
                _ = tokio::time::sleep(timeout) => {
                    return Err(EngineError::new(
                        ErrorCategory::Timeout,
                        "AMD stream timed out",
                        "amd",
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
                    "AMD stream interrupted",
                    "amd",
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
                if data.is_empty() || data == "[DONE]" {
                    continue;
                }
                if let Ok(val) = serde_json::from_str::<Value>(data) {
                    let u = extract_openai_usage(&val);
                    if u.prompt_tokens.is_some() || u.completion_tokens.is_some() {
                        usage = u;
                    }
                    if let Some(choice) = val
                        .get("choices")
                        .and_then(|c| c.as_array())
                        .and_then(|a| a.first())
                    {
                        if let Some(fr) = choice.get("finish_reason").and_then(|v| v.as_str()) {
                            finish_reason = Some(fr.to_string());
                        }
                        if let Some(delta) = choice
                            .get("delta")
                            .and_then(|d| d.get("content"))
                            .and_then(|c| c.as_str())
                        {
                            if !delta.is_empty() {
                                if ttft_ms.is_none() {
                                    ttft_ms = Some(started.elapsed().as_secs_f64() * 1000.0);
                                }
                                full_content.push_str(delta);
                                let _ = tx
                                    .send(InferenceChunk {
                                        request_id: req.request_id.clone(),
                                        delta: delta.to_string(),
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
                provider: "amd".to_string(),
                configured: false,
                reachable: false,
                model_available: None,
                error_category: Some(ErrorCategory::Configuration),
            };
        }
        let endpoint = format!("{}/models", self.config.base_url);
        let resp = self
            .client
            .get(&endpoint)
            .bearer_auth(&self.config.api_key)
            .timeout(Duration::from_millis(self.config.timeout_ms.min(15_000)))
            .send()
            .await;
        match resp {
            Ok(r) if r.status().is_success() => {
                let model_available = r.json::<Value>().await.ok().and_then(|v| {
                    let ids: Vec<&str> = v
                        .get("data")?
                        .as_array()?
                        .iter()
                        .filter_map(|item| item.get("id").and_then(|s| s.as_str()))
                        .collect();
                    if ids.is_empty() {
                        None
                    } else {
                        Some(ids.contains(&self.config.default_model.as_str()))
                    }
                });
                ProviderCheckResponse {
                    provider: "amd".to_string(),
                    configured: true,
                    reachable: true,
                    model_available,
                    error_category: None,
                }
            }
            Ok(r) => {
                let status = r.status().as_u16();
                let ct = r.headers().get("content-type").and_then(|v| v.to_str().ok()).map(|s| s.to_string());
                let body = r.text().await.unwrap_or_default();
                let (cat, _) = crate::error::classify_http_status(status, None, ct.as_deref(), &body);
                ProviderCheckResponse {
                    provider: "amd".to_string(),
                    configured: true,
                    reachable: false,
                    model_available: None,
                    error_category: Some(cat),
                }
            }
            Err(_) => ProviderCheckResponse {
                provider: "amd".to_string(),
                configured: true,
                reachable: false,
                model_available: None,
                error_category: Some(ErrorCategory::ProviderUnavailable),
            },
        }
    }
}

fn extract_openai_usage(val: &Value) -> TokenUsage {
    let Some(u) = val.get("usage").and_then(|u| u.as_object()) else {
        return TokenUsage::default();
    };
    let prompt_tokens = u.get("prompt_tokens").and_then(|v| v.as_u64());
    let completion_tokens = u.get("completion_tokens").and_then(|v| v.as_u64());
    let total_tokens = u
        .get("total_tokens")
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
