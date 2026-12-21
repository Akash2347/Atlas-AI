/**
 * Decoupled Multi-Chat Query Lifecycle Manager.
 *
 * Manages concurrent requests across multiple chats via `Map<RequestId, ActiveChatJob>`
 * outside React page component lifecycles so:
 * - Multiple chats can execute simultaneously in one browser tab.
 * - Tab/chat navigation NEVER cancels an active SSE stream.
 * - Explicit cancellation targets ONLY the selected chat/request.
 * - Out-of-order completions never overwrite newer chat state.
 * - Duplicate concurrent submissions within the SAME chat are prevented.
 * - Settled job records are bounded to prevent memory leaks.
 */

import { api, streamQuestion, type Message } from './api';
import { sanitizeErrorMessage, sanitizeStreamErrorPayload } from './errorSanitizer';

export type ChatJobStatus = 'idle' | 'running' | 'completed' | 'error' | 'stopped';

export type ActiveChatJob = {
  requestId: string;
  chatId: number | null;
  initialChatId: number | null;
  question: string;
  optimisticUserMessage: Message;
  assistantMessage: Message | null;
  status: ChatJobStatus;
  startedAtMs: number;
  sequence: number;
  dashboardProgress: string | null;
  error: string;
  explicitlyStopped: boolean;
  reconnecting: boolean;
};

type RuntimeCallbacks = {
  onChatCreated?: (chatId: number) => void;
  onRefreshChats?: () => void;
  onGenerationStateChange?: (running: boolean) => void;
};

type Listener = () => void;

type StreamFn = typeof streamQuestion;
type StopFn = (requestId: string) => Promise<unknown>;

const MAX_SETTLED_JOBS = 20;

export class ChatRuntimeManager {
  private jobs = new Map<string, ActiveChatJob>();
  private controllers = new Map<string, AbortController>();
  private listeners = new Set<Listener>();
  private callbacks: RuntimeCallbacks = {};
  private lastUserQuestion = '';
  private lastQuestionByChat = new Map<string, string>();
  private sequenceCounter = 0;
  private cachedSnapshot: readonly ActiveChatJob[] = [];
  private streamFn: StreamFn;
  private stopFn: StopFn;

  constructor(deps?: { streamFn?: StreamFn; stopFn?: StopFn }) {
    this.streamFn = deps?.streamFn ?? streamQuestion;
    this.stopFn = deps?.stopFn ?? (id => api.stopGeneration(id));
  }

  setCallbacks(callbacks: RuntimeCallbacks): void {
    this.callbacks = callbacks;
  }

  subscribe = (listener: Listener): (() => void) => {
    this.listeners.add(listener);
    return () => {
      this.listeners.delete(listener);
    };
  };

  /** Immutable array snapshot of all tracked jobs for React `useSyncExternalStore`. */
  getJobsSnapshot = (): readonly ActiveChatJob[] => this.cachedSnapshot;

  /**
   * Backward-compatible snapshot accessor:
   * - If `chatId` is passed, returns the most recent job matching that chat.
   * - If omitted, returns the most recently started job overall (preferring running jobs).
   */
  getSnapshot = (chatId?: number | null): ActiveChatJob | null => {
    if (chatId !== undefined) {
      return this.getJobForChat(chatId);
    }
    const all = this.cachedSnapshot;
    if (all.length === 0) return null;
    for (let i = all.length - 1; i >= 0; i--) {
      if (all[i].status === 'running') return all[i];
    }
    return all[all.length - 1];
  };

  getJob(requestId: string): ActiveChatJob | null {
    return this.jobs.get(requestId) ?? null;
  }

  /** Returns the latest job associated with `chatId` (prevents stale older jobs from masking newer ones). */
  getJobForChat(chatId: number | null): ActiveChatJob | null {
    let best: ActiveChatJob | null = null;
    for (const job of this.jobs.values()) {
      const matches =
        chatId === null
          ? job.chatId === null
          : job.chatId === chatId;
      if (!matches) continue;
      if (!best || job.sequence > best.sequence) {
        best = job;
      }
    }
    return best;
  }

  isRunning(chatId?: number | null): boolean {
    if (chatId !== undefined) {
      const job = this.getJobForChat(chatId);
      return job?.status === 'running';
    }
    for (const job of this.jobs.values()) {
      if (job.status === 'running') return true;
    }
    return false;
  }

  hasRunningJob(): boolean {
    return this.isRunning();
  }

