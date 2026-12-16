import { test } from 'node:test';
import assert from 'node:assert/strict';
import ts from 'typescript';
import { createRequire } from 'node:module';
import { existsSync, readFileSync } from 'node:fs';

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
require.extensions['.css'] = () => {};

const React = require('react');
const { renderToStaticMarkup } = require('react-dom/server');
const {
  buildErdGraph,
  CARD_WIDTH,
  colHandleId,
  computeAutoLayout,
  estimateCardHeight,
  HEADER_SOURCE_HANDLE,
  HEADER_SOURCE_LEFT_HANDLE,
  HEADER_TARGET_HANDLE,
  HEADER_TARGET_RIGHT_HANDLE,
  resolveEdgeHandlesForNodes,
} = require('../src/components/erd/erdGraph.ts');
const ErdLeftExplorer = require('../src/components/erd/ErdLeftExplorer.tsx').default;
const ErdRightInspector = require('../src/components/erd/ErdRightInspector.tsx').default;
const PlainView = require('../src/components/PlainView.tsx').default;

function makeMultiSourceSchema() {
  return {
    mysql_crm: {
      label: 'CRM MySQL',
      dialect: 'mysql',
      tables: {
        customers: {
          description: 'Registered customer master records.',
          columns: {
            customer_id: { type: 'INT', primary_key: true, nullable: false },
            email: { type: 'VARCHAR(255)', nullable: false },
            tier: { type: 'VARCHAR(32)', nullable: true },
          },
        },
        customer_profiles: {
          columns: {
            profile_id: { type: 'INT', primary_key: true, nullable: false },
            customer_id: { type: 'INT', nullable: false },
            locale: { type: 'VARCHAR(16)', nullable: true },
          },
          unique_constraints: [['customer_id']],
        },
        orders: {
          columns: {
            order_id: { type: 'BIGINT', primary_key: true, nullable: false },
            customer_id: { type: 'INT', nullable: false },
            amount: { type: 'DECIMAL(12,2)', nullable: false },
          },
        },
        audit_logs: {
          columns: {
            log_id: { type: 'BIGINT', primary_key: true, nullable: false },
            event_name: { type: 'VARCHAR(64)', nullable: false },
          },
        },
      },
      relationships: [
        { from_table: 'orders', from_columns: ['customer_id'], to_table: 'customers', to_columns: ['customer_id'], verification_status: 'verified' },
        { from_table: 'customer_profiles', from_columns: ['customer_id'], to_table: 'customers', to_columns: ['customer_id'], verification_status: 'verified' },
        { from_table: 'audit_logs', from_columns: ['event_name'], to_table: 'customers', to_columns: ['tier'], verification_status: 'inferred' },
      ],
    },
    mssql_erp: {
      label: 'ERP MSSQL',
      dialect: 'mssql',
      tables: {
        'dbo.orders': {
          columns: {
            order_id: { type: 'INT', primary_key: true, nullable: false },
            warehouse_id: { type: 'INT', nullable: false },
          },
        },
        'dbo.warehouses': {
          columns: {
            warehouse_id: { type: 'INT', primary_key: true, nullable: false },
            city: { type: 'NVARCHAR(100)', nullable: false },
          },
        },
      },
      relationships: [
        { from_table: 'dbo.orders', from_columns: ['warehouse_id'], to_table: 'dbo.warehouses', to_columns: ['warehouse_id'], verification_status: 'verified' },
      ],
    },
  };
}

