use crate::contracts::{
    CancelOutcome, CancelResponse, ErrorCategory, RequestLifecycleState, RequestStatusResponse,
};
use std::collections::{HashMap, VecDeque};
use std::sync::RwLock;
use std::time::Instant;
use tokio_util::sync::CancellationToken;

struct RequestRecord {
    request_id: String,
    correlation_id: String,
    provider: String,
    model: String,
    state: RequestLifecycleState,
    started_at: Instant,
    finished_at: Option<Instant>,
    cancel_token: CancellationToken,
    cancel_reason: Option<String>,
    error_category: Option<ErrorCategory>,
}

pub struct RequestRegistry {
    records: RwLock<HashMap<String, RequestRecord>>,
    completed_order: RwLock<VecDeque<String>>,
    max_completed_history: usize,
}

impl RequestRegistry {
    pub fn new(max_completed_history: usize) -> Self {
        Self {
            records: RwLock::new(HashMap::new()),
            completed_order: RwLock::new(VecDeque::new()),
            max_completed_history: max_completed_history.max(16),
        }
    }

    /// Register a new active request. Rejects duplicate in-flight request IDs.
    pub fn register(
        &self,
        request_id: String,
        correlation_id: String,
        provider: String,
        model: String,
    ) -> Result<CancellationToken, String> {
        let mut map = self.records.write().unwrap();
        if let Some(existing) = map.get(&request_id) {
            if matches!(
                existing.state,
                RequestLifecycleState::Queued
                    | RequestLifecycleState::Running
                    | RequestLifecycleState::Cancelling
            ) {
                return Err(format!("Duplicate active request_id: {request_id}"));
            }
        }
        let token = CancellationToken::new();
        map.insert(
            request_id.clone(),
            RequestRecord {
                request_id,
                correlation_id,
                provider,
                model,
                state: RequestLifecycleState::Queued,
                started_at: Instant::now(),
                finished_at: None,
                cancel_token: token.clone(),
                cancel_reason: None,
                error_category: None,
            },
        );
        Ok(token)
    }

    pub fn mark_running(&self, request_id: &str) {
        let mut map = self.records.write().unwrap();
        if let Some(rec) = map.get_mut(request_id) {
            if rec.state == RequestLifecycleState::Queued {
                rec.state = RequestLifecycleState::Running;
            }
        }
    }

    pub fn mark_terminal(
        &self,
        request_id: &str,
        state: RequestLifecycleState,
        error_category: Option<ErrorCategory>,
    ) {
        {
            let mut map = self.records.write().unwrap();
            if let Some(rec) = map.get_mut(request_id) {
                if !matches!(
                    rec.state,
                    RequestLifecycleState::Completed
                        | RequestLifecycleState::Cancelled
                        | RequestLifecycleState::Failed
                        | RequestLifecycleState::TimedOut
                ) {
                    rec.state = state;
                    rec.finished_at = Some(Instant::now());
                    rec.error_category = error_category;
                }
            }
        }
        self.record_completed_and_prune(request_id.to_string());
    }

    fn record_completed_and_prune(&self, request_id: String) {
        let mut order = self.completed_order.write().unwrap();
        order.push_back(request_id);
        let mut to_evict = Vec::new();
        while order.len() > self.max_completed_history {
            if let Some(old_id) = order.pop_front() {
                to_evict.push(old_id);
            }
        }
        drop(order);
        if !to_evict.is_empty() {
            let mut map = self.records.write().unwrap();
            for old_id in to_evict {
                if let Some(rec) = map.get(&old_id) {
                    if rec.finished_at.is_some() {
                        map.remove(&old_id);
                    }
                }
            }
        }
    }

    /// Explicitly cancel a single request by ID without affecting any sibling request.
    pub fn cancel(&self, request_id: &str, reason: &str) -> CancelResponse {
        let mut map = self.records.write().unwrap();
        let Some(rec) = map.get_mut(request_id) else {
            return CancelResponse {
                request_id: request_id.to_string(),
                outcome: CancelOutcome::NotFound,
                terminated: false,
            };
        };
        match rec.state {
            RequestLifecycleState::Queued => {
                rec.state = RequestLifecycleState::Cancelling;
                rec.cancel_reason = Some(reason.to_string());
                rec.cancel_token.cancel();
                CancelResponse {
                    request_id: request_id.to_string(),
                    outcome: CancelOutcome::CancelledQueued,
                    terminated: true,
                }
            }
            RequestLifecycleState::Running => {
                rec.state = RequestLifecycleState::Cancelling;
                rec.cancel_reason = Some(reason.to_string());
                rec.cancel_token.cancel();
                CancelResponse {
                    request_id: request_id.to_string(),
                    outcome: CancelOutcome::CancelledInFlight,
                    terminated: true,
                }
            }
            RequestLifecycleState::Cancelling | RequestLifecycleState::Cancelled => CancelResponse {
                request_id: request_id.to_string(),
                outcome: CancelOutcome::AlreadyCancelled,
                terminated: true,
            },
            RequestLifecycleState::Completed
            | RequestLifecycleState::Failed
            | RequestLifecycleState::TimedOut => CancelResponse {
                request_id: request_id.to_string(),
                outcome: CancelOutcome::AlreadyCompleted,
                terminated: false,
            },
        }
    }

    pub fn cancel_all_active(&self, reason: &str) -> usize {
        let mut map = self.records.write().unwrap();
        let mut count = 0;
        for rec in map.values_mut() {
            if matches!(
                rec.state,
                RequestLifecycleState::Queued | RequestLifecycleState::Running
            ) {
                rec.state = RequestLifecycleState::Cancelling;
                rec.cancel_reason = Some(reason.to_string());
                rec.cancel_token.cancel();
                count += 1;
            }
        }
        count
    }

    pub fn status(&self, request_id: &str) -> Option<RequestStatusResponse> {
        let map = self.records.read().unwrap();
        let rec = map.get(request_id)?;
        let end = rec.finished_at.unwrap_or_else(Instant::now);
        Some(RequestStatusResponse {
            request_id: rec.request_id.clone(),
            correlation_id: rec.correlation_id.clone(),
            provider: rec.provider.clone(),
            model: rec.model.clone(),
            state: rec.state,
            elapsed_ms: end.duration_since(rec.started_at).as_secs_f64() * 1000.0,
            cancel_reason: rec.cancel_reason.clone(),
            error_category: rec.error_category,
        })
    }
}
