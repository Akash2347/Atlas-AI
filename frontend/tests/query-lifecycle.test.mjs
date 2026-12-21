import { test } from 'node:test';
import assert from 'node:assert/strict';
import ts from 'typescript';
import { createRequire } from 'node:module';
import { readFileSync } from 'node:fs';

const require = createRequire(import.meta.url);
require.extensions['.ts'] = require.extensions['.tsx'] = (module, filename) => {
  const compiled = ts.transpileModule(readFileSync(filename, 'utf8'), {
    compilerOptions: {
      module: ts.ModuleKind.CommonJS,
      jsx: ts.JsxEmit.ReactJSX,
      esModuleInterop: true,
      target: ts.ScriptTarget.ES2022,
    },
  });
  module._compile(compiled.outputText, filename);
};
require.extensions['.css'] = () => {};

const { ChatRuntimeManager } = require('../src/lib/chatRuntime.ts');

test('ChatRuntimeManager continues streaming when subscriber unmounts (tab navigation) and restores completed answer', async () => {
  let emitEvent;
  let resolveStream;
  let abortedDuringNav = false;
  const stopCalls = [];
  const createdChats = [];

  const runtime = new ChatRuntimeManager({
    streamFn: async (_q, _cid, onEvent, signal) => {
      emitEvent = onEvent;
      signal?.addEventListener('abort', () => {
        abortedDuringNav = true;
      });
      await new Promise(resolve => {
        resolveStream = resolve;
      });
    },
    stopFn: async reqId => {
      stopCalls.push(reqId);
    },
  });

  runtime.setCallbacks({
    onChatCreated: id => createdChats.push(id),
  });

  // Subscribe as Chat page, start query, then unsubscribe (simulating navigating away to Dashboard/Settings).
  let notifications = 0;
  const unsubscribe = runtime.subscribe(() => {
    notifications += 1;
  });

  assert.equal(runtime.startQuery('Top projects by revenue', null), true);
  assert.equal(runtime.isRunning(), true);

  // Navigate away from Chat
  unsubscribe();

  // Duplicate query while running must be rejected
  assert.equal(runtime.startQuery('Duplicate query', null), false);

  // Stream emits progress and answer while user is on another tab
  emitEvent({ kind: 'progress', data: { component: 'dashboard', phase: 'running', detail: 'Analyzing data...' } });
  assert.equal(runtime.getSnapshot().dashboardProgress, 'Analyzing data...');

  emitEvent({
    kind: 'answer',
    data: {
      chat_id: 42,
      message_id: 101,
      answer: 'Project Alpha leads with ₹10 Cr.',
      result: { rows: [], columns: [], row_count: 0, truncated: false, follow_up_suggestions: ['Break down by month'] },
    },
  });
  resolveStream();
  await new Promise(r => setTimeout(r, 10));

  // Verify navigation did NOT cancel or abort, and answer is ready when user returns to Chat
  assert.equal(abortedDuringNav, false);
  assert.equal(stopCalls.length, 0);
  assert.deepEqual(createdChats, [42]);
  assert.equal(runtime.isRunning(), false);
  assert.equal(runtime.getSnapshot().status, 'completed');
  assert.equal(runtime.getSnapshot().chatId, 42);
  assert.equal(runtime.getSnapshot().assistantMessage.content, 'Project Alpha leads with ₹10 Cr.');
  assert.ok(notifications >= 1);
});

test('ChatRuntimeManager explicit stopActiveJob aborts stream and calls backend /api/chat/stop', async () => {
  let signalAborted = false;
  const stopCalls = [];
  let rejectStream;

  const runtime = new ChatRuntimeManager({
    streamFn: async (_q, _cid, _onEvent, signal) => {
      await new Promise((_res, rej) => {
        rejectStream = rej;
        signal?.addEventListener('abort', () => {
          signalAborted = true;
          const err = new Error('Aborted');
          err.name = 'AbortError';
          rej(err);
        });
      });
    },
    stopFn: async reqId => {
      stopCalls.push(reqId);
    },
  });

  assert.equal(runtime.startQuery('Cancel me', 5), true);
  const reqId = runtime.getSnapshot().requestId;
  runtime.stopActiveJob();

  await new Promise(r => setTimeout(r, 10));

  assert.equal(signalAborted, true);
  assert.deepEqual(stopCalls, [reqId]);
  assert.equal(runtime.isRunning(), false);
  assert.equal(runtime.getSnapshot().status, 'stopped');
  assert.ok(rejectStream);
});

