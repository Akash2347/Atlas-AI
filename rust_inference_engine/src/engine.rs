use crate::config::RuntimeConfig;
use crate::contracts::{
    CancelResponse, ErrorCategory, InferenceChunk, InferenceRequest, InferenceResponse,
    InferenceTelemetry, OperationKind, ProviderCheckResponse, ProviderKind,
    ProviderMetricsSnapshot, ReadinessResponse, RequestLifecycleState, RequestStatusResponse,
    CONTRACT_VERSION,
};
use crate::error::{parse_json_object, strip_code_fences, EngineError};
use crate::providers::amd::AmdAdapter;
use crate::providers::gemini::GeminiAdapter;
use crate::providers::ollama::OllamaAdapter;
use crate::providers::ProviderOutput;
use crate::registry::RequestRegistry;
use crate::scheduler::ProviderScheduler;
use serde_json::json;
use std::collections::HashMap;
use std::sync::Arc;
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};
use tokio::sync::mpsc;
use uuid::Uuid;

pub struct InferenceEngine {
    pub config: RuntimeConfig,
    pub registry: RequestRegistry,
    pub scheduler: ProviderScheduler,
    amd: AmdAdapter,
    gemini: GeminiAdapter,
    ollama: OllamaAdapter,
}

impl InferenceEngine {
    pub fn new(config: RuntimeConfig) -> Arc<Self> {
        let secrets = config.redacted_secrets();
        let registry = RequestRegistry::new(config.max_completed_history);
        let scheduler = ProviderScheduler::new(&config);
        let amd = AmdAdapter::new(config.amd.clone(), secrets.clone());
        let gemini = GeminiAdapter::new(config.gemini.clone(), secrets.clone());
        let ollama = OllamaAdapter::new(config.ollama.clone(), secrets);
        Arc::new(Self {
            config,
            registry,
            scheduler,
            amd,
            gemini,
            ollama,
        })
    }

    pub fn readiness(&self) -> ReadinessResponse {
        let mut providers = HashMap::new();
        providers.insert("amd".to_string(), self.amd.is_configured());
        providers.insert("gemini".to_string(), self.gemini.is_configured());
        providers.insert("qwen".to_string(), self.ollama.is_configured());
        let ready = providers.values().any(|&v| v);
        ReadinessResponse {
            ready,
            contract_version: CONTRACT_VERSION.to_string(),
            providers,
        }
    }

    pub fn cancel(&self, request_id: &str, reason: &str) -> CancelResponse {
        self.registry.cancel(request_id, reason)
    }

    pub fn status(&self, request_id: &str) -> Option<RequestStatusResponse> {
        self.registry.status(request_id)
    }

    pub fn metrics(&self) -> HashMap<String, ProviderMetricsSnapshot> {
        self.scheduler.metrics()
    }

    pub async fn check_provider(&self, provider: ProviderKind) -> ProviderCheckResponse {
        match provider {
            ProviderKind::Amd => self.amd.check_connection().await,
            ProviderKind::Gemini => self.gemini.check_connection().await,
            ProviderKind::Qwen => self.ollama.check_connection().await,
        }
    }

    fn normalize_request(&self, mut req: InferenceRequest) -> Result<InferenceRequest, EngineError> {
        if req.request_id.trim().is_empty() {
            req.request_id = Uuid::new_v4().to_string();
        }
        if req.correlation_id.trim().is_empty() {
            req.correlation_id = format!("corr_{}", &req.request_id[..req.request_id.len().min(12)]);
        }
        if req.messages.is_empty() {
            return Err(EngineError::new(
                ErrorCategory::InvalidRequest,
                "InferenceRequest.messages must not be empty",
                req.provider.as_str(),
                &req.model,
            )
            .with_ids(&req.request_id, &req.correlation_id));
        }
        if !req.contract_version.starts_with("1.") {
            return Err(EngineError::new(
                ErrorCategory::InvalidRequest,
                format!("Unsupported contract_version: {}", req.contract_version),
                req.provider.as_str(),
                &req.model,
            )
            .with_ids(&req.request_id, &req.correlation_id));
        }
        Ok(req)
    }

    fn resolve_deadline(req: &InferenceRequest) -> Option<Instant> {
        let epoch = req.deadline_epoch_s?;
        let now_epoch = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .ok()?
            .as_secs_f64();
        let rem = (epoch - now_epoch).max(0.0);
        Some(Instant::now() + Duration::from_secs_f64(rem))
    }

    fn resolve_model_label(&self, req: &InferenceRequest) -> String {
        if !req.model.trim().is_empty() {
            return req.model.trim().to_string();
        }
        match req.provider {
            ProviderKind::Amd => self.amd.resolve_model(req),
            ProviderKind::Gemini => self.config.gemini.primary_model.clone(),
            ProviderKind::Qwen => self.ollama.resolve_model(req),
        }
    }

