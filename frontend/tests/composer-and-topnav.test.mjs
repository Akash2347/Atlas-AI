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

const React = require('react');
const { renderToStaticMarkup } = require('react-dom/server');
const Layout = require('../src/components/Layout.tsx').default;
const ChatComposer = require('../src/components/ChatComposer.tsx').default;

const sampleOverview = {
  connected_databases: 1,
  loaded_sheets: 0,
  table_count: 12,
  saved_chats: 2,
  provider: 'amd',
  model: 'DeepSeek-V4.1-Flash',
  models: { sql: { provider: 'amd', model: 'DeepSeek-V4.1-Flash' }, schema: 'qwen2.5' },
  available_models: { amd: 'DeepSeek-V4.1-Flash', gemini: 'gemini-2.5-pro' },
  provider_status: { amd: true, gemini: true },
  sources: [{ id: 'db_sales', label: 'SalesDB', kind: 'postgresql' }],
};

test('Layout top navigation removes datasource and model selectors while retaining core utilities', () => {
  const html = renderToStaticMarkup(
    React.createElement(
      Layout,
      {
        user: { id: 1, name: 'Akash Sharma', email: 'akash@example.com' },
        page: 'chat',
        chatGenerating: false,
        setPage: () => {},
        chats: [],
        currentChatId: null,
        openChat: () => {},
        renameChat: async () => {},
        newChat: () => {},
        deleteChat: () => {},
        logout: () => {},
        overview: sampleOverview,
        mobile: false,
        setMobile: () => {},
        activeSourceId: 'all',
        setActiveSourceId: () => {},
        sourceRevision: 0,
        schemaSidebarOpen: false,
        setSchemaSidebarOpen: () => {},
        onQuickPrompt: () => {},
      },
      React.createElement('div', null, 'Main workspace'),
    ),
  );

  const headerMatch = html.match(/<header[\s\S]*?<\/header>/);
  assert.ok(headerMatch, 'expected top navigation header');
  const headerHtml = headerMatch[0];

  // Retained top navigation controls
  assert.match(headerHtml, /Collapse sidebar/);
  assert.match(headerHtml, /aria-label="Breadcrumb"/);
  assert.match(headerHtml, /aria-label="Interface theme"/);
  assert.match(headerHtml, /aria-label="Workspace notifications"/);
  assert.match(headerHtml, /Akash Sharma — Settings/);

  // Removed datasource, provider/model, global search, and schema shortcuts from top navigation
  assert.doesNotMatch(headerHtml, /No sources|All sources/);
  assert.doesNotMatch(headerHtml, /DeepSeek-V4\.1-Flash/);
  assert.doesNotMatch(headerHtml, /aria-haspopup="listbox"/);
  assert.doesNotMatch(headerHtml, /aria-label="Global search"/);
  assert.doesNotMatch(headerHtml, /Open Schema Explorer|Hide Schema Explorer/);

  // Right-side SchemaSidebar panel is completely removed; Schema explorer stays in left sidebar nav
  assert.doesNotMatch(html, /Collapse Schema Explorer/);
  assert.doesNotMatch(html, /Open full Schema Explorer/);
  assert.match(html, /Schema explorer/);
});

test('History makes rows directly clickable without separate Open or Ask Again buttons', () => {
  const source = readFileSync(new URL('../src/pages/History.tsx', import.meta.url), 'utf8');
  assert.match(source, /onClick=\{\(\) => openChat\(item\.chatId\)\}/);
  assert.match(source, /role="button"/);
  assert.doesNotMatch(source, /Ask again|Ask Again/);
  assert.doesNotMatch(source, /onReask/);
  assert.doesNotMatch(source, />\s*Open\s*</);
});

test('ChatComposer hosts Sources and AI provider/model selectors, keyboard hints, and circular send button', () => {
  const html = renderToStaticMarkup(
    React.createElement(ChatComposer, {
      loading: false,
      hasSources: true,
      model: 'DeepSeek-V4.1-Flash',
      overview: sampleOverview,
      activeSourceId: 'db_sales',
      onSelectSource: () => {},
      onModelChange: async () => {},
      clearPrompt: () => {},
      onSend: () => {},
      onStop: () => {},
      onNavigateSources: () => {},
      suggestions: ['Show top regions by revenue'],
    }),
  );

  assert.match(html, /title="Select active data source"/);
  assert.match(html, /SalesDB/);
  assert.match(html, /title="Select SQL generation provider"/);
  assert.match(html, /DeepSeek-V4\.1-Flash/);
  assert.match(html, /Enter/);
  assert.match(html, /Shift \+ Enter/);
  assert.match(html, /aria-label="Send question"/);
  assert.match(html, /Show top regions by revenue/);
  assert.match(html, /rounded-2xl/);
  assert.match(html, /rounded-full/);
});

test('ChatComposer reflects Gemini selection when Gemini is the active provider', () => {
  const html = renderToStaticMarkup(
    React.createElement(ChatComposer, {
      loading: false,
      hasSources: true,
      model: 'gemini-2.5-pro',
      overview: {
        ...sampleOverview,
        provider: 'gemini',
        model: 'gemini-2.5-pro',
      },
      activeSourceId: 'all',
      onSelectSource: () => {},
      onModelChange: async () => {},
      clearPrompt: () => {},
      onSend: () => {},
      onStop: () => {},
    }),
  );

  assert.match(html, /Sources \(1\)/);
  assert.match(html, /gemini-2\.5-pro/);
});
