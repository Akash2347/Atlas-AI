import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { createRequire } from 'node:module';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const rootDir = path.resolve(__dirname, '..');
const require = createRequire(import.meta.url);
const ts = require('typescript');

function loadTsx(relPath, mocks = {}) {
  const fullPath = path.resolve(rootDir, relPath);
  const src = fs.readFileSync(fullPath, 'utf8');
  const transpiled = ts.transpileModule(src, {
    compilerOptions: {
      module: ts.ModuleKind.CommonJS,
      jsx: ts.JsxEmit.ReactJSX,
      target: ts.ScriptTarget.ES2020,
      esModuleInterop: true,
    },
    fileName: fullPath,
  }).outputText;

  const mod = { exports: {} };
  const localRequire = (specifier) => {
    if (mocks[specifier]) return mocks[specifier];
    if (specifier.startsWith('.')) {
      const base = path.resolve(path.dirname(fullPath), specifier);
      for (const cand of [base, `${base}.tsx`, `${base}.ts`, `${base}.js`]) {
        if (fs.existsSync(cand) && fs.statSync(cand).isFile()) {
          if (cand.endsWith('.ts') || cand.endsWith('.tsx')) {
            return loadTsx(path.relative(rootDir, cand), mocks);
          }
          return require(cand);
        }
      }
    }
    return require(specifier);
  };
  const fn = new Function('require', 'module', 'exports', transpiled);
  fn(localRequire, mod, mod.exports);
  return mod.exports;
}

const React = require('react');
const { renderToStaticMarkup } = require('react-dom/server');

test('Layout sidebar shows Admin Panel only for authorized admins', () => {
  const { default: Layout } = loadTsx('src/components/Layout.tsx');
  const baseProps = {
    children: React.createElement('div', null, 'Workspace'),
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
    overview: null,
    mobile: false,
    setMobile: () => {},
    activeSourceId: '',
    setActiveSourceId: () => {},
  };

  const nonAdminHtml = renderToStaticMarkup(
    React.createElement(Layout, {
      ...baseProps,
      user: { id: 2, name: 'Rohan Analyst', email: 'rohan@company.io', is_admin: false },
    }),
  );
  assert.ok(!nonAdminHtml.includes('Admin Panel'), 'Non-admin should not see Admin Panel in sidebar');

  const adminHtml = renderToStaticMarkup(
    React.createElement(Layout, {
      ...baseProps,
      user: { id: 1, name: 'Asha Admin', email: 'asha@company.io', is_admin: true },
    }),
  );
  assert.ok(adminHtml.includes('Admin Panel'), 'Admin should see Admin Panel in sidebar');
  assert.ok(adminHtml.includes('data-testid="nav-admin-panel"'));
});

test('AdminPanel preserves Atlas design system and renders Employee Administration search view', () => {
  const adminSrc = fs.readFileSync(path.resolve(rootDir, 'src/pages/AdminPanel.tsx'), 'utf8');
  // Ensure Stitch hardcoded teal / Tailwind CDN / Material Symbols were NOT introduced
  assert.ok(!adminSrc.includes('#14B8A6'), 'Must not copy Stitch hardcoded teal color');
  assert.ok(!adminSrc.includes('cdn.tailwindcss.com'), 'Must not use Tailwind CDN');
  assert.ok(!adminSrc.includes('material-symbols-outlined'), 'Must use Atlas lucide-react icons');
  // Ensure Atlas dark/light theme tokens are used
  assert.ok(adminSrc.includes('dark:bg-[#1C1E22]'), 'Must use Atlas dark mode surface tokens');
  assert.ok(adminSrc.includes('border-[#D4CCBC]'), 'Must use Atlas light mode border tokens');

  const { default: AdminPanel } = loadTsx('src/pages/AdminPanel.tsx');
  const html = renderToStaticMarkup(React.createElement(AdminPanel));
  assert.ok(html.includes('Employee Administration'));
  assert.ok(
    html.includes(
      'Locate an employee by Employee ID or registered account email to inspect data access and manage Atlas-level permissions.',
    ),
  );
  assert.ok(html.includes('data-testid="employee-search-input"'));
});