test('buildErdGraph keeps multi-source node IDs collision-free, derives 1:1 vs 1:N cardinality, and preserves verification status', () => {
  const sources = makeMultiSourceSchema();
  const allGraph = buildErdGraph(sources, 'all');

  // 4 tables in mysql_crm + 2 tables in mssql_erp = 6 distinct composite node IDs
  assert.equal(allGraph.nodes.length, 6);
  assert.equal(new Set(allGraph.nodes.map(n => n.id)).size, 6);
  assert.equal(allGraph.edges.length, 4);
  assert.equal(allGraph.skippedRelationships, 0);

  // Cardinality & verification status checks
  const ordersToCust = allGraph.edges.find(e => e.data?.from_table === 'orders' && e.data?.to_table === 'customers');
  const profileToCust = allGraph.edges.find(e => e.data?.from_table === 'customer_profiles');
  const inferredEdge = allGraph.edges.find(e => e.data?.from_table === 'audit_logs');

  assert.equal(ordersToCust?.data?.cardinality, '1:N');
  assert.equal(ordersToCust?.data?.verificationStatus, 'verified');
  assert.equal(ordersToCust?.sourceHandle, colHandleId('customer_id', 'src'));
  assert.equal(ordersToCust?.targetHandle, colHandleId('customer_id', 'tgt'));

  // Unique constraint on customer_profiles.customer_id -> verified 1:1
  assert.equal(profileToCust?.data?.cardinality, '1:1');
  assert.equal(profileToCust?.data?.verificationStatus, 'verified');

  // Inferred relationship is NEVER misrepresented as verified
  assert.equal(inferredEdge?.data?.verificationStatus, 'inferred');
  assert.equal(inferredEdge?.data?.cardinality, 'Unverified');

  // Single-source filtering produces only that source's tables and edges
  const erpOnly = buildErdGraph(sources, 'mssql_erp');
  assert.equal(erpOnly.nodes.length, 2);
  assert.equal(erpOnly.edges.length, 1);
  assert.equal(erpOnly.nodes[0].data.showSourceBadge, false);
});

test('collapsed cards safely re-bind edge handles to header handles and adapt handle side to 2D positions', () => {
  const graph = buildErdGraph(makeMultiSourceSchema(), 'mysql_crm');
  // Place orders cleanly LEFT of customers -> Right source to Left target
  const leftToRightNodes = graph.nodes.map(n => {
    if (n.data.table === 'orders') return { ...n, position: { x: 0, y: 0 }, data: { ...n.data, collapsed: true } };
    if (n.data.table === 'customers') return { ...n, position: { x: 500, y: 0 } };
    return n;
  });
  const boundLR = resolveEdgeHandlesForNodes(graph.edges, new Map(leftToRightNodes.map(n => [n.id, n])));
  const ordersEdgeLR = boundLR.find(e => e.data?.from_table === 'orders');
  assert.equal(ordersEdgeLR?.sourceHandle, HEADER_SOURCE_HANDLE);
  assert.equal(ordersEdgeLR?.targetHandle, colHandleId('customer_id', 'tgt'));

  // Place orders cleanly RIGHT of customers -> Left source to Right target (no wrap-around)
  const rightToLeftNodes = graph.nodes.map(n => {
    if (n.data.table === 'orders') return { ...n, position: { x: 600, y: 0 }, data: { ...n.data, collapsed: true } };
    if (n.data.table === 'customers') return { ...n, position: { x: 0, y: 0 } };
    return n;
  });
  const boundRL = resolveEdgeHandlesForNodes(graph.edges, new Map(rightToLeftNodes.map(n => [n.id, n])));
  const ordersEdgeRL = boundRL.find(e => e.data?.from_table === 'orders');
  assert.equal(ordersEdgeRL?.sourceHandle, HEADER_SOURCE_LEFT_HANDLE);
  assert.equal(ordersEdgeRL?.targetHandle, colHandleId('customer_id', 'tgt', 'right'));
  assert.equal(HEADER_TARGET_HANDLE, 'hdr-tgt');
  assert.equal(HEADER_TARGET_RIGHT_HANDLE, 'hdr-tgt-r');
});