test('Chat.tsx never aborts or calls stopGeneration on unmount, Schema.tsx caches by sourceRevision, and ChatComposer is compact', () => {
  const chatSrc = readFileSync(new URL('../src/pages/Chat.tsx', import.meta.url), 'utf8');
  assert.doesNotMatch(chatSrc, /abortRef\.current\?\.abort\(\)/);
  assert.match(chatSrc, /useSyncExternalStore\(chatRuntime\.subscribe/);

  const schemaSrc = readFileSync(new URL('../src/pages/Schema.tsx', import.meta.url), 'utf8');
  assert.match(schemaSrc, /cachedSchemaEntry/);
  assert.match(schemaSrc, /inFlightSchemaPromise/);
  assert.match(schemaSrc, /sourceRevision/);

  const composerSrc = readFileSync(new URL('../src/components/ChatComposer.tsx', import.meta.url), 'utf8');
  assert.match(composerSrc, /min-h-\[30px\]/);
  assert.match(composerSrc, /space-y-1\.5/);
});


test('ChatRuntimeManager runs multiple chats concurrently, handles out-of-order completion, and cancels independently', async () => {
  const streams = new Map();
  const stopCalls = [];
  const runtime = new ChatRuntimeManager({
    streamFn: (question, chatId, onEvent, signal, requestId) =>
      new Promise((resolve, reject) => {
        streams.set(chatId, { onEvent, resolve, reject, requestId, signal });
        signal.addEventListener('abort', () => reject(new DOMException('Aborted', 'AbortError')));
      }),
    stopFn: async id => {
      stopCalls.push(id);
    },
  });

  // Two different chats start simultaneously; duplicate submission to Chat 10 is rejected
  assert.equal(runtime.startQuery('Question for chat 10', 10), true);
  assert.equal(runtime.startQuery('Duplicate for chat 10', 10), false);
  assert.equal(runtime.startQuery('Question for chat 20', 20), true);
  assert.equal(runtime.activeJobCount(), 2);

  // Chat 20 finishes BEFORE Chat 10 (out-of-order completion)
  const s20 = streams.get(20);
  s20.onEvent({
    kind: 'answer',
    data: { chat_id: 20, message_id: 201, answer: 'Answer 20', result: { rows: [], columns: [], row_count: 0, truncated: false } },
  });
  s20.resolve();
  await new Promise(r => setTimeout(r, 10));

  assert.equal(runtime.getJobForChat(20).status, 'completed');
  assert.equal(runtime.getJobForChat(20).assistantMessage.content, 'Answer 20');
  assert.equal(runtime.getJobForChat(10).status, 'running');
  assert.equal(runtime.activeJobCount(), 1);

  // Start Chat 30 and cancel ONLY Chat 10 -> Chat 30 keeps running!
  assert.equal(runtime.startQuery('Question for chat 30', 30), true);
  const req10 = runtime.getJobForChat(10).requestId;
  runtime.stopJobForChat(10);
  await new Promise(r => setTimeout(r, 10));

  assert.deepEqual(stopCalls, [req10]);
  assert.equal(runtime.getJobForChat(10).status, 'stopped');
  assert.equal(runtime.getJobForChat(30).status, 'running');

  // Complete Chat 30
  const s30 = streams.get(30);
  s30.onEvent({
    kind: 'answer',
    data: { chat_id: 30, message_id: 301, answer: 'Answer 30', result: { rows: [], columns: [], row_count: 0, truncated: false } },
  });
  s30.resolve();
  await new Promise(r => setTimeout(r, 10));
  assert.equal(runtime.getJobForChat(30).status, 'completed');
  assert.equal(runtime.hasRunningJob(), false);
});
