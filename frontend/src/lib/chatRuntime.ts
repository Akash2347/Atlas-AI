/**
 * Decoupled Chat Query Lifecycle Manager.
 *
 * Runs outside React page component lifecycles so navigating between Dashboard,
 * Schema Explorer, Data Sources, History, and Settings NEVER cancels an active
 * SQL generation / execution / Qwen interpretation stream.
 *
 * Guarantees:
 * - Tab navigation does NOT abort the AbortController or call /api/chat/stop.
 * - Explicit user cancellation (stopActiveJob) DOES abort and call /api/chat/stop.
 * - Prevents duplicate concurrent query submissions.
 * - Preserves live progress and terminal results across navigation and remounts.
 */

import { api, streamQuestion, type Message } from './api';
import { sanitizeErrorMessage, sanitizeStreamErrorPayload } from './errorSanitizer';

export type ChatJobStatus = 'idle' | 'running' | 'completed' | 'error' | 'stopped';

export type ActiveChatJob = {
  requestId: string;
  chatId: number | null;
  question: string;
  optimisticUserMessage: Message;
  assistantMessage: Message | null;
  status: ChatJobStatus;
  startedAtMs: number;
  dashboardProgress: string | null;
  error: string;
  explicitlyStopped: boolean;
};

type RuntimeCallbacks = {
  onChatCreated?: (chatId: number) => void;
  onRefreshChats?: () => void;
  onGenerationStateChange?: (running: boolean) => void;
};

type Listener = () => void;

type StreamFn = typeof streamQuestion;
type StopFn = (requestId: string) => Promise<unknown>;

export class ChatRuntimeManager {
  private job: ActiveChatJob | null = null;
  private controller: AbortController | null = null;
  private listeners = new Set<Listener>();
  private callbacks: RuntimeCallbacks = {};
  private lastUserQuestion = '';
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

  getSnapshot = (): ActiveChatJob | null => this.job;

  isRunning(): boolean {
    return this.job?.status === 'running';
  }

  getLastUserQuestion(): string {
    return this.lastUserQuestion;
  }

  private emit(): void {
    for (const listener of this.listeners) {
      listener();
    }
  }

  private updateJob(patch: Partial<ActiveChatJob>): void {
    if (!this.job) return;
    this.job = { ...this.job, ...patch };
    this.emit();
  }

  /**
   * Starts a new analytical query if none is currently running.
   * Returns true if started, false if rejected as a duplicate in-flight request.
   */
  startQuery(rawQuestion: string, targetChatId: number | null): boolean {
    let question = rawQuestion.trim();
    if (!question) return false;
    if (this.job?.status === 'running') {
      // Prevent duplicate concurrent query execution
      return false;
    }
    if (/^should i retry this analysis\??$/i.test(question) && this.lastUserQuestion) {
      question = this.lastUserQuestion;
    }

    this.lastUserQuestion = question;
    const requestId =
      typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function'
        ? crypto.randomUUID()
        : `req-${Date.now()}-${Math.random().toString(36).slice(2, 10)}`;
    const controller = new AbortController();
    this.controller = controller;

    const optimisticUserMessage: Message = {
      id: `pending-${requestId}`,
      role: 'user',
      content: question,
    };

    this.job = {
      requestId,
      chatId: targetChatId,
      question,
      optimisticUserMessage,
      assistantMessage: null,
      status: 'running',
      startedAtMs: Date.now(),
      dashboardProgress: null,
      error: '',
      explicitlyStopped: false,
    };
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
          if (this.job?.requestId !== requestId) return;
          if (event.kind === 'progress') {
            if (event.data.component === 'dashboard' && event.data.detail) {
              this.updateJob({ dashboardProgress: event.data.detail });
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
            this.updateJob({
              chatId: resolvedChatId,
              assistantMessage,
              status: 'completed',
              dashboardProgress: null,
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
            const resolvedChatId = event.data.chat_id ?? this.job?.chatId ?? null;
            const assistantMessage: Message = {
              id: `error-${requestId}`,
              role: 'assistant',
              content: sanitized.message,
              result: mergedResult,
            };
            this.updateJob({
              chatId: resolvedChatId,
              assistantMessage,
              status: 'error',
              dashboardProgress: null,
            });
            if (initialChatId === null && event.data.chat_id) {
              this.callbacks.onChatCreated?.(event.data.chat_id);
            }
            this.callbacks.onRefreshChats?.();
          } else if (event.kind === 'cancelled') {
            answered = true;
            this.updateJob({
              status: 'stopped',
              dashboardProgress: null,
              explicitlyStopped: true,
            });
          }
        },
        controller.signal,
        requestId,
      );

      if (
        !answered &&
        !controller.signal.aborted &&
        this.job?.requestId === requestId &&
        this.job.status === 'running'
      ) {
        this.updateJob({
          status: 'error',
          error: 'Something went wrong while processing your request. Please try again.',
          dashboardProgress: null,
        });
      }
    } catch (err) {
      if (this.job?.requestId !== requestId) return;
      if (controller.signal.aborted || this.job.explicitlyStopped) {
        this.updateJob({ status: 'stopped', dashboardProgress: null });
      } else {
        this.updateJob({
          status: 'error',
          error: sanitizeErrorMessage(err, 'stream'),
          dashboardProgress: null,
        });
      }
    } finally {
      if (this.job?.requestId === requestId) {
        if (this.controller === controller) {
          this.controller = null;
        }
        this.callbacks.onGenerationStateChange?.(false);
        this.callbacks.onRefreshChats?.();
      }
    }
  }

  /**
   * Explicit user cancellation (clicking Stop).
   * Aborts the active fetch AND signals the backend /api/chat/stop endpoint.
   */
  stopActiveJob(): void {
    if (!this.job || this.job.status !== 'running') return;
    const reqId = this.job.requestId;
    this.updateJob({
      status: 'stopped',
      dashboardProgress: null,
      explicitlyStopped: true,
    });
    void this.stopFn(reqId).catch(() => {});
    this.controller?.abort();
    this.controller = null;
    this.callbacks.onGenerationStateChange?.(false);
  }

  /** Clears a finished (non-running) job record after it has been acknowledged/persisted. */
  clearSettledJob(requestId?: string): void {
    if (!this.job || this.job.status === 'running') return;
    if (requestId && this.job.requestId !== requestId) return;
    this.job = null;
    this.emit();
  }

  /** Full reset on explicit user logout. */
  resetOnLogout(): void {
    if (this.job?.status === 'running') {
      void this.stopFn(this.job.requestId).catch(() => {});
    }
    this.controller?.abort();
    this.controller = null;
    this.job = null;
    this.lastUserQuestion = '';
    this.callbacks.onGenerationStateChange?.(false);
    this.emit();
  }
}

export const chatRuntime = new ChatRuntimeManager();
