import test, { afterEach } from 'node:test';
import assert from 'node:assert/strict';
import { streamQuestion } from '../src/lib/api.ts';

const originalFetch = globalThis.fetch;
afterEach(() => { globalThis.fetch = originalFetch; });

function reply(chunks) {
  const encoder = new TextEncoder();
  return new Response(new ReadableStream({
    start(controller) {
      for (const chunk of chunks) controller.enqueue(encoder.encode(chunk));
      controller.close();
    },
  }), { headers: { 'Content-Type': 'text/event-stream' } });
}

test('split SSE deadline error settles the request and retains diagnostics', { timeout: 1000 }, async () => {
  const response = reply([': heartbeat\n\nevent: prog', 'ress\ndata: {"component":"analysis","phase":"running","detail":"Planning"}\n\n',
    'event: er', 'ror\ndata: {"message":"Planning deadline reached","code":"MODEL_DEADLINE","stage":"structured_planning"}\n\n']);
  globalThis.fetch = async () => response;
  const events = [];
  await streamQuestion('synthetic request', 1, event => events.push(event));
  assert.deepEqual(events.map(event => event.kind), ['progress', 'error']);
  assert.equal(events[1].data.code, 'MODEL_DEADLINE');
  assert.equal(response.body.locked, false);
});

test('cancellation is a terminal event rather than a missing answer', { timeout: 1000 }, async () => {
  globalThis.fetch = async () => reply(['event: cancelled\ndata: {}\n\n']);
  const events = [];
  await streamQuestion('synthetic request', 1, event => events.push(event));
  assert.deepEqual(events.map(event => event.kind), ['cancelled']);
});

test('a terminal error settles even when the server leaves the stream open', { timeout: 1000 }, async () => {
  let cancelled = false;
  const response = new Response(new ReadableStream({
    start(controller) {
      controller.enqueue(new TextEncoder().encode('event: error\ndata: {"message":"Deadline expired","code":"ANALYSIS_DEADLINE"}\n\n'));
    },
    cancel() { cancelled = true; },
  }));
  globalThis.fetch = async () => response;
  const events = [];
  await streamQuestion('synthetic request', 1, event => events.push(event));
  assert.deepEqual(events.map(event => event.kind), ['error']);
  assert.equal(cancelled, true);
  assert.equal(response.body.locked, false);
});

test('network stream failure rejects and releases the reader', { timeout: 1000 }, async () => {
  const response = new Response(new ReadableStream({ start(controller) { controller.error(new Error('connection closed')); } }));
  globalThis.fetch = async () => response;
  await assert.rejects(streamQuestion('synthetic request', 1, () => {}), /connection closed/);
  assert.equal(response.body.locked, false);
});

test('HTTP failure produces a meaningful rejection', { timeout: 1000 }, async () => {
  globalThis.fetch = async () => new Response(JSON.stringify({ detail: 'Request deadline expired' }), { status: 504 });
  await assert.rejects(streamQuestion('synthetic request', 1, () => {}), /Request deadline expired/);
});

test('empty completed streams settle so the chat can show its connection-ended message', { timeout: 1000 }, async () => {
  globalThis.fetch = async () => reply([]);
  let calls = 0;
  await streamQuestion('synthetic request', 1, () => { calls += 1; });
  assert.equal(calls, 0);
});

test('terminal unresolved answer preserves diagnostics and sends only the current request', { timeout: 1000 }, async () => {
  let sent;
  const result = { rows: [], row_count: 0, clarification: null,
    verification: { status: 'UNRESOLVED', diagnostics: [{ constraint: 'business_definition',
      reason: "No inspected measure or verified definition establishes metric 'Margin'." }] } };
  globalThis.fetch = async (_url, options) => {
    sent = JSON.parse(options.body);
    return reply([`event: answer\ndata: ${JSON.stringify({ chat_id: 1, message_id: 2,
      answer: 'Cannot answer from the available evidence.', result })}\n\n`]);
  };
  const received = [];
  await streamQuestion('Which group has the highest amount?', 1, event => received.push(event), undefined, 'new-request');
  assert.deepEqual(sent, { question: 'Which group has the highest amount?', chat_id: 1, request_id: 'new-request' });
  assert.equal(received.length, 1);
  assert.equal(received[0].kind, 'answer');
  assert.deepEqual(received[0].data.result, result);
});
