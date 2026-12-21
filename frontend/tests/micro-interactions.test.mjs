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
const { AnimatedCheckmark, CollapsibleDeleteItem, SuccessNotice } = require('../src/components/UI.tsx');
const ThemeToggle = require('../src/components/ThemeToggle.tsx').default;
const { ThemeProvider } = require('../src/lib/theme.tsx');

test('Dark Mode Wipe: CSS defines circular clip-path wipe with reduced-motion guard and ThemeToggle renders accessible switch', () => {
  const css = readFileSync(path.resolve(__dirname, '../src/index.css'), 'utf8');
  assert.match(css, /@keyframes atlasThemeWipe/);
  assert.match(css, /clip-path:\s*circle\(0px at var\(--wipe-x/);
  assert.match(css, /::view-transition-new\(root\)/);
  assert.match(css, /prefers-reduced-motion:\s*reduce/);

  const html = renderToStaticMarkup(
    React.createElement(ThemeProvider, null, React.createElement(ThemeToggle)),
  );
  assert.match(html, /role="switch"/);
  assert.match(html, /data-testid="theme-toggle-squash"/);
});

test('Animated Checkmark Draw: SVG uses stroke-dasharray/dashoffset classes and integrates into SuccessNotice', () => {
  const css = readFileSync(path.resolve(__dirname, '../src/index.css'), 'utf8');
  assert.match(css, /stroke-dasharray:\s*64/);
  assert.match(css, /stroke-dashoffset:\s*64/);
  assert.match(css, /stroke-dasharray:\s*28/);
  assert.match(css, /stroke-dashoffset:\s*28/);

  const checkHtml = renderToStaticMarkup(React.createElement(AnimatedCheckmark, { size: 18, label: 'Saved' }));
  assert.match(checkHtml, /data-testid="animated-checkmark"/);
  assert.match(checkHtml, /atlas-check-circle/);
  assert.match(checkHtml, /atlas-check-path/);

  const noticeHtml = renderToStaticMarkup(React.createElement(SuccessNotice, { message: 'Settings saved' }));
  assert.match(noticeHtml, /data-testid="success-notice"/);
  assert.match(noticeHtml, /data-testid="animated-checkmark"/);
  assert.match(noticeHtml, /Settings saved/);
});

test('Delete Collapse: CollapsibleDeleteItem toggles data-collapsing and aria-hidden cleanly', () => {
  const openHtml = renderToStaticMarkup(
    React.createElement(
      CollapsibleDeleteItem,
      { collapsing: false, testId: 'item-1' },
      React.createElement('div', null, 'Row content'),
    ),
  );
  assert.match(openHtml, /data-testid="item-1"/);
  assert.match(openHtml, /data-collapsing="false"/);
  assert.match(openHtml, /delete-collapse-inner/);

  const collapsingHtml = renderToStaticMarkup(
    React.createElement(
      CollapsibleDeleteItem,
      { collapsing: true, testId: 'item-1' },
      React.createElement('div', null, 'Row content'),
    ),
  );
  assert.match(collapsingHtml, /data-collapsing="true"/);
  assert.match(collapsingHtml, /aria-hidden="true"/);
});