  activeJobCount(): number {
    let count = 0;
    for (const job of this.jobs.values()) {
      if (job.status === 'running') count++;
    }
    return count;
  }

  getLastUserQuestion(chatId?: number | null): string {
    if (chatId !== undefined) {
      return this.lastQuestionByChat.get(String(chatId)) ?? this.lastUserQuestion;
    }
    return this.lastUserQuestion;
  }

  private rebuildSnapshot(): void {
    this.cachedSnapshot = Array.from(this.jobs.values()).sort((a, b) => a.sequence - b.sequence);
  }

  private emit(): void {
    this.rebuildSnapshot();
    for (const listener of this.listeners) {
      listener();
    }
  }

  private pruneSettledJobs(): void {
    const settled = Array.from(this.jobs.values())
      .filter(j => j.status !== 'running')
      .sort((a, b) => a.sequence - b.sequence);
    const excess = settled.length - MAX_SETTLED_JOBS;
    if (excess > 0) {
      for (let i = 0; i < excess; i++) {
        this.jobs.delete(settled[i].requestId);
      }
    }
  }

  private updateJob(requestId: string, patch: Partial<ActiveChatJob>): void {
    const existing = this.jobs.get(requestId);
    if (!existing) return;
    this.jobs.set(requestId, { ...existing, ...patch });
    this.pruneSettledJobs();
    this.emit();
  }

  /**
   * Starts a new analytical query for `targetChatId`.
   * - Allows multiple DIFFERENT chats to run concurrently.
   * - Rejects duplicate concurrent submissions targeting the SAME chat.
   */
  startQuery(rawQuestion: string, targetChatId: number | null): boolean {
    let question = rawQuestion.trim();
    if (!question) return false;
    if (this.isRunning(targetChatId)) {
      return false;
    }
    const chatKey = String(targetChatId);
    const priorQuestion = this.lastQuestionByChat.get(chatKey) ?? this.lastUserQuestion;
    if (/^should i retry this analysis\??$/i.test(question) && priorQuestion) {
      question = priorQuestion;
    }

    this.lastUserQuestion = question;
    this.lastQuestionByChat.set(chatKey, question);

    const requestId =
      typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function'
        ? crypto.randomUUID()
        : `req-${Date.now()}-${Math.random().toString(36).slice(2, 10)}`;
    const controller = new AbortController();
    this.controllers.set(requestId, controller);

    const optimisticUserMessage: Message = {
      id: `pending-${requestId}`,
      role: 'user',
      content: question,
    };

    const job: ActiveChatJob = {
      requestId,
      chatId: targetChatId,
      initialChatId: targetChatId,
      question,
      optimisticUserMessage,
      assistantMessage: null,
      status: 'running',
      startedAtMs: Date.now(),
      sequence: ++this.sequenceCounter,
      dashboardProgress: null,
      error: '',
      explicitlyStopped: false,
      reconnecting: false,
    };
    this.jobs.set(requestId, job);
    this.callbacks.onGenerationStateChange?.(true);
    this.emit();

    void this.runStream(requestId, question, targetChatId, controller);
    return true;
  }

