use crate::config::{ProviderLimit, RuntimeConfig};
use crate::contracts::{ErrorCategory, ProviderKind, ProviderMetricsSnapshot};
use crate::error::EngineError;
use std::collections::HashMap;
use std::sync::atomic::{AtomicU64, AtomicUsize, Ordering};
use std::sync::Arc;
use std::time::{Duration, Instant};
use tokio::sync::{OwnedSemaphorePermit, Semaphore};
use tokio_util::sync::CancellationToken;

struct ProviderSlotPool {
    limit: ProviderLimit,
    semaphore: Arc<Semaphore>,
    active: AtomicUsize,
    queued: AtomicUsize,
    completed_total: AtomicU64,
    failed_total: AtomicU64,
    cancelled_total: AtomicU64,
    rejected_total: AtomicU64,
}

impl ProviderSlotPool {
    fn new(limit: ProviderLimit) -> Self {
        let max_c = limit.max_concurrency.max(1);
        Self {
            semaphore: Arc::new(Semaphore::new(max_c)),
            limit,
            active: AtomicUsize::new(0),
            queued: AtomicUsize::new(0),
            completed_total: AtomicU64::new(0),
            failed_total: AtomicU64::new(0),
            cancelled_total: AtomicU64::new(0),
            rejected_total: AtomicU64::new(0),
        }
    }

    fn snapshot(&self) -> ProviderMetricsSnapshot {
        ProviderMetricsSnapshot {
            active: self.active.load(Ordering::Relaxed),
            queued: self.queued.load(Ordering::Relaxed),
            max_concurrency: self.limit.max_concurrency,
            max_queue: self.limit.max_queue,
            completed_total: self.completed_total.load(Ordering::Relaxed),
            failed_total: self.failed_total.load(Ordering::Relaxed),
            cancelled_total: self.cancelled_total.load(Ordering::Relaxed),
            rejected_total: self.rejected_total.load(Ordering::Relaxed),
        }
    }
}

struct QueueDecrementGuard<'a>(&'a AtomicUsize);
impl Drop for QueueDecrementGuard<'_> {
    fn drop(&mut self) {
        self.0.fetch_sub(1, Ordering::AcqRel);
    }
}

pub struct ScheduledPermit {
    pool: Arc<ProviderSlotPool>,
    _permit: OwnedSemaphorePermit,
    pub queue_wait_ms: f64,
}

impl Drop for ScheduledPermit {
    fn drop(&mut self) {
        self.pool.active.fetch_sub(1, Ordering::AcqRel);
    }
}

/// Independent per-provider bounded FIFO scheduler with queue-wait deadlines and cancellation.
pub struct ProviderScheduler {
    pools: HashMap<ProviderKind, Arc<ProviderSlotPool>>,
}

impl ProviderScheduler {
    pub fn new(config: &RuntimeConfig) -> Self {
        let mut pools = HashMap::new();
        pools.insert(
            ProviderKind::Amd,
            Arc::new(ProviderSlotPool::new(config.amd.limit.clone())),
        );
        pools.insert(
            ProviderKind::Gemini,
            Arc::new(ProviderSlotPool::new(config.gemini.limit.clone())),
        );
        pools.insert(
            ProviderKind::Qwen,
            Arc::new(ProviderSlotPool::new(config.ollama.limit.clone())),
        );
        Self { pools }
    }

