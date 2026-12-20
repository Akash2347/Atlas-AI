import test, { afterEach } from 'node:test';
import assert from 'node:assert/strict';
import {
  DEFAULT_RECOVERY_SUGGESTIONS,
  normalizeFollowUpSuggestions,
  sanitizeStreamErrorPayload,
} from '../src/lib/errorSanitizer.ts';
import { streamQuestion } from '../src/lib/api.ts';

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

test('normalizeFollowUpSuggestions handles missing, empty, duplicate, and malformed arrays safely', () => {
  assert.deepEqual(normalizeFollowUpSuggestions(null), []);
  assert.deepEqual(normalizeFollowUpSuggestions(undefined), []);
  assert.deepEqual(normalizeFollowUpSuggestions('not-an-array'), []);
  assert.deepEqual(normalizeFollowUpSuggestions({ a: 1 }), []);
  assert.deepEqual(
    normalizeFollowUpSuggestions([
      null,
      123,
      '',
      '   ',
      'Compare by region',
      'compare by region',
      'Show monthly trend',
      'A'.repeat(300),
      'Break down by project',
      'Show top 5',
      'Extra 5th item',
    ]),
    ['Compare by region', 'Show monthly trend', 'Break down by project', 'Show top 5'],
  );
});

test('streaming errors attach sanitized recovery follow-up suggestions and settle cleanly', async () => {
  globalThis.fetch = async () =>
    sseResponse([
      'event: error\ndata: {"message":"ModelGatewayError: 401 sk-badkey1234567890","code":"AI_PROVIDER_ERROR","correlation_id":"req_abc","follow_up_suggestions":["Should I retry this analysis?","Would you like to examine another metric?"]}\n\n',
    ]);

  const events = [];
  await streamQuestion('What are the top contributors?', 1, e => events.push(e));
  assert.equal(events.length, 1);
  assert.equal(events[0].kind, 'error');
  assert.ok(!events[0].data.message.includes('sk-badkey1234567890'));
  assert.deepEqual(events[0].data.follow_up_suggestions, [
    'Should I retry this analysis?',
    'Would you like to examine another metric?',
  ]);

  // When server omits follow_up_suggestions on error, frontend supplies safe default recovery suggestions
  const fallbackPayload = sanitizeStreamErrorPayload({
    message: 'Traceback (most recent call last): crash',
    code: 'INTERNAL_ERROR',
  });
  assert.deepEqual(fallbackPayload.followUpSuggestions, [...DEFAULT_RECOVERY_SUGGESTIONS]);
});
