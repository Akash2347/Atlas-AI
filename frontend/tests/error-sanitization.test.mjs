import test, { afterEach } from 'node:test';
import assert from 'node:assert/strict';
import {
  AtlasApiError,
  DEFAULT_ERROR_MESSAGE,
  SAFE_ERROR_MESSAGES,
  isUnsafeErrorMessage,
  sanitizeErrorMessage,
  sanitizeStreamErrorPayload,
} from '../src/lib/errorSanitizer.ts';
import { request, streamQuestion } from '../src/lib/api.ts';

const originalFetch = globalThis.fetch;
afterEach(() => {
  globalThis.fetch = originalFetch;
});

function sseResponse(chunks) {
  const encoder = new TextEncoder();
  return new Response(
    new ReadableStream({
      start(controller) {
        for (const chunk of chunks) controller.enqueue(encoder.encode(chunk));
        controller.close();
      },
    }),
    { headers: { 'Content-Type': 'text/event-stream' } },
  );
}

test('sanitizes provider auth errors, API keys, SQL, DSNs, paths, and stack traces', () => {
  const leaks = [
    ['{"error":{"message":"Incorrect API key provided: sk-proj-secret1234567890"}}', 'ai_provider', SAFE_ERROR_MESSAGES.ai_provider],
    ['Authorization: Bearer eyJhbGciOiJIUzI1NiJ9.secret.sig', 'ai_provider', SAFE_ERROR_MESSAGES.ai_provider],
    ['OperationalError: SELECT * FROM payroll WHERE id = 1', 'database', SAFE_ERROR_MESSAGES.database],
    ['could not connect to postgresql://admin:pass123@10.0.0.2:5432/prod', 'database_connection', SAFE_ERROR_MESSAGES.database_connection],
    ['Traceback (most recent call last):\n  File "C:\\Users\\Akash\\app\\server.py", line 99', 'default', DEFAULT_ERROR_MESSAGE],
    ['Error at /home/atlas/app/web_api/server.py', 'default', DEFAULT_ERROR_MESSAGE],
    ['<html><body><h1>502 Bad Gateway</h1></body></html>', 'default', DEFAULT_ERROR_MESSAGE],
    ['TypeError: Failed to fetch', 'network', SAFE_ERROR_MESSAGES.network],
  ];

  for (const [raw, ctx, expected] of leaks) {
    assert.equal(isUnsafeErrorMessage(raw), true, `Expected unsafe: ${raw}`);
    const sanitized = sanitizeErrorMessage(raw, ctx);
    assert.equal(sanitized, expected);
    assert.ok(!sanitized.includes('sk-proj-'));
    assert.ok(!sanitized.includes('SELECT'));
    assert.ok(!sanitized.includes('postgresql://'));
    assert.ok(!sanitized.includes('Traceback'));
    assert.ok(!sanitized.includes('C:\\Users'));
  }
});

test('preserves actionable user validation messages', () => {
  assert.equal(
    sanitizeErrorMessage('Document exceeds the 20 MB upload limit.', 'upload', { status: 413 }),
    'Document exceeds the 20 MB upload limit.',
  );
  assert.equal(
    sanitizeErrorMessage('Please upload an Excel workbook (.xlsx or .xls) or CSV file (.csv).', 'upload', { status: 400 }),
    'Please upload an Excel workbook (.xlsx or .xls) or CSV file (.csv).',
  );
  assert.equal(
    sanitizeErrorMessage('Invalid email or password.', 'auth', { status: 401 }),
    'Invalid email or password.',
  );
  assert.equal(
    sanitizeErrorMessage('Your session expired. Please sign in again.', 'default', { status: 401 }),
    'Your session has expired. Please sign in again.',
  );
});

test('request() sanitizes raw 500 backend responses and exposes correlationId', async () => {
  globalThis.fetch = async () =>
    new Response(
      JSON.stringify({
        detail: 'OperationalError: SELECT * FROM users failed on postgresql://u:secret@localhost:5432/db',
        error: { code: 'DATABASE_ERROR', correlation_id: 'req_abc123def456' },
      }),
      { status: 500, headers: { 'Content-Type': 'application/json', 'X-Correlation-ID': 'req_abc123def456' } },
    );

  await assert.rejects(
    request('/results/r1'),
    err => {
      assert.ok(err instanceof AtlasApiError);
      assert.equal(err.status, 500);
      assert.equal(err.code, 'DATABASE_ERROR');
      assert.equal(err.correlationId, 'req_abc123def456');
      assert.equal(err.message, SAFE_ERROR_MESSAGES.database);
      assert.ok(!err.message.includes('SELECT'));
      assert.ok(!err.message.includes('secret'));
      return true;
    },
  );
});

test('streamQuestion() sanitizes raw provider error events and malformed SSE JSON', async () => {
  globalThis.fetch = async () =>
    sseResponse([
      'event: error\ndata: {"message":"ModelGatewayError: Incorrect API key sk-abc1234567890xyz","code":"AI_PROVIDER_ERROR","correlation_id":"req_999"}\n\n',
    ]);

  const events = [];
  await streamQuestion('Show revenue', 1, e => events.push(e));
  assert.equal(events.length, 1);
  assert.equal(events[0].kind, 'error');
  assert.equal(events[0].data.message, SAFE_ERROR_MESSAGES.ai_provider);
  assert.equal(events[0].data.correlation_id, 'req_999');
  assert.ok(!events[0].data.message.includes('sk-abc1234567890xyz'));

  // Malformed JSON frame inside SSE must produce a sanitized error event, never raw SyntaxError
  globalThis.fetch = async () => sseResponse(['event: answer\ndata: {broken-json\n\n']);
  const brokenEvents = [];
  await streamQuestion('Show revenue', 1, e => brokenEvents.push(e));
  assert.equal(brokenEvents.length, 1);
  assert.equal(brokenEvents[0].kind, 'error');
  assert.equal(brokenEvents[0].data.message, DEFAULT_ERROR_MESSAGE);
});

test('sanitizeStreamErrorPayload maps provider and database codes safely', () => {
  const ai = sanitizeStreamErrorPayload({
    message: 'nvapi-secretkey1234567890 rejected',
    code: 'AI_PROVIDER_ERROR',
    correlation_id: 'req_1',
  });
  assert.equal(ai.message, SAFE_ERROR_MESSAGES.ai_provider);
  assert.equal(ai.correlationId, 'req_1');

  const db = sanitizeStreamErrorPayload({
    message: 'pyodbc.Error: SELECT * FROM orders',
    code: 'DATABASE_ERROR',
    correlation_id: 'req_2',
  });
  assert.equal(db.message, SAFE_ERROR_MESSAGES.database);
  assert.equal(db.correlationId, 'req_2');
});