function measureLayout(nodes, edges, posMap) {
  const boxes = nodes.map(n => {
    const p = posMap.get(n.id) || n.position;
    return { id: n.id, x1: p.x, y1: p.y, x2: p.x + CARD_WIDTH, y2: p.y + estimateCardHeight(n.data) };
  });
  let overlaps = 0;
  let minGap = Infinity;
  for (let i = 0; i < boxes.length; i += 1) {
    for (let j = i + 1; j < boxes.length; j += 1) {
      const a = boxes[i];
      const b = boxes[j];
      if (a.x1 < b.x2 && a.x2 > b.x1 && a.y1 < b.y2 && a.y2 > b.y1) overlaps += 1;
      const gx = Math.max(0, Math.max(a.x1 - b.x2, b.x1 - a.x2));
      const gy = Math.max(0, Math.max(a.y1 - b.y2, b.y1 - a.y2));
      minGap = Math.min(minGap, Math.hypot(gx, gy));
    }
  }
  const minX = Math.min(...boxes.map(b => b.x1));
  const maxX = Math.max(...boxes.map(b => b.x2));
  const minY = Math.min(...boxes.map(b => b.y1));
  const maxY = Math.max(...boxes.map(b => b.y2));
  const width = maxX - minX;
  const height = maxY - minY;
  const xBands = new Set(boxes.map(b => Math.floor((b.x1 - minX) / (CARD_WIDTH + 40)))).size;
  const yBands = new Set(boxes.map(b => Math.floor((b.y1 - minY) / 280))).size;
  const posLookup = new Map(boxes.map(b => [b.id, b]));
  const edgeDists = edges
    .filter(e => e.source !== e.target && posLookup.has(e.source) && posLookup.has(e.target))
    .map(e => {
      const a = posLookup.get(e.source);
      const b = posLookup.get(e.target);
      return Math.hypot((a.x1 + a.x2) / 2 - (b.x1 + b.x2) / 2, (a.y1 + a.y2) / 2 - (b.y1 + b.y2) / 2);
    });
  const avgEdgeDist = edgeDists.length ? edgeDists.reduce((s, d) => s + d, 0) / edgeDists.length : 0;
  let pairSum = 0;
  let pairCnt = 0;
  for (let i = 0; i < boxes.length; i += 1) {
    for (let j = i + 1; j < boxes.length; j += 1) {
      const a = boxes[i];
      const b = boxes[j];
      pairSum += Math.hypot((a.x1 + a.x2) / 2 - (b.x1 + b.x2) / 2, (a.y1 + a.y2) / 2 - (b.y1 + b.y2) / 2);
      pairCnt += 1;
    }
  }
  const avgAllPairDist = pairCnt ? pairSum / pairCnt : 0;
  return { width, height, aspectRatio: width / Math.max(1, height), overlaps, minGap, xBands, yBands, avgEdgeDist, avgAllPairDist };
}