    /// Acquire a concurrency permit for `provider` without blocking unrelated providers.
    pub async fn acquire(
        &self,
        provider: ProviderKind,
        model: &str,
        request_id: &str,
        correlation_id: &str,
        cancel: &CancellationToken,
        deadline: Option<Instant>,
    ) -> Result<ScheduledPermit, EngineError> {
        let pool = self
            .pools
            .get(&provider)
            .cloned()
            .ok_or_else(|| {
                EngineError::new(
                    ErrorCategory::Configuration,
                    "Unsupported provider",
                    provider.as_str(),
                    model,
                )
                .with_ids(request_id, correlation_id)
            })?;

        if cancel.is_cancelled() {
            pool.cancelled_total.fetch_add(1, Ordering::Relaxed);
            return Err(EngineError::new(
                ErrorCategory::Cancelled,
                "Request cancelled before scheduling",
                provider.as_str(),
                model,
            )
            .with_ids(request_id, correlation_id));
        }

        let started = Instant::now();

        // Fast path: immediate permit with zero queue wait
        if let Ok(permit) = pool.semaphore.clone().try_acquire_owned() {
            pool.active.fetch_add(1, Ordering::AcqRel);
            return Ok(ScheduledPermit {
                pool,
                _permit: permit,
                queue_wait_ms: 0.0,
            });
        }

        // Bounded queue admission check
        let prev_queued = pool.queued.fetch_add(1, Ordering::AcqRel);
        let _queue_guard = QueueDecrementGuard(&pool.queued);
        if prev_queued >= pool.limit.max_queue {
            pool.rejected_total.fetch_add(1, Ordering::Relaxed);
            return Err(EngineError::new(
                ErrorCategory::Backpressure,
                format!(
                    "{} inference queue is at capacity ({})",
                    provider.as_str(),
                    pool.limit.max_queue
                ),
                provider.as_str(),
                model,
            )
            .with_ids(request_id, correlation_id)
            .with_retryable(true));
        }

        let queue_budget = Duration::from_millis(pool.limit.queue_timeout_ms);
        let wait_limit = match deadline {
            Some(dl) => {
                let rem = dl.saturating_duration_since(Instant::now());
                if rem.is_zero() {
                    return Err(EngineError::new(
                        ErrorCategory::DeadlineExceeded,
                        "Request deadline expired while queued",
                        provider.as_str(),
                        model,
                    )
                    .with_ids(request_id, correlation_id));
                }
                rem.min(queue_budget)
            }
            None => queue_budget,
        };

        let acquire_fut = pool.semaphore.clone().acquire_owned();
        let permit_res = tokio::select! {
            biased;
            _ = cancel.cancelled() => {
                pool.cancelled_total.fetch_add(1, Ordering::Relaxed);
                return Err(EngineError::new(
                    ErrorCategory::Cancelled,
                    "Request cancelled while queued for provider capacity",
                    provider.as_str(),
                    model,
                ).with_ids(request_id, correlation_id));
            }
            _ = tokio::time::sleep(wait_limit) => {
                pool.failed_total.fetch_add(1, Ordering::Relaxed);
                return Err(EngineError::new(
                    ErrorCategory::Timeout,
                    format!("Timed out waiting in {} provider queue", provider.as_str()),
                    provider.as_str(),
                    model,
                ).with_ids(request_id, correlation_id).with_retryable(true));
            }
            res = acquire_fut => res,
        };

        let permit = permit_res.map_err(|_| {
            EngineError::new(
                ErrorCategory::InternalRuntimeError,
                "Provider semaphore closed",
                provider.as_str(),
                model,
            )
            .with_ids(request_id, correlation_id)
        })?;

        drop(_queue_guard);
        pool.active.fetch_add(1, Ordering::AcqRel);
        Ok(ScheduledPermit {
            pool,
            _permit: permit,
            queue_wait_ms: started.elapsed().as_secs_f64() * 1000.0,
        })
    }

    pub fn record_outcome(&self, provider: ProviderKind, completed: bool, cancelled: bool) {
        if let Some(pool) = self.pools.get(&provider) {
            if cancelled {
                pool.cancelled_total.fetch_add(1, Ordering::Relaxed);
            } else if completed {
                pool.completed_total.fetch_add(1, Ordering::Relaxed);
            } else {
                pool.failed_total.fetch_add(1, Ordering::Relaxed);
            }
        }
    }

    pub fn metrics(&self) -> HashMap<String, ProviderMetricsSnapshot> {
        self.pools
            .iter()
            .map(|(k, v)| (k.as_str().to_string(), v.snapshot()))
            .collect()
    }
}
