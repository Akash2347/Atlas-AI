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

const {
  groupSchemaTables,
  filterSchemaGroups,
  getHighlightSegments,
} = require('../src/lib/schemaGrouping.ts');
const { schemaTableItems } = require('../src/pages/Schema.tsx');

function makeTable(overrides) {
  const columns = overrides.columns ?? { id: { type: 'INTEGER', pk: true } };
  const relationships = overrides.relationships ?? [];
  return {
    key: overrides.key ?? `sql:${overrides.sourceId ?? 'db1'}:${overrides.name}`,
    name: overrides.name,
    db: overrides.db ?? 'Primary DB',
    sourceId: overrides.sourceId ?? 'db1',
    source: overrides.source ?? 'sql',
    columns,
    description: overrides.description,
    relationships,
    columnCount: Object.keys(columns).length,
    relationshipCount: relationships.length,
  };
}

test('groupSchemaTables places every discovered table into exactly one group with accurate counts', () => {
  const tables = [
    makeTable({ name: 'customers', columns: { customer_id: { type: 'INT', pk: true }, email: { type: 'TEXT' } } }),
    makeTable({ name: 'bookings', columns: { booking_id: { type: 'INT', pk: true }, customer_id: { type: 'INT' } } }),
    makeTable({ name: 'invoices', columns: { invoice_id: { type: 'INT', pk: true }, amount: { type: 'NUMERIC' } } }),
    makeTable({ name: 'projects', columns: { project_id: { type: 'INT', pk: true }, phase: { type: 'TEXT' } } }),
    makeTable({ name: 'sales_summary', columns: { sale_id: { type: 'INT', pk: true }, revenue: { type: 'NUMERIC' } } }),
    makeTable({ name: 'regions', columns: { region_id: { type: 'INT', pk: true }, country: { type: 'TEXT' } } }),
    makeTable({ name: 'quarterly_upload', source: 'file', sourceId: 'file1', db: 'Excel', columns: { col_a: { type: 'TEXT' } } }),
    makeTable({ name: 'mystery_xyz', columns: { foo: { type: 'TEXT' }, bar: { type: 'INT' } } }),
  ];

  const groups = groupSchemaTables(tables);
  const groupedKeys = groups.flatMap((g) => g.tables.map((t) => t.key));

  assert.equal(groupedKeys.length, tables.length, 'total tables across groups must equal input count');
  assert.equal(new Set(groupedKeys).size, tables.length, 'no table should be duplicated across groups');

  const groupByTable = new Map();
  for (const g of groups) {
    for (const t of g.tables) groupByTable.set(t.name, g.id);
  }
  assert.equal(groupByTable.get('customers'), 'customers_bookings');
  assert.equal(groupByTable.get('bookings'), 'customers_bookings');
  assert.equal(groupByTable.get('invoices'), 'payments_finance');
  assert.equal(groupByTable.get('projects'), 'projects_operations');
  assert.equal(groupByTable.get('sales_summary'), 'sales_analytics');
  assert.equal(groupByTable.get('regions'), 'geography_regions');
  assert.equal(groupByTable.get('quarterly_upload'), 'spreadsheets');
  assert.equal(groupByTable.get('mystery_xyz'), 'other');
});

test('groupSchemaTables uses FK relationship affinity to group uncategorized tables', () => {
  const tables = [
    makeTable({
      name: 'invoices',
      columns: { invoice_id: { type: 'INT', pk: true } },
    }),
    makeTable({
      name: 'aux_line_detail',
      columns: { line_id: { type: 'INT', pk: true }, invoice_id: { type: 'INT', fk: 'invoices.invoice_id' } },
      relationships: [
        { from_table: 'aux_line_detail', from_column: 'invoice_id', to_table: 'invoices', to_column: 'invoice_id' },
      ],
    }),
  ];

  const groups = groupSchemaTables(tables);
  const financeGroup = groups.find((g) => g.id === 'payments_finance');
  assert.ok(financeGroup, 'expected Payments & Finance group');
  assert.deepEqual(
    financeGroup.tables.map((t) => t.name).sort(),
    ['aux_line_detail', 'invoices'],
  );
});