test('PermissionModal and RevokeModal render dynamic controls with Atlas theme', () => {
  const { default: PermissionModal } = loadTsx('src/components/admin/PermissionModal.tsx');
  const { default: RevokeModal } = loadTsx('src/components/admin/RevokeModal.tsx');

  const sampleResource = {
    resource_id: 'dbreg_1',
    resource_kind: 'database',
    name: 'prod_finance_pg',
    resource_type: 'PostgreSQL',
    access_status: 'Granted',
    usage_status: 'Used',
    last_successful_access: '2026-12-24T16:40:00Z',
    permission_scope: {
      allowed_units: ['gl_transactions'],
      restricted_columns: ['ssn'],
      operations: ['Read', 'AI Query'],
      summary: '1 table(s), 1 restricted col(s) · Read, AI Query',
    },
    units_label: 'Tables',
    available_units: ['gl_transactions', 'revenue_monthly'],
    available_columns: ['id', 'amount', 'ssn'],
    columns_by_unit: { gl_transactions: ['id', 'amount', 'ssn'] },
    supported_operations: ['Read', 'AI Query', 'Export', 'Dashboard Refresh'],
  };

  const permHtml = renderToStaticMarkup(
    React.createElement(PermissionModal, {
      open: true,
      resources: [sampleResource],
      initialResourceId: 'dbreg_1',
      saving: false,
      onClose: () => {},
      onSave: async () => {},
    }),
  );
  assert.ok(permHtml.includes('Edit Permissions — prod_finance_pg'));
  assert.ok(permHtml.includes('data-testid="perm-resource-select"'));
  assert.ok(permHtml.includes('rounded-full'));
  assert.ok(permHtml.includes('gl_transactions'));
  assert.ok(permHtml.includes('Restricted Columns'));
  assert.ok(permHtml.includes('Save Permissions'));

  // Ensure AdminPanel uses MinimalPillSelect (no native <select>) and places Grant Resource Access exclusively in Access Management tab
  const adminSrc = fs.readFileSync(path.resolve(rootDir, 'src/pages/AdminPanel.tsx'), 'utf8');
  const permSrc = fs.readFileSync(path.resolve(rootDir, 'src/components/admin/PermissionModal.tsx'), 'utf8');
  assert.ok(!adminSrc.includes('<select'), 'AdminPanel should use Floating Pill Menu instead of native <select>');
  assert.ok(!permSrc.includes('<select'), 'PermissionModal should use Floating Pill Menu instead of native <select>');
  const grantMatches = adminSrc.match(/Grant Resource Access/g) || [];
  assert.equal(grantMatches.length, 1, 'Grant Resource Access must appear exclusively once (in Access Management tab)');

  const revokeHtml = renderToStaticMarkup(
    React.createElement(RevokeModal, {
      open: true,
      employee: {
        user_id: 2,
        employee_id: 'EMP-0002',
        full_name: 'Rohan Analyst',
        email: 'rohan@company.io',
        department: 'Revenue Analytics',
        account_status: 'Active',
      },
      resource: sampleResource,
      revoking: false,
      onClose: () => {},
      onConfirm: async () => {},
    }),
  );
  assert.ok(revokeHtml.includes('Revoke Resource Access?'));
  assert.ok(revokeHtml.includes('prod_finance_pg'));
  assert.ok(revokeHtml.includes('(Optional)'));
  assert.ok(revokeHtml.includes('Confirm Revocation'));
});

test('URL route parsing and serialization preserve Admin Panel view, employee, tab, filters, and pagination across refresh', () => {
  const { resolvePageFromPathname } = loadTsx('src/App.tsx');
  assert.equal(resolvePageFromPathname('/admin'), 'admin');
  assert.equal(resolvePageFromPathname('/admin/employees/42'), 'admin');
  assert.equal(resolvePageFromPathname('/sources'), 'sources');
  assert.equal(resolvePageFromPathname('/'), 'chat');

  const { parseAdminRoute, buildAdminUrl } = loadTsx('src/pages/AdminPanel.tsx');

  // Search view with query & pagination
  const searchState = parseAdminRoute('/admin', '?q=EMP-0002&page=3');
  assert.equal(searchState.selectedUserId, null);
  assert.equal(searchState.searchQuery, 'EMP-0002');
  assert.equal(searchState.searchPage, 3);
  assert.equal(buildAdminUrl(searchState), '/admin?q=EMP-0002&page=3');

  // Employee details view across all 5 tabs with filters & pagination
  for (const tab of ['databases', 'access', 'usage', 'profile', 'audit']) {
    const qs = `?tab=${tab}&type=files&access=revoked&rq=forecast&urt=file&upage=2&apage=4`;
    const parsed = parseAdminRoute('/admin/employees/17', qs);
    assert.equal(parsed.selectedUserId, 17);
    assert.equal(parsed.activeTab, tab);
    assert.equal(parsed.resourceTypeFilter, 'files');
    assert.equal(parsed.accessFilter, 'revoked');
    assert.equal(parsed.resourceSearch, 'forecast');
    assert.equal(parsed.usageResourceFilter, 'file');
    assert.equal(parsed.usagePage, 2);
    assert.equal(parsed.auditPage, 4);

    const rebuilt = buildAdminUrl(parsed);
    const [rPath, rSearch] = rebuilt.split('?');
    const reparsed = parseAdminRoute(rPath, rSearch ? `?${rSearch}` : '');
    assert.deepEqual(reparsed, parsed);
  }
});
