import { test } from 'node:test';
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
const composerMod = require(path.resolve(__dirname, '../src/components/ChatComposer.tsx'));
const ChatComposer = composerMod.default || composerMod.ChatComposer;
const {
  DEFAULT_RECOVERY_SUGGESTIONS,
  sanitizeStreamErrorPayload,
} = require(path.resolve(__dirname, '../src/lib/errorSanitizer.ts'));

test('ChatComposer removes visible Enter/Shift+Enter helper text while preserving keyboard handler', () => {
  const html = renderToStaticMarkup(
    React.createElement(ChatComposer, {
      input: '',
      onInputChange: () => {},
      onSend: () => {},
      onStop: () => {},
      loading: false,
      hasSources: true,
      totalSources: 1,
      connectedDatabases: 1,
      loadedSheets: 0,
      selectedProvider: 'amd',
      selectedModel: 'DeepSeek-V4.1-Flash',
      providers: [
        {
          provider: 'amd',
          providerLabel: 'AMD Token Lab',
          label: 'DeepSeek-V4.1-Flash',
          note: 'Primary SQL model',
          configured: true,
        },
      ],
      onProviderChange: async () => {},
      onOpenSources: () => {},
    }),
  );

  assert.doesNotMatch(html, /Shift \+ Enter/i);
  assert.doesNotMatch(html, /new line/i);
  assert.doesNotMatch(html, /<kbd[^>]*>Enter<\/kbd>/i);
  assert.match(html, /aria-label="Send question"/);

  // Underlying Enter / Shift+Enter keyboard event handler remains intact
  const src = readFileSync(path.resolve(__dirname, '../src/components/ChatComposer.tsx'), 'utf8');
  assert.match(src, /event\.key === 'Enter' && !event\.shiftKey/);
});

test('sanitizeStreamErrorPayload never injects generic fallback follow-up suggestions', () => {
  assert.deepEqual(DEFAULT_RECOVERY_SUGGESTIONS, []);

  const withoutSuggestions = sanitizeStreamErrorPayload({
    message: 'AI provider failed',
    code: 'AI_PROVIDER_ERROR',
    correlation_id: 'corr-1',
  });
  assert.deepEqual(withoutSuggestions.followUpSuggestions, []);

  const withContextual = sanitizeStreamErrorPayload({
    message: 'AI provider failed',
    code: 'AI_PROVIDER_ERROR',
    correlation_id: 'corr-2',
    follow_up_suggestions: ['Break down booking value by project in Real Estate Business Overview.'],
  });
  assert.deepEqual(withContextual.followUpSuggestions, [
    'Break down booking value by project in Real Estate Business Overview.',
  ]);
});
