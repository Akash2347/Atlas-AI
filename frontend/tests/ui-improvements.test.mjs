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
const ProcessingIndicatorModule = require('../src/components/ProcessingIndicator.tsx');
const ProcessingIndicator = ProcessingIndicatorModule.default;
const { getFriendlyProcessingCopy } = ProcessingIndicatorModule;
const ThemeToggle = require('../src/components/ThemeToggle.tsx').default;
const {
  ThemeProvider,
  resolveInitialTheme,
  clearSessionThemeHint,
} = require('../src/lib/theme.tsx');
const ChatComposer = require('../src/components/ChatComposer.tsx').default;

test('ProcessingIndicator renders clean user-friendly messages without internal stages or fake percentages', () => {
  const initialHtml = renderToStaticMarkup(
    React.createElement(ProcessingIndicator, {
      mode: 'chat',
      elapsedSeconds: 2,
      onStop: () => {},
    }),
  );
  assert.match(initialHtml, /Atlas AI is analyzing your request/);
  assert.match(initialHtml, /Understanding your question and preparing your results\.\.\./);
  assert.match(initialHtml, /Stop/);
  assert.doesNotMatch(initialHtml, /attempt|Qwen|Gemini|NVIDIA|Ollama|SQL|%/i);
  assert.doesNotMatch(initialHtml, /aria-valuenow/);

  const longRunningHtml = renderToStaticMarkup(
    React.createElement(ProcessingIndicator, {
      mode: 'chat',
      elapsedSeconds: 12,
      onStop: () => {},
    }),
  );
  assert.match(longRunningHtml, /Atlas AI is working/);
  assert.match(longRunningHtml, /Processing your data\. This may take a moment\.\.\./);
  assert.doesNotMatch(longRunningHtml, /attempt|Qwen|Gemini|NVIDIA|Ollama|SQL|%/i);

  const schemaCopy = getFriendlyProcessingCopy('schema', 5);
  assert.equal(schemaCopy.title, 'Atlas AI is working');
  assert.doesNotMatch(schemaCopy.subtitle, /Qwen|Ollama/i);
});

test('ThemeToggle renders accessible Sun and Moon controls and respects ThemeProvider state', () => {
  const lightHtml = renderToStaticMarkup(
    React.createElement(ThemeProvider, { userId: null }, React.createElement(ThemeToggle)),
  );
  assert.match(lightHtml, /Switch to light mode/);
  assert.match(lightHtml, /Switch to dark mode/);
  assert.match(lightHtml, /aria-pressed="true"/);
});

test('Unified theme system follows browser prefers-color-scheme by default and persists manual override across login/app', () => {
  const store = new Map();
  let systemDark = false;
  globalThis.window = {
    localStorage: {
      getItem: key => (store.has(key) ? store.get(key) : null),
      setItem: (key, val) => store.set(key, String(val)),
      removeItem: key => store.delete(key),
    },
    matchMedia: () => ({
      matches: systemDark,
      addEventListener: () => {},
      removeEventListener: () => {},
    }),
  };

  try {
    // 1. Browser set to light mode -> defaults to light
    assert.deepEqual(resolveInitialTheme(), { theme: 'light', explicit: false });

    // 2. Browser set to dark mode -> defaults to dark
    systemDark = true;
    assert.deepEqual(resolveInitialTheme(), { theme: 'dark', explicit: false });

    // 3. User manually saves light mode -> overrides OS dark mode and stays consistent across auth transitions
    store.set('atlas.theme.preference', 'light');
    assert.deepEqual(resolveInitialTheme(), { theme: 'light', explicit: true });
    clearSessionThemeHint();
    assert.deepEqual(resolveInitialTheme(), { theme: 'light', explicit: true });

    // 4. User manually saves dark mode while OS is light -> persists across visits
    systemDark = false;
    store.set('atlas.theme.preference', 'dark');
    assert.deepEqual(resolveInitialTheme(), { theme: 'dark', explicit: true });

    // 5. Verify index.html pre-paint script reads the exact same single storage key
    const indexHtml = readFileSync(new URL('../index.html', import.meta.url), 'utf8');
    assert.match(indexHtml, /atlas\.theme\.preference/);
    assert.doesNotMatch(indexHtml, /atlas\.theme\.guest|atlas\.theme\.active_session/);

    // 6. Verify synchronized 240ms theme transition and prefers-reduced-motion guard
    const css = readFileSync(new URL('../src/index.css', import.meta.url), 'utf8');
    assert.match(css, /html\.theme-transitioning/);
    assert.match(css, /240ms/);
    assert.match(css, /prefers-reduced-motion:\s*reduce/);
  } finally {
    delete globalThis.window;
  }
});

test('ChatComposer displays dynamic follow-up chips when idle and hides them while loading', () => {
  const suggestions = [
    'Which project generated the highest profit?',
    'Compare revenue across all projects.',
    'Show the top 5 projects by revenue.',
    'Which projects have the highest number of sales?',
  ];
  const idleHtml = renderToStaticMarkup(
    React.createElement(ChatComposer, {
      loading: false,
      hasSources: true,
      model: 'GLM-5.3',
      clearPrompt: () => {},
      onSend: () => {},
      onStop: () => {},
      suggestions,
    }),
  );
  for (const s of suggestions) {
    assert.ok(idleHtml.includes(s), `Expected suggestion chip: ${s}`);
  }

  const loadingHtml = renderToStaticMarkup(
    React.createElement(ChatComposer, {
      loading: true,
      hasSources: true,
      model: 'GLM-5.3',
      clearPrompt: () => {},
      onSend: () => {},
      onStop: () => {},
      suggestions,
    }),
  );
  assert.equal(loadingHtml.includes(suggestions[0]), false);
});