test('computeAutoLayout distributes 2D layouts across RealEstateDB, hub stars, disconnected components, and parallel FKs', () => {
  // 1. High-degree hub schema (1 central hub + 14 satellites -> must form 2D ring, not a vertical strip)
  const hubTables = {
    hub_core: { columns: { id: { type: 'INT', primary_key: true, nullable: false }, name: { type: 'VARCHAR(64)' } } },
  };
  const hubRels = [];
  for (let i = 1; i <= 14; i += 1) {
    hubTables[`sat_${i}`] = {
      columns: {
        id: { type: 'INT', primary_key: true, nullable: false },
        hub_id: { type: 'INT', nullable: false },
        metric: { type: 'DECIMAL(12,2)' },
      },
    };
    hubRels.push({ from_table: `sat_${i}`, from_columns: ['hub_id'], to_table: 'hub_core', to_columns: ['id'], verification_status: 'verified' });
  }
  const hubGraph = buildErdGraph({ star_db: { label: 'StarDB', dialect: 'mysql', tables: hubTables, relationships: hubRels } }, 'all');
  const hubMetrics = measureLayout(hubGraph.nodes, hubGraph.edges, computeAutoLayout(hubGraph.nodes, hubGraph.edges));
  assert.equal(hubMetrics.overlaps, 0);
  assert.ok(hubMetrics.aspectRatio >= 0.85 && hubMetrics.aspectRatio <= 2.6, `Expected 2D hub aspect ratio, got ${hubMetrics.aspectRatio}`);
  assert.ok(hubMetrics.xBands >= 4 && hubMetrics.yBands >= 3, `Expected 2D hub spread, got xBands=${hubMetrics.xBands} yBands=${hubMetrics.yBands}`);

  // 2. Multiple disconnected components + isolated tables + parallel relationships between two tables
  const multiCompTables = {};
  const multiCompRels = [];
  for (let c = 0; c < 3; c += 1) {
    const size = 6 - c;
    for (let i = 0; i < size; i += 1) {
      const name = `c${c}_t${i}`;
      multiCompTables[name] = {
        columns: {
          id: { type: 'INT', primary_key: true },
          ref_id: { type: 'INT' },
          alt_ref_id: { type: 'INT' },
        },
      };
      if (i > 0) {
        multiCompRels.push({ from_table: name, from_columns: ['ref_id'], to_table: `c${c}_t0`, to_columns: ['id'], verification_status: 'verified' });
      }
    }
  }
  // Add parallel FK between c0_t1 and c0_t0
  multiCompRels.push({ from_table: 'c0_t1', from_columns: ['alt_ref_id'], to_table: 'c0_t0', to_columns: ['id'], verification_status: 'verified' });
  for (let k = 0; k < 5; k += 1) {
    multiCompTables[`iso_${k}`] = { columns: { id: { type: 'INT', primary_key: true } } };
  }
  const multiGraph = buildErdGraph({ multi_db: { label: 'MultiComp', dialect: 'mssql', tables: multiCompTables, relationships: multiCompRels } }, 'all');
  assert.equal(multiGraph.componentCount, 3);
  assert.equal(multiGraph.isolatedCount, 5);
  const multiMetrics = measureLayout(multiGraph.nodes, multiGraph.edges, computeAutoLayout(multiGraph.nodes, multiGraph.edges));
  assert.equal(multiMetrics.overlaps, 0);
  assert.ok(multiMetrics.aspectRatio >= 0.85 && multiMetrics.aspectRatio <= 2.6, `Expected 2D multi-component aspect ratio, got ${multiMetrics.aspectRatio}`);

  // Parallel edges between same table pair get distinct parallelIndex & parallelCount = 2
  const routedMulti = resolveEdgeHandlesForNodes(multiGraph.edges, new Map(multiGraph.nodes.map(n => [n.id, n])));
  const parallelPair = routedMulti.filter(e => e.data?.from_table === 'c0_t1' && e.data?.to_table === 'c0_t0');
  assert.equal(parallelPair.length, 2);
  assert.deepEqual(parallelPair.map(e => e.data?.parallelIndex).sort(), [0, 1]);
  assert.equal(parallelPair[0].data?.parallelCount, 2);

  // 3. RealEstateDB (~30 tables, 43 verified FKs) when cached locally
  const schemaPath = new URL('../../data/sql_generation_schema.json', import.meta.url);
  if (existsSync(schemaPath)) {
    const raw = JSON.parse(readFileSync(schemaPath, 'utf8'));
    const entry = Object.values(raw.sources || {}).find(
      s => Object.keys(s?.schema?.tables || {}).length >= 25 && (s?.schema?.relationships || []).length >= 30,
    );
    if (entry) {
      const reGraph = buildErdGraph({ real_estate: entry.schema }, 'all');
      const rePos = computeAutoLayout(reGraph.nodes, reGraph.edges);
      const reMetrics = measureLayout(reGraph.nodes, reGraph.edges, rePos);
      assert.equal(reMetrics.overlaps, 0, 'RealEstateDB layout must have zero overlapping cards');
      assert.ok(reMetrics.minGap >= 48, `RealEstateDB cards need channel clearance, got ${reMetrics.minGap}`);
      assert.ok(
        reMetrics.aspectRatio >= 0.9 && reMetrics.aspectRatio <= 2.4,
        `RealEstateDB must be 2D landscape (not vertical strip), got ${reMetrics.aspectRatio.toFixed(2)}`,
      );
      assert.ok(reMetrics.xBands >= 6 && reMetrics.yBands >= 5, `RealEstateDB must span 2D grid, got ${reMetrics.xBands}x${reMetrics.yBands}`);
      assert.ok(
        reMetrics.avgEdgeDist < reMetrics.avgAllPairDist * 0.72,
        `Connected tables must stay near each other (edge=${reMetrics.avgEdgeDist.toFixed(0)}, all=${reMetrics.avgAllPairDist.toFixed(0)})`,
      );
    }
  }
});

