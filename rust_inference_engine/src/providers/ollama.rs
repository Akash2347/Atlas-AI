use crate::config::OllamaConfig;
use crate::contracts::{
    ErrorCategory, InferenceChunk, InferenceRequest, ProviderCheckResponse, TokenUsage,
};
use crate::error::EngineError;
use crate::providers::{cancellable_sleep, map_http_error, run_cancellable, ProviderOutput, StreamSender};
use futures_util::StreamExt;
use reqwest::header::{HeaderMap, HeaderName, HeaderValue};
use reqwest::Client;
use serde_json::{json, Value};
use std::time::{Duration, Instant};
use tokio_util::sync::CancellationToken;

pub struct OllamaAdapter {
    config: OllamaConfig,
    client: Client,
    secrets: Vec<String>,
}

impl OllamaAdapter {
    pub fn new(config: OllamaConfig, secrets: Vec<String>) -> Self {
        let mut default_headers = HeaderMap::new();
        for (k, v) in &config.headers {
            if let (Ok(name), Ok(val)) = (
                HeaderName::from_bytes(k.as_bytes()),
                HeaderValue::from_str(v),
            ) {
                default_headers.insert(name, val);
            }
        }
        let client = Client::builder()
            .connect_timeout(Duration::from_millis(config.connect_timeout_ms))
            .default_headers(default_headers)
            .pool_max_idle_per_host(config.limit.max_concurrency.max(4))
            .tcp_nodelay(true)
            .build()
            .expect("Failed to construct Ollama reqwest client");
        Self {
            config,
            client,
            secrets,
        }
    }

    pub fn is_configured(&self) -> bool {
        !self.config.host.is_empty() && !self.config.default_model.is_empty()
    }

    pub fn resolve_model(&self, req: &InferenceRequest) -> String {
        if !req.model.trim().is_empty() {
            req.model.trim().to_string()
        } else {
            self.config.default_model.clone()
        }
    }

    fn build_payload(&self, req: &InferenceRequest, model: &str, stream: bool) -> Value {
        let num_predict = req.max_tokens.unwrap_or(self.config.default_max_tokens);
        let num_ctx = req.num_ctx.unwrap_or(self.config.default_num_ctx);
        let mut body = json!({
            "model": model,
            "stream": stream,
            "think": false,
            "messages": req.messages,
            "options": {
                "temperature": req.temperature,
                "num_predict": num_predict,
                "num_ctx": num_ctx,
            },
        });
        if req.response_format.eq_ignore_ascii_case("json") {
            body["format"] = json!("json");
        }
        if let Some(ka) = &req.keep_alive {
            body["keep_alive"] = json!(ka);
        }
        body
    }