    pub async fn execute(
        self: &Arc<Self>,
        raw_req: InferenceRequest,
        require_json: bool,
    ) -> Result<InferenceResponse, EngineError> {
        let mut req = self.normalize_request(raw_req)?;
        if require_json {
            req.operation = OperationKind::GenerateJson;
            req.response_format = "json".to_string();
        }
        let model_label = self.resolve_model_label(&req);
        let deadline = Self::resolve_deadline(&req);
        let total_started = Instant::now();

        let cancel = self
            .registry
            .register(
                req.request_id.clone(),
                req.correlation_id.clone(),
                req.provider.as_str().to_string(),
                model_label.clone(),
            )
            .map_err(|msg| {
                EngineError::new(
                    ErrorCategory::InvalidRequest,
                    msg,
                    req.provider.as_str(),
                    &model_label,
                )
                .with_ids(&req.request_id, &req.correlation_id)
            })?;

        let permit = match self
            .scheduler
            .acquire(
                req.provider,
                &model_label,
                &req.request_id,
                &req.correlation_id,
                &cancel,
                deadline,
            )
            .await
        {
            Ok(p) => p,
            Err(err) => {
                let state = match err.category {
                    ErrorCategory::Cancelled => RequestLifecycleState::Cancelled,
                    ErrorCategory::Timeout | ErrorCategory::DeadlineExceeded => {
                        RequestLifecycleState::TimedOut
                    }
                    _ => RequestLifecycleState::Failed,
                };
                self.registry
                    .mark_terminal(&req.request_id, state, Some(err.category));
                return Err(err);
            }
        };

        self.registry.mark_running(&req.request_id);
        let queue_wait_ms = permit.queue_wait_ms;

        // Explicit dispatch to the configured provider ONLY (never cross-provider fallback).
        let provider_res: Result<ProviderOutput, EngineError> = match req.provider {
            ProviderKind::Amd => self.amd.generate(&req, &cancel, deadline).await,
            ProviderKind::Gemini => self.gemini.generate(&req, &cancel, deadline).await,
            ProviderKind::Qwen => self.ollama.generate(&req, &cancel, deadline).await,
        };

        drop(permit);

        let output = match provider_res {
            Ok(out) => out,
            Err(err) => {
                let is_cancel = err.category == ErrorCategory::Cancelled;
                let state = if is_cancel {
                    RequestLifecycleState::Cancelled
                } else if matches!(
                    err.category,
                    ErrorCategory::Timeout | ErrorCategory::DeadlineExceeded
                ) {
                    RequestLifecycleState::TimedOut
                } else {
                    RequestLifecycleState::Failed
                };
                self.scheduler.record_outcome(req.provider, false, is_cancel);
                self.registry
                    .mark_terminal(&req.request_id, state, Some(err.category));
                return Err(err);
            }
        };

        let parsed_json = if require_json || req.operation == OperationKind::GenerateJson {
            let parsed = if req.provider == ProviderKind::Qwen {
                // Mirror QwenClient._normalise_response: plain prose is valid provider content
                // and wraps into {"answer": text, "description": "", "visualization": {}}.
                let stripped = strip_code_fences(&output.content);
                if stripped.starts_with('{') || stripped.starts_with('[') {
                    parse_json_object(&output.content, "qwen", &output.model)
                } else {
                    Ok(json!({
                        "answer": output.content.trim(),
                        "description": "",
                        "visualization": {},
                    }))
                }
            } else {
                parse_json_object(&output.content, req.provider.as_str(), &output.model)
            };
            match parsed {
                Ok(val) => Some(val),
                Err(err) => {
                    let err = err.with_ids(&req.request_id, &req.correlation_id);
                    self.scheduler.record_outcome(req.provider, false, false);
                    self.registry.mark_terminal(
                        &req.request_id,
                        RequestLifecycleState::Failed,
                        Some(err.category),
                    );
                    return Err(err);
                }
            }
        } else {
            None
        };

        let total_duration_ms = total_started.elapsed().as_secs_f64() * 1000.0;
        self.scheduler.record_outcome(req.provider, true, false);
        self.registry
            .mark_terminal(&req.request_id, RequestLifecycleState::Completed, None);

        tracing::info!(
            request_id = %req.request_id,
            correlation_id = %req.correlation_id,
            provider = %req.provider.as_str(),
            model = %output.model,
            queue_wait_ms = queue_wait_ms,
            provider_latency_ms = output.provider_latency_ms,
            total_duration_ms = total_duration_ms,
            retry_count = output.retry_count,
            prompt_tokens = ?output.usage.prompt_tokens,
            completion_tokens = ?output.usage.completion_tokens,
            "INFERENCE_COMPLETED"
        );

        Ok(InferenceResponse {
            contract_version: CONTRACT_VERSION.to_string(),
            request_id: req.request_id,
            correlation_id: req.correlation_id,
            provider: req.provider.as_str().to_string(),
            model: output.model,
            content: output.content,
            parsed_json,
            usage: output.usage,
            telemetry: InferenceTelemetry {
                queue_wait_ms,
                provider_latency_ms: output.provider_latency_ms,
                total_duration_ms,
                ttft_ms: output.ttft_ms,
                tokens_per_second: output.tokens_per_second,
                retry_count: output.retry_count,
                finish_reason: output.finish_reason,
                transport: "rust_reqwest".to_string(),
                ollama_total_ms: output.ollama_total_ms,
                ollama_load_ms: output.ollama_load_ms,
                ollama_prompt_eval_ms: output.ollama_prompt_eval_ms,
                ollama_eval_ms: output.ollama_eval_ms,
            },
        })
    }

