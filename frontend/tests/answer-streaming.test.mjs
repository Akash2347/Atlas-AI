import { test, afterEach } from 'node:test';
import assert from 'node:assert/strict';
import ts from 'typescript';
import { createRequire } from 'node:module';
import { readFileSync } from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const require = createRequire(import.meta.url);
for (const suffix of ['.ts', '.tsx']) {
  require.extensions[suffix] = (module, filename) => {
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
}

const React = require('react');
const { renderToStaticMarkup } = require('react-dom/server');
const ProcessingIndicator = require(path.resolve(__dirname, '../src/components/ProcessingIndicator.tsx')).default;
const ChatMessage = require(path.resolve(__dirname, '../src/components/ChatMessage.tsx')).default;
const { ChatRuntimeManager } = require(path.resolve(__dirname, '../src/lib/chatRuntime.ts'));
const { streamQuestion } = require(path.resolve(__dirname, '../src/lib/api.ts'));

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

test('Neural Wave Indicator renders exactly three dots and "thinking..." with no extra stages or percentages', () => {
  const html = renderToStaticMarkup(
    React.createElement(ProcessingIndicator, { mode: 'chat', elapsedSeconds: 12, statusMessage: 'Generating visualizations...' }),
  );
  const dotMatches = html.match(/neural-wave-dot/g) || [];
  assert.equal(dotMatches.length, 3);
  assert.match(html, />thinking\.\.\.</);
  assert.doesNotMatch(html, /progressbar|Analyzing|Preparing|Generating|%/i);

  const css = readFileSync(path.resolve(__dirname, '../src/index.css'), 'utf8');
  assert.match(css, /@keyframes atlasNeuralWave/);
  assert.match(css, /prefers-reduced-motion:\s*reduce[\s\S]*\.neural-wave-dot/);
  assert.doesNotMatch(css, /\.streaming-cursor/);
});

test('streamQuestion delivers progressive table, token, and text_done events before terminal answer', async () => {
  globalThis.fetch = async () =>
    sseResponse([
      'event: table\ndata: {"phase":"columns","columns":["project_name","sales"],"total_row_count":2}\n\n',
      'event: table\ndata: {"phase":"rows","offset":0,"rows":[{"project_name":"Magnolia Crest","sales":42000000}]}\n\n',
      'event: table\ndata: {"phase":"rows","offset":1,"rows":[{"project_name":"Cedar Ridge","sales":31000000}]}\n\n',
      'event: table\ndata: {"phase":"done","row_count":2}\n\n',
      'event: token\ndata: {"delta":"Total sales "}\n\n',
      'event: token\ndata: {"delta":"reached **₹73 Cr**."}\n\n',
      'event: text_done\ndata: {}\n\n',
      'event: answer\ndata: {"chat_id":7,"message_id":99,"answer":"Total sales reached **₹73 Cr**.","result":{"rows":[{"project_name":"Magnolia Crest","sales":42000000},{"project_name":"Cedar Ridge","sales":31000000}],"columns":["project_name","sales"],"row_count":2,"truncated":false}}\n\n',
    ]);

  const events = [];
  await streamQuestion('Total sales?', 7, e => events.push(e));
  assert.deepEqual(
    events.map(e => e.kind),
    ['table', 'table', 'table', 'table', 'token', 'token', 'text_done', 'answer'],
  );
});

test('ChatRuntimeManager streams table columns -> rows and text tokens independently with stable clientKey and no blinking | cursor', async () => {
  let emitEvent;
  let resolveStream;
  const fakeStream = async (_q, _cid, onEvent) => {
    emitEvent = onEvent;
    await new Promise(r => {
      resolveStream = r;
    });
  };
  const runtime = new ChatRuntimeManager({ streamFn: fakeStream, stopFn: async () => ({}) });
  runtime.startQuery('Top projects?', 1);

  // 1. Before any content: indicator state
  let job = runtime.getJobForChat(1);
  const reqId = job.requestId;
  assert.equal(job.status, 'running');
  assert.equal(job.streamingAnswer, '');
  assert.equal(job.streamingTable, null);

  // 2. Table columns arrive -> header renders immediately before any rows or text
  emitEvent({ kind: 'table', data: { phase: 'columns', columns: ['project_name', 'sales'], total_row_count: 2 } });
  job = runtime.getJobForChat(1);
  assert.equal(job.tableStreaming, true);
  assert.deepEqual(job.streamingTable.columns, ['project_name', 'sales']);
  assert.equal(job.streamingTable.rows.length, 0);

  // 3. First row chunk arrives in the background while text has NOT started yet
  emitEvent({ kind: 'table', data: { phase: 'rows', offset: 0, rows: [{ project_name: 'Magnolia Crest', sales: 42000000 }] } });
  job = runtime.getJobForChat(1);
  assert.equal(job.streamingTable.rows.length, 1);

  // Table MUST NOT render ahead of preceding text while content is still empty
  const tableBeforeTextHtml = renderToStaticMarkup(
    React.createElement(ChatMessage, {
      message: {
        id: `streaming-${reqId}`,
        clientKey: reqId,
        role: 'assistant',
        content: '',
        result: job.streamingTable,
      },
      userInitials: 'AK',
      onEmail: () => {},
      streamingText: false,
      streamingTable: true,
    }),
  );
  assert.doesNotMatch(tableBeforeTextHtml, /<table/i);

  // 4. First text token arrives -> text renders FIRST, followed by progressive table in correct DOM order
  emitEvent({ kind: 'token', data: { delta: '## Top Projects\n' } });
  emitEvent({ kind: 'token', data: { delta: '- **Magnolia Crest**: ₹42 Cr' } });
  job = runtime.getJobForChat(1);
  assert.equal(job.streamingAnswer, '## Top Projects\n- **Magnolia Crest**: ₹42 Cr');
  assert.equal(job.textDone, false);

  // Active streaming ChatMessage shows subtle header dot, ZERO | cursor in body, and renders Markdown BEFORE table
  const streamingHtml = renderToStaticMarkup(
    React.createElement(ChatMessage, {
      message: {
        id: `streaming-${reqId}`,
        clientKey: reqId,
        role: 'assistant',
        content: job.streamingAnswer,
        result: job.streamingTable,
      },
      userInitials: 'AK',
      onEmail: () => {},
      streamingText: true,
      streamingTable: true,
    }),
  );
  assert.match(streamingHtml, /data-testid="streaming-indicator-dot"/);
  assert.doesNotMatch(streamingHtml, /streaming-cursor/);
  assert.match(streamingHtml, /<h2[^>]*>Top Projects<\/h2>/);
  assert.match(streamingHtml, /<strong>Magnolia Crest<\/strong>/);
  assert.match(streamingHtml, /<table/i);
  assert.ok(streamingHtml.indexOf('Top Projects') < streamingHtml.indexOf('<table'), 'Text must appear before table in DOM');

  // 5. Second row batch appends without losing row 1; text_done removes streaming indicator immediately
  emitEvent({ kind: 'table', data: { phase: 'rows', offset: 1, rows: [{ project_name: 'Cedar Ridge', sales: 31000000 }] } });
  emitEvent({ kind: 'table', data: { phase: 'done', row_count: 2 } });
  emitEvent({ kind: 'text_done', data: {} });
  job = runtime.getJobForChat(1);
  assert.equal(job.streamingTable.rows.length, 2);
  assert.equal(job.tableStreaming, false);
  assert.equal(job.textDone, true);

  const afterTextDoneHtml = renderToStaticMarkup(
    React.createElement(ChatMessage, {
      message: { id: `streaming-${reqId}`, clientKey: reqId, role: 'assistant', content: job.streamingAnswer, result: job.streamingTable },
      userInitials: 'AK',
      onEmail: () => {},
      streamingText: false,
      streamingTable: false,
    }),
  );
  assert.doesNotMatch(afterTextDoneHtml, /data-testid="streaming-indicator-dot"/);

  // 6. Terminal answer preserves clientKey === requestId so React updates in place (no remount/duplicate)
  emitEvent({
    kind: 'answer',
    data: {
      chat_id: 1,
      message_id: 501,
      answer: '## Top Projects\n- **Magnolia Crest**: ₹42 Cr',
      result: {
        rows: [
          { project_name: 'Magnolia Crest', sales: 42000000 },
          { project_name: 'Cedar Ridge', sales: 31000000 },
        ],
        columns: ['project_name', 'sales'],
        row_count: 2,
        truncated: false,
      },
    },
  });
  resolveStream();
  await new Promise(r => setTimeout(r, 0));

  job = runtime.getJobForChat(1);
  assert.equal(job.status, 'completed');
  assert.equal(job.streamingAnswer, '');
  assert.equal(job.streamingTable, null);
  assert.equal(job.assistantMessage?.id, 501);
  assert.equal(job.assistantMessage?.clientKey, reqId);
});

test('ChatRuntimeManager Stop clears streamingAnswer and streamingTable cleanly during mid-stream cancellation', async () => {
  let emitEvent;
  const fakeStream = async (_q, _cid, onEvent, signal) => {
    emitEvent = onEvent;
    await new Promise((_, reject) => {
      signal?.addEventListener('abort', () => {
        const err = new Error('Aborted');
        err.name = 'AbortError';
        reject(err);
      });
    });
  };
  const runtime = new ChatRuntimeManager({ streamFn: fakeStream, stopFn: async () => ({}) });
  runtime.startQuery('Cancel me', 2);
  emitEvent({ kind: 'table', data: { phase: 'columns', columns: ['a'], total_row_count: 10 } });
  emitEvent({ kind: 'token', data: { delta: 'Partial text...' } });
  assert.equal(runtime.getJobForChat(2).streamingAnswer, 'Partial text...');
  assert.equal(runtime.getJobForChat(2).tableStreaming, true);

  runtime.stopJobForChat(2);
  const stopped = runtime.getJobForChat(2);
  assert.equal(stopped.status, 'stopped');
  assert.equal(stopped.streamingAnswer, '');
  assert.equal(stopped.streamingTable, null);
  assert.equal(stopped.tableStreaming, false);
  assert.equal(stopped.textDone, true);
});

test('ResultView hides pagination footer when totalPages <= 1 and shows read-only total rows without dropdown when totalPages > 1', () => {
  const ResultView = require(path.resolve(__dirname, '../src/components/ResultView.tsx')).default;

  // 1. Server pagination with total_pages === 1 -> entire pagination footer hidden
  const singlePageServerHtml = renderToStaticMarkup(
    React.createElement(ResultView, {
      result: {
        columns: ['project_name', 'sales'],
        rows: Array.from({ length: 30 }, (_, i) => ({ project_name: `P${i}`, sales: i * 100 })),
        row_count: 30,
        total_row_count: 30,
        truncated: false,
        pagination: { page: 1, page_size: 50, total_rows: 30, total_pages: 1, has_next: false, stable_ordering: true, snapshot: 's1' },
      },
    }),
  );
  assert.doesNotMatch(singlePageServerHtml, /data-testid="pagination-footer"/);
  assert.doesNotMatch(singlePageServerHtml, /Rows per page/i);

  // 2. Server pagination with total_pages > 1 (only page 1 loaded) -> footer shown with accurate total_rows, no dropdown
  const multiPageServerHtml = renderToStaticMarkup(
    React.createElement(ResultView, {
      result: {
        columns: ['project_name', 'sales'],
        rows: Array.from({ length: 50 }, (_, i) => ({ project_name: `P${i}`, sales: i * 100 })),
        row_count: 50,
        total_row_count: 240,
        truncated: false,
        pagination: { page: 1, page_size: 50, total_rows: 240, total_pages: 5, has_next: true, stable_ordering: true, snapshot: 's2' },
      },
    }),
  );
  assert.match(multiPageServerHtml, /data-testid="pagination-footer"/);
  assert.match(multiPageServerHtml, /Page 1 of 5/);
  assert.match(multiPageServerHtml, /240\s+rows/);
  assert.doesNotMatch(multiPageServerHtml, /<select/i);

  // 3. Client-side / streamed result with 30 rows (<= 50 -> 1 page) -> pagination footer hidden
  const singlePageClientHtml = renderToStaticMarkup(
    React.createElement(ResultView, {
      streaming: true,
      result: {
        columns: ['project_name', 'sales'],
        rows: Array.from({ length: 30 }, (_, i) => ({ project_name: `P${i}`, sales: i * 100 })),
        row_count: 30,
        total_row_count: 30,
        truncated: false,
      },
    }),
  );
  assert.doesNotMatch(singlePageClientHtml, /data-testid="pagination-footer"/);
  assert.doesNotMatch(singlePageClientHtml, /<select/i);
});