    pub async fn generate(
        &self,
        req: &InferenceRequest,
        cancel: &CancellationToken,
        deadline: Option<Instant>,
    ) -> Result<ProviderOutput, EngineError> {
        let model = self.resolve_model(req);
        if self.config.host.is_empty() || model.is_empty() {
            return Err(EngineError::new(
                ErrorCategory::Configuration,
                "Qwen/Ollama is not configured; set OLLAMA_HOST and QWEN_MODEL",
                "qwen",
                if model.is_empty() { "<unset>" } else { &model },
            )
            .with_ids(&req.request_id, &req.correlation_id));
        }

        let max_retries = req.max_retries.unwrap_or(self.config.max_retries);
        let timeout = Duration::from_millis(
            req.read_timeout_s
                .map(|s| (s.max(0.5) * 1000.0) as u64)
                .unwrap_or(self.config.timeout_ms),
        );
        let endpoint = format!("{}/api/chat", self.config.host);
        let payload = self.build_payload(req, &model, false);

        let mut retries = 0u32;
        for attempt in 0..=max_retries {
            if cancel.is_cancelled() {
                return Err(EngineError::new(
                    ErrorCategory::Cancelled,
                    "Qwen request cancelled",
                    "qwen",
                    &model,
                )
                .with_ids(&req.request_id, &req.correlation_id));
            }
            let started = Instant::now();
            let resp = match run_cancellable(
                self.client.post(&endpoint).json(&payload).send(),
                cancel,
                timeout,
                deadline,
                "qwen",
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
                            "qwen",
                            &model,
                            &req.request_id,
                            &req.correlation_id,
                        )
                        .await?;
                        continue;
                    }
                    return Err(err);
                }
            };

            if !resp.status().is_success() {
                let err = map_http_error(
                    resp,
                    "qwen",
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
                        "qwen",
                        &model,
                        &req.request_id,
                        &req.correlation_id,
                    )
                    .await?;
                    continue;
                }
                return Err(err);
            }

            let val: Value = run_cancellable(
                resp.json::<Value>(),
                cancel,
                timeout,
                deadline,
                "qwen",
                &model,
                &req.request_id,
                &req.correlation_id,
            )
            .await?;

            if val.get("error").is_some() {
                return Err(EngineError::new(
                    ErrorCategory::UnexpectedProviderError,
                    "Qwen returned a provider error",
                    "qwen",
                    &model,
                )
                .with_ids(&req.request_id, &req.correlation_id));
            }
            let done_reason = val
                .get("done_reason")
                .and_then(|v| v.as_str())
                .map(|s| s.to_string());
            if matches!(done_reason.as_deref(), Some("length") | Some("max_tokens")) {
                return Err(EngineError::new(
                    ErrorCategory::TruncatedResponse,
                    "Qwen response was truncated",
                    "qwen",
                    &model,
                )
                .with_ids(&req.request_id, &req.correlation_id));
            }

            let content = extract_ollama_content(&val).ok_or_else(|| {
                EngineError::new(
                    ErrorCategory::EmptyResponse,
                    "Qwen returned empty content",
                    "qwen",
                    &model,
                )
                .with_ids(&req.request_id, &req.correlation_id)
            })?;

            let elapsed_ms = started.elapsed().as_secs_f64() * 1000.0;
            let (usage, tps, total_ms, load_ms, pe_ms, ev_ms) = extract_ollama_metrics(&val);

            return Ok(ProviderOutput {
                model,
                content,
                usage,
                finish_reason: done_reason,
                retry_count: retries,
                provider_latency_ms: elapsed_ms,
                ttft_ms: None,
                tokens_per_second: tps,
                ollama_total_ms: total_ms,
                ollama_load_ms: load_ms,
                ollama_prompt_eval_ms: pe_ms,
                ollama_eval_ms: ev_ms,
            });
        }

        Err(EngineError::new(
            ErrorCategory::UnexpectedProviderError,
            "Qwen retry loop exhausted",
            "qwen",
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
        if self.config.host.is_empty() || model.is_empty() {
            return Err(EngineError::new(
                ErrorCategory::Configuration,
                "Qwen/Ollama is not configured; set OLLAMA_HOST and QWEN_MODEL",
                "qwen",
                &model,
            )
            .with_ids(&req.request_id, &req.correlation_id));
        }

        let timeout = Duration::from_millis(
            req.read_timeout_s
                .map(|s| (s.max(0.5) * 1000.0) as u64)
                .unwrap_or(self.config.timeout_ms),
        );
        let endpoint = format!("{}/api/chat", self.config.host);
        let payload = self.build_payload(req, &model, true);
        let started = Instant::now();

        let resp = run_cancellable(
            self.client.post(&endpoint).json(&payload).send(),
            cancel,
            timeout,
            deadline,
            "qwen",
            &model,
            &req.request_id,
            &req.correlation_id,
        )
        .await?;

        if !resp.status().is_success() {
            return Err(map_http_error(
                resp,
                "qwen",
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
        let mut last_val = Value::Null;

        loop {
            let next_chunk = tokio::select! {
                biased;
                _ = cancel.cancelled() => {
                    return Err(EngineError::new(
                        ErrorCategory::Cancelled,
                        "Qwen stream cancelled in flight",
                        "qwen",
                        &model,
                    ).with_ids(&req.request_id, &req.correlation_id));
                }
                _ = tokio::time::sleep(timeout) => {
                    return Err(EngineError::new(
                        ErrorCategory::Timeout,
                        "Qwen stream timed out",
                        "qwen",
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
                    "Qwen stream interrupted",
                    "qwen",
                    &model,
                )
                .with_ids(&req.request_id, &req.correlation_id)
            })?;

            buf.push_str(&String::from_utf8_lossy(&bytes));
            while let Some(pos) = buf.find('\n') {
                let line = buf[..pos].trim().to_string();
                buf.drain(..=pos);
                if line.is_empty() {
                    continue;
                }
                if let Ok(val) = serde_json::from_str::<Value>(&line) {
                    if let Some(delta) = val
                        .get("message")
                        .and_then(|m| m.get("content"))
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
                    if val.get("done").and_then(|d| d.as_bool()) == Some(true) {
                        last_val = val;
                    }
                }
            }
        }

        let elapsed_ms = started.elapsed().as_secs_f64() * 1000.0;
        let finish_reason = last_val
            .get("done_reason")
            .and_then(|v| v.as_str())
            .map(|s| s.to_string());
        let (usage, tps, total_ms, load_ms, pe_ms, ev_ms) = extract_ollama_metrics(&last_val);

        Ok(ProviderOutput {
            model,
            content: full_content,
            usage,
            finish_reason,
            retry_count: 0,
            provider_latency_ms: elapsed_ms,
            ttft_ms,
            tokens_per_second: tps,
            ollama_total_ms: total_ms,
            ollama_load_ms: load_ms,
            ollama_prompt_eval_ms: pe_ms,
            ollama_eval_ms: ev_ms,
        })
    }

    pub async fn check_connection(&self) -> ProviderCheckResponse {
        if !self.is_configured() {
            return ProviderCheckResponse {
                provider: "qwen".to_string(),
                configured: false,
                reachable: false,
                model_available: None,
                error_category: Some(ErrorCategory::Configuration),
            };
        }
        let endpoint = format!("{}/api/tags", self.config.host);
        let resp = self
            .client
            .get(&endpoint)
            .timeout(Duration::from_secs(5))
            .send()
            .await;
        match resp {
            Ok(r) if r.status().is_success() => {
                let model_available = r.json::<Value>().await.ok().and_then(|v| {
                    let names: Vec<&str> = v
                        .get("models")?
                        .as_array()?
                        .iter()
                        .filter_map(|m| m.get("name").and_then(|s| s.as_str()))
                        .collect();
                    Some(names.iter().any(|n| *n == self.config.default_model))
                });
                ProviderCheckResponse {
                    provider: "qwen".to_string(),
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
                    provider: "qwen".to_string(),
                    configured: true,
                    reachable: false,
                    model_available: None,
                    error_category: Some(cat),
                }
            }
            Err(_) => ProviderCheckResponse {
                provider: "qwen".to_string(),
                configured: true,
                reachable: false,
                model_available: None,
                error_category: Some(ErrorCategory::ProviderUnavailable),
            },
        }
    }
}

fn extract_ollama_content(val: &Value) -> Option<String> {
    let candidates = [
        val.get("message").and_then(|m| m.get("content")),
        val.get("content"),
        val.get("response"),
        val.get("output_text"),
    ];
    for c in candidates.into_iter().flatten() {
        if let Some(s) = c.as_str() {
            if !s.trim().is_empty() {
                return Some(s.to_string());
            }
        }
    }
    None
}

fn extract_ollama_metrics(
    val: &Value,
) -> (
    TokenUsage,
    Option<f64>,
    Option<f64>,
    Option<f64>,
    Option<f64>,
    Option<f64>,
) {
    let prompt_tokens = val.get("prompt_eval_count").and_then(|v| v.as_u64());
    let completion_tokens = val.get("eval_count").and_then(|v| v.as_u64());
    let total_tokens = match (prompt_tokens, completion_tokens) {
        (Some(p), Some(c)) => Some(p + c),
        _ => None,
    };
    let total_ns = val.get("total_duration").and_then(|v| v.as_f64());
    let load_ns = val.get("load_duration").and_then(|v| v.as_f64());
    let pe_ns = val.get("prompt_eval_duration").and_then(|v| v.as_f64());
    let ev_ns = val.get("eval_duration").and_then(|v| v.as_f64());
    let tps = match (completion_tokens, ev_ns) {
        (Some(c), Some(ns)) if c > 0 && ns > 0.0 => Some((c as f64) / (ns / 1e9)),
        _ => None,
    };
    (
        TokenUsage {
            prompt_tokens,
            completion_tokens,
            total_tokens,
        },
        tps,
        total_ns.map(|ns| ns / 1e6),
        load_ns.map(|ns| ns / 1e6),
        pe_ns.map(|ns| ns / 1e6),
        ev_ns.map(|ns| ns / 1e6),
    )
}