test('groupSchemaTables clusters uncategorized tables sharing a dynamic prefix', () => {
  const tables = [
    makeTable({ name: 'telemetry_frames', columns: { id: { type: 'INT' }, payload: { type: 'TEXT' } } }),
    makeTable({ name: 'telemetry_cursors', columns: { id: { type: 'INT' }, offset: { type: 'INT' } } }),
    makeTable({ name: 'standalone_blob', columns: { id: { type: 'INT' } } }),
  ];

  const groups = groupSchemaTables(tables);
  const telemetryGroup = groups.find((g) => g.id === 'prefix_telemetry');
  assert.ok(telemetryGroup, 'expected dynamic prefix group for telemetry_* tables');
  assert.equal(telemetryGroup.label, 'Telemetry Tables');
  assert.equal(telemetryGroup.tables.length, 2);

  const otherGroup = groups.find((g) => g.id === 'other');
  assert.ok(otherGroup, 'expected Other Tables fallback group');
  assert.deepEqual(otherGroup.tables.map((t) => t.name), ['standalone_blob']);
});

test('filterSchemaGroups searches across table names, column names, descriptions, and hints', () => {
  const tables = [
    makeTable({
      name: 'customers',
      sourceId: 'src_a',
      description: 'Active buyer directory',
      columns: {
        customer_id: { type: 'INT', pk: true },
        loyalty_tier: { type: 'TEXT', hint: 'Platinum or Gold status' },
      },
    }),
    makeTable({
      name: 'invoices',
      sourceId: 'src_b',
      description: 'Settled billing records',
      columns: {
        invoice_id: { type: 'INT', pk: true },
        net_amount: { type: 'NUMERIC' },
      },
    }),
  ];

  const groups = groupSchemaTables(tables);

  // Match by column name
  const byColumn = filterSchemaGroups(groups, 'net_amount');
  assert.equal(byColumn.length, 1);
  assert.equal(byColumn[0].tables[0].name, 'invoices');
  assert.deepEqual(byColumn[0].matchedColumnsByTable[byColumn[0].tables[0].key], ['net_amount']);

  // Match by table description
  const byDesc = filterSchemaGroups(groups, 'buyer directory');
  assert.equal(byDesc.length, 1);
  assert.equal(byDesc[0].tables[0].name, 'customers');

  // Match by column hint
  const byHint = filterSchemaGroups(groups, 'Platinum');
  assert.equal(byHint.length, 1);
  assert.equal(byHint[0].tables[0].name, 'customers');
  assert.deepEqual(byHint[0].matchedColumnsByTable[byHint[0].tables[0].key], ['loyalty_tier']);

  // Filter by datasource ID
  const bySource = filterSchemaGroups(groups, '', 'all', 'src_b');
  assert.equal(bySource.length, 1);
  assert.equal(bySource[0].tables[0].name, 'invoices');

  // Empty search result
  const noMatch = filterSchemaGroups(groups, 'nonexistent_xyz_token');
  assert.equal(noMatch.length, 0);
});

test('getHighlightSegments splits text case-insensitively and handles regex special chars safely', () => {
  const segs = getHighlightSegments('Sales_Summary (USD)', '(usd)');
  assert.deepEqual(segs, [
    { text: 'Sales_Summary ', match: false },
    { text: '(USD)', match: true },
  ]);

  const noQuery = getHighlightSegments('orders', '   ');
  assert.deepEqual(noQuery, [{ text: 'orders', match: false }]);
});

test('schemaTableItems preserves multi-source tables with accurate column and relationship counts', () => {
  const items = schemaTableItems({
    schema: {
      sql: {
        db_one: {
          label: 'Warehouse',
          tables: {
            orders: {
              description: 'Customer orders',
              columns: { order_id: { type: 'INT', pk: true }, customer_id: { type: 'INT' } },
            },
            customers: {
              columns: { customer_id: { type: 'INT', pk: true } },
            },
          },
          relationships: [
            { from_table: 'orders', from_column: 'customer_id', to_table: 'customers', to_column: 'customer_id' },
          ],
        },
      },
      excel: {
        q1_budget: {
          columns: { dept: { type: 'TEXT' }, amount: { type: 'NUMERIC' } },
        },
      },
    },
    status: { db_one: 'ready', sheet_one: 'ready' },
  });

  assert.equal(items.length, 3);
  const orders = items.find((t) => t.name === 'orders');
  const customers = items.find((t) => t.name === 'customers');
  const budget = items.find((t) => t.name === 'q1_budget');

  assert.equal(orders.columnCount, 2);
  assert.equal(orders.relationshipCount, 1);
  assert.equal(customers.relationshipCount, 1);
  assert.equal(budget.source, 'file');
  assert.equal(budget.columnCount, 2);
});