  private async runStream(
    requestId: string,
    question: string,
    initialChatId: number | null,
    controller: AbortController,
  ): Promise<void> {
    let answered = false;

    try {
      await this.streamFn(
        question,
        initialChatId,
        event => {
          const currentJob = this.jobs.get(requestId);
          if (!currentJob) return;
          if (event.kind === 'progress') {
            if (event.data.component === 'dashboard' && event.data.detail) {
              this.updateJob(requestId, { dashboardProgress: event.data.detail });
            }
            return;
          }
          if (event.kind === 'answer') {
            answered = true;
            const resolvedChatId = event.data.chat_id;
            const assistantMessage: Message = {
              id: event.data.message_id,
              role: 'assistant',
              content: event.data.answer,
              result: event.data.result,
            };
            this.lastQuestionByChat.set(String(resolvedChatId), question);
            this.updateJob(requestId, {
              chatId: resolvedChatId,
              assistantMessage,
              status: 'completed',
              dashboardProgress: null,
              reconnecting: false,
            });
            if (initialChatId === null) {
              this.callbacks.onChatCreated?.(resolvedChatId);
            }
            this.callbacks.onRefreshChats?.();
          } else if (event.kind === 'error') {
            answered = true;
            const sanitized = sanitizeStreamErrorPayload(event.data);
            const mergedResult = {
              ...(event.data.result ?? { rows: [], columns: [], row_count: 0, truncated: false }),
              follow_up_suggestions: sanitized.followUpSuggestions,
            };
            const resolvedChatId = event.data.chat_id ?? currentJob.chatId ?? null;
            const assistantMessage: Message = {
              id: `error-${requestId}`,
              role: 'assistant',
              content: sanitized.message,
              result: mergedResult,
            };
            this.updateJob(requestId, {
              chatId: resolvedChatId,
              assistantMessage,
              status: 'error',
              dashboardProgress: null,
              reconnecting: false,
            });
            if (initialChatId === null && event.data.chat_id) {
              this.callbacks.onChatCreated?.(event.data.chat_id);
            }
            this.callbacks.onRefreshChats?.();
          } else if (event.kind === 'cancelled') {
            answered = true;
            this.updateJob(requestId, {
              status: 'stopped',
              dashboardProgress: null,
              explicitlyStopped: true,
              reconnecting: false,
            });
          }
        },
        controller.signal,
        requestId,
      );

      const postJob = this.jobs.get(requestId);
      if (
        !answered &&
        !controller.signal.aborted &&
        postJob &&
        postJob.status === 'running'
      ) {
        this.updateJob(requestId, {
          status: 'error',
          error: 'Something went wrong while processing your request. Please try again.',
          dashboardProgress: null,
          reconnecting: false,
        });
      }
    } catch (err) {
      const errJob = this.jobs.get(requestId);
      if (!errJob) return;
      if (controller.signal.aborted || errJob.explicitlyStopped) {
        this.updateJob(requestId, { status: 'stopped', dashboardProgress: null, reconnecting: false });
      } else {
        this.updateJob(requestId, {
          status: 'error',
          error: sanitizeErrorMessage(err, 'stream'),
          dashboardProgress: null,
          reconnecting: false,
        });
      }
    } finally {
      if (this.controllers.get(requestId) === controller) {
        this.controllers.delete(requestId);
      }
      this.callbacks.onGenerationStateChange?.(this.hasRunningJob());
      this.callbacks.onRefreshChats?.();
    }
  }

  /** Stop a specific running request by `requestId` without affecting sibling chats. */
  stopRequest(requestId: string): void {
    const job = this.jobs.get(requestId);
    if (!job || job.status !== 'running') return;
    this.updateJob(requestId, {
      status: 'stopped',
      dashboardProgress: null,
      explicitlyStopped: true,
      reconnecting: false,
    });
    void this.stopFn(requestId).catch(() => {});
    const ctrl = this.controllers.get(requestId);
    ctrl?.abort();
    this.controllers.delete(requestId);
    this.callbacks.onGenerationStateChange?.(this.hasRunningJob());
  }

  /** Stop the running job for a specific chat (without affecting other chats). */
  stopJobForChat(chatId: number | null): void {
    const job = this.getJobForChat(chatId);
    if (job && job.status === 'running') {
      this.stopRequest(job.requestId);
    }
  }

  /** Backward-compatible helper: stops the most recent running job (or the specified requestId). */
  stopActiveJob(requestId?: string): void {
    if (requestId) {
      this.stopRequest(requestId);
      return;
    }
    const latest = this.getSnapshot();
    if (latest && latest.status === 'running') {
      this.stopRequest(latest.requestId);
    }
  }

  /** Clears a finished (non-running) job record after it has been acknowledged/persisted. */
  clearSettledJob(requestId?: string): void {
    if (requestId) {
      const job = this.jobs.get(requestId);
      if (!job || job.status === 'running') return;
      this.jobs.delete(requestId);
      this.emit();
      return;
    }
    let changed = false;
    for (const [id, job] of this.jobs.entries()) {
      if (job.status !== 'running') {
        this.jobs.delete(id);
        changed = true;
      }
    }
    if (changed) this.emit();
  }

  /** Full reset on explicit user logout. */
  resetOnLogout(): void {
    for (const [reqId, job] of this.jobs.entries()) {
      if (job.status === 'running') {
        void this.stopFn(reqId).catch(() => {});
      }
    }
    for (const ctrl of this.controllers.values()) {
      ctrl.abort();
    }
    this.controllers.clear();
    this.jobs.clear();
    this.lastUserQuestion = '';
    this.lastQuestionByChat.clear();
    this.callbacks.onGenerationStateChange?.(false);
    this.emit();
  }
}

export const chatRuntime = new ChatRuntimeManager();
