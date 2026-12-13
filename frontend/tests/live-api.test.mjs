// Real frontend client/network checks; requires the running disposable API fixture.
import test, { after } from 'node:test';
import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import { api, streamQuestion } from '../src/lib/api.ts';

const base = process.env.ATLAS_LIVE_API_BASE;
if (!base) throw new Error('Set ATLAS_LIVE_API_BASE to the running disposable validation API.');
const fixtures = JSON.parse(await readFile(new URL('../../artifacts/live-restoration/live-files.json', import.meta.url), 'utf8'));
const fixture = fixtures.find(item => item.source === 'xlsx' && item.correct);
assert.ok(fixture, 'A verified Excel fixture is required; CSV input is disabled.');
let resultId;
const nativeFetch = globalThis.fetch;
const login = await nativeFetch(`${base}/api/auth/login`, { method: 'POST', headers: { 'Content-Type': 'application/json' },
  body: JSON.stringify({ email: fixture.test_email, password: 'DisposableValidation42!' }) });
assert.equal(login.status, 200);
const cookie = login.headers.get('set-cookie').split(';')[0];
globalThis.fetch = (url, options = {}) => nativeFetch(new URL(String(url), base), {
  ...options, headers: { ...Object.fromEntries(new Headers(options.headers)), Cookie: cookie },
});
after(() => { globalThis.fetch = nativeFetch; });

test('actual frontend client retrieves the complete last Excel result page', { timeout: 30000 }, async () => {
  // Create a fresh authorized snapshot instead of reusing an expired artifact.
  const received = [];
  await streamQuestion('Show all records from Waveforms', null, event => received.push(event));
  const answer = received.find(event => event.kind === 'answer');
  assert.equal(answer?.data.result.verification.status, 'VERIFIED');
  assert.equal(answer.data.result.performance.model_calls, 0);
  assert.equal(answer.data.result.total_row_count, 2505);
  resultId = answer.data.result.result_id;
  const result = await api.resultPage(resultId, 26, 100);
  assert.equal(result.total_row_count, 2505);
  assert.deepEqual(result.rows.map(row => row.Sequence), [2500, 2501, 2502, 2503, 2504]);
});

test('the same authorized Excel snapshot exports every matching row', async () => {
  assert.ok(resultId);
  const response = await fetch(`/api/results/${encodeURIComponent(resultId)}/export`);
  assert.equal(response.status, 200);
  const lines = (await response.text()).trim().split(/\r?\n/);
  assert.equal(lines.length, 2506); // Header plus the complete analytical result.
  assert.ok(lines[0].includes('Sequence'));
});

test('actual frontend stream client receives a verified preview and settles', { timeout: 30000 }, async () => {
  const received = [];
  await streamQuestion('Show first 10 records from Waveforms', null, event => received.push(event));
  const answer = received.find(event => event.kind === 'answer');
  assert.equal(answer.data.result.verification.status, 'VERIFIED');
  assert.equal(answer.data.result.rows.length, 10);
  assert.equal(answer.data.result.performance.model_calls, 0);
  assert.ok(answer.data.result.assumptions.some(value => value.includes('no guaranteed order')));
});

test('built React assets are served and include pagination/export without the old mode selector', async () => {
  const html = await (await fetch('/')).text();
  const asset = html.match(/src="([^"]+\.js)"/)[1];
  const bundle = await (await fetch(asset)).text();
  assert.ok(bundle.includes('Export all matching rows as CSV'));
  assert.ok(bundle.includes('Previous'));
  assert.equal(bundle.includes('Analysis mode'), false);
});
