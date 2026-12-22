import { test } from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import ts from 'typescript';
import { createRequire } from 'node:module';

const require = createRequire(import.meta.url);
require.extensions['.ts'] = require.extensions['.tsx'] = (module, filename) => {
  const compiled = ts.transpileModule(fs.readFileSync(filename, 'utf8'), {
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

const React = require('react');
const { renderToStaticMarkup } = require('react-dom/server');
const SchemaModule = require('../src/pages/Schema.tsx');
const Schema = SchemaModule.default;
const { schemaTableItems } = SchemaModule;
const ChatComposer = require('../src/components/ChatComposer.tsx').default;
const { ChatRuntimeManager } = require('../src/lib/chatRuntime.ts');
const { streamQuestion } = require('../src/lib/api.ts');
const {
  clearSchemaClientCache,
  getCachedSchemaEntry,
  setCachedSchemaEntry,
} = require('../src/lib/schemaCache.ts');

test('Schema Explorer renders Datasource Selector with SQL & Excel sources and isolates displayed tables', () => {
  clearSchemaClientCache();
  const overview = {
    connected_databases: 1,
    table_count: 2,
    loaded_sheets: 2,
    saved_chats: 0,
    provider: 'amd',
    model: 'DeepSeek-V4.1-Flash',
    models: { sql: { provider: 'amd', model: 'DeepSeek-V4.1-Flash' }, schema: 'qwen3.5:27b' },
    available_models: { amd: 'DeepSeek-V4.1-Flash', gemini: 'gemini-2.5-flash' },
    provider_status: { amd: true, gemini: false },
    schema_status: {},
    sources: [
      { id: 'conn_re', label: 'RealEstateDB', kind: 'mssql', category: 'sql' },
      { id: 'file:inventory.xlsx', label: 'inventory.xlsx', kind: 'excel', category: 'file' },
    ],
  };

  // Pre-populate per-source cache for RealEstateDB and Excel separately
  setCachedSchemaEntry(
    {
      revision: 0,
      data: {
        source_id: 'conn_re',
        source_label: 'RealEstateDB',
        source_kind: 'mssql',
        schema: {
          sql: {
            conn_re: {
              label: 'RealEstateDB',
              dialect: 'mssql',
              tables: {
                bookings: { columns: { booking_id: { type: 'int', primary_key: true }, amount: { type: 'decimal' } } },
              },
              relationships: [],
            },
          },
          excel: {},
        },
        status: { conn_re: 'ready' },
      },
    },
    'conn_re',
  );
  setCachedSchemaEntry(
    {
      revision: 0,
      data: {
        source_id: 'file:inventory.xlsx',
        source_label: 'inventory.xlsx',
        source_kind: 'excel',
        schema: {
          sql: {},
          excel: {
            'inventory.xlsx::StockSheet': {
              sheet: 'StockSheet',
              source_file: 'inventory.xlsx',
              columns: { sku_code: { type: 'object' }, qty: { type: 'int64' } },
            },
          },
        },
        status: {},
      },
    },
    'file:inventory.xlsx',
  );

  // Render Schema Explorer with RealEstateDB selected -> shows bookings, NOT StockSheet
  const sqlHtml = renderToStaticMarkup(
    React.createElement(Schema, { overview, activeSourceId: 'conn_re', sourceRevision: 0 }),
  );
  assert.match(sqlHtml, /data-testid="schema-datasource-selector"/);
  assert.match(sqlHtml, /RealEstateDB — SQL Server/);
  assert.match(sqlHtml, /inventory\.xlsx — Excel/);
  assert.doesNotMatch(sqlHtml, /All sources/);
  assert.match(sqlHtml, /bookings/);
  assert.doesNotMatch(sqlHtml, /StockSheet/);

  // Render Schema Explorer with Excel selected -> shows StockSheet, NOT bookings
  const excelHtml = renderToStaticMarkup(
    React.createElement(Schema, { overview, activeSourceId: 'file:inventory.xlsx', sourceRevision: 0 }),
  );
  assert.match(excelHtml, /StockSheet/);
  assert.doesNotMatch(excelHtml, /bookings/);

  // Clean empty state when no sources are connected
  const emptyOverview = { ...overview, connected_databases: 0, loaded_sheets: 0, sources: [] };
  const emptyHtml = renderToStaticMarkup(
    React.createElement(Schema, { overview: emptyOverview, sourceRevision: 0 }),
  );
  assert.match(emptyHtml, /No data sources connected/);

  // Selective per-source client cache invalidation preserves other sources
  clearSchemaClientCache('conn_re');
  assert.equal(getCachedSchemaEntry('conn_re'), null);
  assert.notEqual(getCachedSchemaEntry('file:inventory.xlsx'), null);
  clearSchemaClientCache();
});

test('schemaTableItems labels Excel sheets with sheet name and workbook label', () => {
  const items = schemaTableItems({
    source_id: 'file:budget_a1b2c3d4.xlsx',
    source_label: 'budget.xlsx',
    source_kind: 'excel',
    schema: {
      sql: {},
      excel: {
        'budget_a1b2c3d4.xlsx::Q1Forecast': {
          sheet: 'Q1Forecast',
          source_file: 'budget_a1b2c3d4.xlsx',
          columns: { region: { type: 'object' }, revenue: { type: 'float64' } },
        },
      },
    },
    status: {},
  });
  assert.equal(items.length, 1);
  assert.equal(items[0].name, 'Q1Forecast');
  assert.equal(items[0].db, 'budget.xlsx');
  assert.equal(items[0].sourceId, 'file:budget_a1b2c3d4.xlsx');
});

test('ChatComposer removes cross-source "All connected sources" option and shows single active source', () => {
  const overview = {
    connected_databases: 1,
    table_count: 5,
    loaded_sheets: 1,
    saved_chats: 1,
    provider: 'amd',
    model: 'DeepSeek-V4.1-Flash',
    models: { sql: { provider: 'amd', model: 'DeepSeek-V4.1-Flash' }, schema: 'qwen3.5:27b' },
    available_models: { amd: 'DeepSeek-V4.1-Flash', gemini: 'gemini-2.5-flash' },
    provider_status: { amd: true, gemini: false },
    schema_status: {},
    sources: [
      { id: 'conn_re', label: 'RealEstateDB', kind: 'mssql', category: 'sql' },
      { id: 'file:sales.xlsx', label: 'sales.xlsx', kind: 'excel', category: 'file' },
    ],
  };

  const html = renderToStaticMarkup(
    React.createElement(ChatComposer, {
      loading: false,
      hasSources: true,
      model: 'DeepSeek-V4.1-Flash',
      overview,
      activeSourceId: 'file:sales.xlsx',
      clearPrompt: () => {},
      onSend: () => {},
      onStop: () => {},
    }),
  );
  assert.match(html, /sales\.xlsx/);
  assert.match(html, /RealEstateDB/);
  assert.doesNotMatch(html, /All connected sources/);
});

test('ChatRuntimeManager forwards isolated sourceId per concurrent chat and streamQuestion sends source_id', async () => {
  const captured = [];
  const runtime = new ChatRuntimeManager({
    streamFn: async (question, chatId, onEvent, _signal, _reqId, _resumeId, _legacyMode, sourceId) => {
      captured.push({ question, chatId, sourceId });
      onEvent({
        kind: 'answer',
        data: {
          chat_id: chatId ?? 99,
          message_id: 1,
          answer: `Answered for ${sourceId}`,
          result: { rows: [], columns: [], row_count: 0, truncated: false, source_id: sourceId },
        },
      });
    },
    stopFn: async () => ({ ok: true }),
  });

  assert.equal(runtime.startQuery('Total revenue', 101, 'conn_re'), true);
  assert.equal(runtime.startQuery('Total revenue', 202, 'file:sales.xlsx'), true);
  await new Promise(r => setTimeout(r, 20));

  assert.equal(captured.length, 2);
  const c1 = captured.find(c => c.chatId === 101);
  const c2 = captured.find(c => c.chatId === 202);
  assert.equal(c1.sourceId, 'conn_re');
  assert.equal(c2.sourceId, 'file:sales.xlsx');

  // Verify streamQuestion actually transmits source_id in POST /api/chat/ask body and never sends 'all'
  const fetchBodies = [];
  const origFetch = globalThis.fetch;
  globalThis.fetch = async (_url, init) => {
    fetchBodies.push(JSON.parse(init.body));
    const encoder = new TextEncoder();
    const body = new ReadableStream({
      start(controller) {
        controller.enqueue(
          encoder.encode(
            'event: answer\ndata: {"chat_id":1,"message_id":1,"answer":"ok","result":{"rows":[],"columns":[],"row_count":0,"truncated":false}}\n\n',
          ),
        );
        controller.close();
      },
    });
    return new Response(body, { status: 200, headers: { 'Content-Type': 'text/event-stream' } });
  };
  try {
    await streamQuestion('Count rows', 1, () => {}, undefined, 'req-1', undefined, undefined, 'file:sales.xlsx');
    await streamQuestion('Count rows', 1, () => {}, undefined, 'req-2', undefined, undefined, 'all');
  } finally {
    globalThis.fetch = origFetch;
  }

  assert.equal(fetchBodies[0].source_id, 'file:sales.xlsx');
  assert.equal('source_id' in fetchBodies[1], false);
});

test('PlainView receives isolated selected sourceScopeKey from Schema Explorer', () => {
  const schemaSrc = fs.readFileSync(path.resolve('src/pages/Schema.tsx'), 'utf8');
  assert.match(schemaSrc, /sources=\{selectedSqlSources\}/);
  assert.match(schemaSrc, /sourceScopeKey=\{selectedSourceId\}/);
});