test('computeAutoLayout produces zero overlapping bounding boxes on a large 45-table synthetic schema with isolated tables', () => {
  const tables = {};
  const relationships = [];
  for (let i = 0; i < 45; i += 1) {
    const tName = `entity_${i}`;
    const cols = { id: { type: 'INT', primary_key: true, nullable: false }, label: { type: 'VARCHAR(80)', nullable: false } };
    if (i > 0 && i < 35) {
      const parentIdx = Math.floor((i - 1) / 3);
      cols[`parent_${parentIdx}_id`] = { type: 'INT', nullable: false };
      relationships.push({
        from_table: tName,
        from_columns: [`parent_${parentIdx}_id`],
        to_table: `entity_${parentIdx}`,
        to_columns: ['id'],
        verification_status: 'verified',
      });
    }
    tables[tName] = { columns: cols };
  }
  const graph = buildErdGraph({ large_db: { label: 'LargeDB', dialect: 'mysql', tables, relationships } }, 'all');
  const posMap = computeAutoLayout(graph.nodes, graph.edges);
  assert.equal(posMap.size, 45);
  assert.equal(graph.isolatedCount, 10);

  // Assert no two bounding rectangles overlap
  const boxes = graph.nodes.map(n => {
    const p = posMap.get(n.id);
    return { id: n.id, x1: p.x, y1: p.y, x2: p.x + CARD_WIDTH, y2: p.y + estimateCardHeight(n.data) };
  });
  for (let i = 0; i < boxes.length; i += 1) {
    for (let j = i + 1; j < boxes.length; j += 1) {
      const a = boxes[i];
      const b = boxes[j];
      const overlaps = a.x1 < b.x2 && a.x2 > b.x1 && a.y1 < b.y2 && a.y2 > b.y1;
      assert.equal(overlaps, false, `Overlap detected between ${a.id} and ${b.id}`);
    }
  }
});

test('ErdLeftExplorer, ErdRightInspector, and PlainView render dynamically with honest metadata states', () => {
  const sources = makeMultiSourceSchema();
  const graph = buildErdGraph(sources, 'all');
  const customersNode = graph.nodes.find(n => n.data.table === 'customers');
  const ordersEdge = graph.edges.find(e => e.data?.from_table === 'orders' && e.data?.to_table === 'customers');

  // 1. Left explorer searches both table and column names
  const leftHtml = renderToStaticMarkup(
    React.createElement(ErdLeftExplorer, {
      nodes: graph.nodes,
      selectedTableId: customersNode.id,
      highlightedColumn: { tableId: customersNode.id, column: 'email' },
      hiddenIds: new Set(),
      searchQuery: 'email',
      onSearchChange: () => {},
      onSelectTable: () => {},
      onSelectColumn: () => {},
      onToggleVisibility: () => {},
      onShowAll: () => {},
      onHideAll: () => {},
      onCollapseSidebar: () => {},
    }),
  );
  assert.match(leftHtml, /data-testid="erd-left-explorer"/);
  assert.match(leftHtml, /customers/);
  assert.match(leftHtml, /email/);
  assert.doesNotMatch(leftHtml, /audit_logs/);

  // 2. Right inspector: Table selected shows description, PK, columns, relationships, and honest stats notice
  const tableInspHtml = renderToStaticMarkup(
    React.createElement(ErdRightInspector, {
      selectedTable: customersNode,
      selectedEdge: null,
      allNodes: graph.nodes,
      allEdges: graph.edges,
      visibleNodeCount: graph.nodes.length,
      componentCount: graph.componentCount,
      isolatedCount: graph.isolatedCount,
      highlightedColumn: 'email',
      onSelectTable: () => {},
      onSelectEdge: () => {},
      onSelectColumn: () => {},
      onFocusTable: () => {},
      onClose: () => {},
    }),
  );
  assert.match(tableInspHtml, /Table Inspector/);
  assert.match(tableInspHtml, /Registered customer master records/);
  assert.match(tableInspHtml, /customer_id/);
  assert.match(tableInspHtml, /unavailable in lightweight schema metadata/i);

  // 3. Right inspector: Relationship selected shows endpoints, 1:N cardinality, verified badge
  const relInspHtml = renderToStaticMarkup(
    React.createElement(ErdRightInspector, {
      selectedTable: null,
      selectedEdge: ordersEdge,
      allNodes: graph.nodes,
      allEdges: graph.edges,
      visibleNodeCount: graph.nodes.length,
      componentCount: graph.componentCount,
      isolatedCount: graph.isolatedCount,
      highlightedColumn: null,
      onSelectTable: () => {},
      onSelectEdge: () => {},
      onSelectColumn: () => {},
      onFocusTable: () => {},
      onClose: () => {},
    }),
  );
  assert.match(relInspHtml, /Relationship Inspector/);
  assert.match(relInspHtml, /Verified Foreign-Key Constraint/);
  assert.match(relInspHtml, /1:N/);

  // 4. Right inspector: Empty selection shows overview and legend
  const emptyInspHtml = renderToStaticMarkup(
    React.createElement(ErdRightInspector, {
      selectedTable: null,
      selectedEdge: null,
      allNodes: graph.nodes,
      allEdges: graph.edges,
      visibleNodeCount: graph.nodes.length,
      componentCount: graph.componentCount,
      isolatedCount: graph.isolatedCount,
      highlightedColumn: null,
      onSelectTable: () => {},
      onSelectEdge: () => {},
      onSelectColumn: () => {},
      onFocusTable: () => {},
      onClose: () => {},
    }),
  );
  assert.match(emptyInspHtml, /Schema Overview/);
  assert.match(emptyInspHtml, /Verified foreign-key relationship/);
  assert.match(emptyInspHtml, /Inferred \/ unverified relationship/);

  // 5. Full PlainView workspace toolbar renders all controls
  const workspaceHtml = renderToStaticMarkup(
    React.createElement(PlainView, { sources, onClose: () => {} }),
  );
  assert.match(workspaceHtml, /data-testid="erd-plain-view-workspace"/);
  assert.match(workspaceHtml, /Relationship View/);
  assert.match(workspaceHtml, /Focus View/);
  assert.match(workspaceHtml, /Overview View/);
  assert.match(workspaceHtml, /Auto Layout/);
  assert.match(workspaceHtml, /All Sources \(2\)/);
  assert.match(workspaceHtml, /CRM MySQL/);
  assert.match(workspaceHtml, /ERP MSSQL/);
  assert.match(workspaceHtml, /fixed inset-0 z-\[100\] isolate/);
  assert.match(workspaceHtml, /h-screen w-screen/);
  assert.match(workspaceHtml, /background-color:/);
});