    pub async fn start_stream(
        self: &Arc<Self>,
        raw_req: InferenceRequest,
    ) -> Result<(String, mpsc::Receiver<InferenceChunk>), EngineError> {
        let mut req = self.normalize_request(raw_req)?;
        req.operation = OperationKind::Stream;
        req.stream = true;
        let model_label = self.resolve_model_label(&req);
        let deadline = Self::resolve_deadline(&req);
        let cancel = self
            .registry
            .register(
                req.request_id.clone(),
                req.correlation_id.clone(),
                req.provider.as_str().to_string(),
                model_label.clone(),
            )
            .map_err(|msg| {
                EngineError::new(
                    ErrorCategory::InvalidRequest,
                    msg,
                    req.provider.as_str(),
                    &model_label,
                )
                .with_ids(&req.request_id, &req.correlation_id)
            })?;

        let (tx, rx) = mpsc::channel::<InferenceChunk>(64);
        let request_id = req.request_id.clone();
        let engine = Arc::clone(self);

        tokio::spawn(async move {
            let total_started = Instant::now();
            let permit = match engine
                .scheduler
                .acquire(
                    req.provider,
                    &model_label,
                    &req.request_id,
                    &req.correlation_id,
                    &cancel,
                    deadline,
                )
                .await
            {
                Ok(p) => p,
                Err(err) => {
                    let state = if err.category == ErrorCategory::Cancelled {
                        RequestLifecycleState::Cancelled
                    } else {
                        RequestLifecycleState::Failed
                    };
                    engine
                        .registry
                        .mark_terminal(&req.request_id, state, Some(err.category));
                    let _ = tx
                        .send(InferenceChunk {
                            request_id: req.request_id.clone(),
                            delta: String::new(),
                            done: true,
                            usage: None,
                            finish_reason: None,
                            telemetry: None,
                            error: Some(err.to_body()),
                        })
                        .await;
                    return;
                }
            };

            engine.registry.mark_running(&req.request_id);
            let queue_wait_ms = permit.queue_wait_ms;

            let res = match req.provider {
                ProviderKind::Amd => engine.amd.stream(&req, tx.clone(), &cancel, deadline).await,
                ProviderKind::Gemini => {
                    engine
                        .gemini
                        .stream(&req, tx.clone(), &cancel, deadline)
                        .await
                }
                ProviderKind::Qwen => {
                    engine
                        .ollama
                        .stream(&req, tx.clone(), &cancel, deadline)
                        .await
                }
            };
            drop(permit);

            match res {
                Ok(out) => {
                    let total_duration_ms = total_started.elapsed().as_secs_f64() * 1000.0;
                    engine.scheduler.record_outcome(req.provider, true, false);
                    engine.registry.mark_terminal(
                        &req.request_id,
                        RequestLifecycleState::Completed,
                        None,
                    );
                    let _ = tx
                        .send(InferenceChunk {
                            request_id: req.request_id,
                            delta: String::new(),
                            done: true,
                            usage: Some(out.usage),
                            finish_reason: out.finish_reason.clone(),
                            telemetry: Some(InferenceTelemetry {
                                queue_wait_ms,
                                provider_latency_ms: out.provider_latency_ms,
                                total_duration_ms,
                                ttft_ms: out.ttft_ms,
                                tokens_per_second: out.tokens_per_second,
                                retry_count: out.retry_count,
                                finish_reason: out.finish_reason,
                                transport: "rust_reqwest".to_string(),
                                ollama_total_ms: out.ollama_total_ms,
                                ollama_load_ms: out.ollama_load_ms,
                                ollama_prompt_eval_ms: out.ollama_prompt_eval_ms,
                                ollama_eval_ms: out.ollama_eval_ms,
                            }),
                            error: None,
                        })
                        .await;
                }
                Err(err) => {
                    let is_cancel = err.category == ErrorCategory::Cancelled;
                    let state = if is_cancel {
                        RequestLifecycleState::Cancelled
                    } else if matches!(
                        err.category,
                        ErrorCategory::Timeout | ErrorCategory::DeadlineExceeded
                    ) {
                        RequestLifecycleState::TimedOut
                    } else {
                        RequestLifecycleState::Failed
                    };
                    engine
                        .scheduler
                        .record_outcome(req.provider, false, is_cancel);
                    engine
                        .registry
                        .mark_terminal(&req.request_id, state, Some(err.category));
                    let _ = tx
                        .send(InferenceChunk {
                            request_id: req.request_id,
                            delta: String::new(),
                            done: true,
                            usage: None,
                            finish_reason: None,
                            telemetry: None,
                            error: Some(err.to_body()),
                        })
                        .await;
                }
            }
        });

        Ok((request_id, rx))
    }
}
