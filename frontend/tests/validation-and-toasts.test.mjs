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
const { Input, FieldError } = require(path.resolve(__dirname, '../src/components/UI.tsx'));
const {
  validateEmail,
  validateEmailList,
  validateFields,
  validateHost,
  validateMinLength,
  validatePassword,
  validatePort,
  validateRequired,
} = require(path.resolve(__dirname, '../src/lib/validation.ts'));
const AddWidgetModal = require(path.resolve(__dirname, '../src/components/dashboard/AddWidgetModal.tsx')).default;

test('Notification Auto-Dismiss: Toaster enforces 1500ms duration and manual closeButton across all toast types', () => {
  const appSrc = readFileSync(path.resolve(__dirname, '../src/App.tsx'), 'utf8');
  assert.match(appSrc, /export const TOAST_AUTO_DISMISS_MS = 1500;/);
  assert.match(appSrc, /<Toaster[\s\S]*closeButton[\s\S]*duration=\{TOAST_AUTO_DISMISS_MS\}[\s\S]*toastOptions=\{\{\s*duration:\s*TOAST_AUTO_DISMISS_MS\s*\}\}/);
});

test('Inline Validation: pure validators catch invalid inputs and clear on valid corrections', () => {
  assert.equal(validateRequired('   ', 'Full name'), 'Full name is required.');
  assert.equal(validateRequired('Akash', 'Full name'), null);

  assert.equal(validateMinLength('hi', 3, 'Widget question'), 'Widget question must be at least 3 characters.');
  assert.equal(validateMinLength('Top projects', 3, 'Widget question'), null);

  assert.equal(validateEmail(''), 'Email address is required.');
  assert.match(validateEmail('not-an-email') || '', /valid email address/i);
  assert.equal(validateEmail('analyst@atlas.ai'), null);

  assert.equal(validateEmailList(''), 'Enter at least one recipient email.');
  assert.match(validateEmailList('good@atlas.ai, bad-addr') || '', /"bad-addr" is not a valid email address/);
  assert.equal(validateEmailList('a@atlas.ai, b@atlas.ai; c@atlas.ai'), null);

  assert.equal(validatePassword(''), 'Password is required.');
  assert.equal(validatePassword('short', { minLength: 8 }), 'Password must be at least 8 characters.');
  assert.equal(validatePassword('longenoughpass', { minLength: 8 }), null);

  assert.equal(validatePort('', { allowEmpty: true }), null);
  assert.match(validatePort('70000', { min: 1, max: 65535 }) || '', /between 1 and 65535/);
  assert.equal(validatePort(0, { min: 0, max: 65535 }), null);
  assert.equal(validatePort('587', { min: 1, max: 65535 }), null);

  assert.equal(validateHost(''), 'Host is required.');
  assert.match(validateHost('bad host name') || '', /valid host/i);
  assert.equal(validateHost('127.0.0.1'), null);
  assert.equal(validateHost('SERVER\\SQLEXPRESS'), null);

  const formErrors = validateFields(
    { email: 'bad', password: '' },
    {
      email: v => validateEmail(v),
      password: v => validatePassword(v),
    },
  );
  assert.equal(Object.keys(formErrors).length, 2);
});

test('Inline Validation: Input and FieldError expose accessible error attributes and clear cleanly', () => {
  const invalidHtml = renderToStaticMarkup(
    React.createElement(Input, {
      id: 'email-field',
      label: 'Email address',
      value: 'bad',
      error: 'Enter a valid email address (e.g. name@company.com).',
      onChange: () => {},
    }),
  );
  assert.match(invalidHtml, /aria-invalid="true"/);
  assert.match(invalidHtml, /aria-describedby="email-field-error"/);
  assert.match(invalidHtml, /id="email-field-error"/);
  assert.match(invalidHtml, /role="alert"/);
  assert.match(invalidHtml, /Enter a valid email address/);

  const validHtml = renderToStaticMarkup(
    React.createElement(Input, {
      id: 'email-field',
      label: 'Email address',
      value: 'ok@atlas.ai',
      error: null,
      onChange: () => {},
    }),
  );
  assert.doesNotMatch(validHtml, /aria-invalid="true"/);
  assert.doesNotMatch(validHtml, /role="alert"/);

  assert.equal(renderToStaticMarkup(React.createElement(FieldError, { message: null })), '');

  const widgetModalHtml = renderToStaticMarkup(
    React.createElement(AddWidgetModal, {
      busy: false,
      onClose: () => {},
      onSubmit: async () => {},
    }),
  );
  assert.match(widgetModalHtml, /noValidate=""|novalidate=""/i);
});