test('Layout preserves children tree path when hideShell toggles so Plain View does not unmount/flicker', () => {
  const Layout = require('../src/components/Layout.tsx').default;
  const baseProps = {
    user: { id: 1, name: 'Test User', email: 'test@example.com', role: 'admin' },
    page: 'schema',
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
    onModelChange: async () => {},
    mobile: false,
    setMobile: () => {},
    activeSourceId: 'all',
    setActiveSourceId: () => {},
    sourceRevision: 0,
    schemaSidebarOpen: false,
    setSchemaSidebarOpen: () => {},
    onQuickPrompt: () => {},
  };

  const child = React.createElement('div', { 'data-testid': 'schema-child' }, 'schema-content');
  const shownHtml = renderToStaticMarkup(
    React.createElement(Layout, { ...baseProps, hideShell: false }, child),
  );
  const hiddenHtml = renderToStaticMarkup(
    React.createElement(Layout, { ...baseProps, hideShell: true }, child),
  );

  // Shell chrome present when hideShell=false
  assert.match(shownHtml, /<aside[\s>]/);
  assert.match(shownHtml, /<header[\s>]/);
  assert.match(shownHtml, /data-testid="schema-child"/);

  // Shell chrome excluded when hideShell=true, while <main> wrapper is preserved at the same depth
  assert.doesNotMatch(hiddenHtml, /<aside[\s>]/);
  assert.doesNotMatch(hiddenHtml, /<header[\s>]/);
  assert.match(hiddenHtml, /<main[^>]*><div data-testid="schema-child">schema-content<\/div><\/main>/);

  // Guard against early-return wrapper divergence in Layout.tsx that causes React unmount/remount loops
  const layoutSource = readFileSync(new URL('../src/components/Layout.tsx', import.meta.url), 'utf8');
  assert.doesNotMatch(layoutSource, /if\s*\(\s*hideShell\s*\)\s*\{\s*return\b/);
});
