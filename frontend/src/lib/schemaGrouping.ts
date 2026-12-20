/**
 * Dynamic, metadata-driven schema grouping and local search for Atlas AI Schema Explorer.
 *
 * Guarantees:
 * - Zero hardcoded database or table names.
 * - Uses actual table names, column names, descriptions, hints, and FK relationships.
 * - Every discovered table appears in exactly one group (never dropped or duplicated).
 * - Uncategorized tables fall back cleanly to "Other Tables".
 */

import type { Column, SchemaRelationship } from './api';

export type SchemaTableEntry = {
  key: string;
  name: string;
  db: string;
  sourceId: string;
  source: 'sql' | 'file';
  columns: Record<string, Column>;
  description?: string;
  relationships?: SchemaRelationship[];
  columnCount: number;
  relationshipCount: number;
};

export type SchemaGroupIconKey =
  | 'users'
  | 'building'
  | 'wallet'
  | 'chart'
  | 'map'
  | 'briefcase'
  | 'sliders'
  | 'sheet'
  | 'folder';

export type SchemaGroup = {
  id: string;
  label: string;
  icon: SchemaGroupIconKey;
  tables: SchemaTableEntry[];
};

export type FilteredSchemaGroup = SchemaGroup & {
  matchedColumnsByTable: Record<string, string[]>;
};

type DomainArchetype = {
  id: string;
  label: string;
  icon: SchemaGroupIconKey;
  order: number;
  keywords: Set<string>;
};

const DOMAIN_ARCHETYPES: DomainArchetype[] = [
  {
    id: 'customers_bookings',
    label: 'Bookings & Customers',
    icon: 'users',
    order: 1,
    keywords: new Set([
      'booking', 'bookings', 'customer', 'customers', 'client', 'clients', 'buyer', 'buyers',
      'user', 'users', 'member', 'members', 'contact', 'contacts', 'lead', 'leads', 'prospect',
      'prospects', 'guest', 'guests', 'reservation', 'reservations', 'subscriber', 'subscribers',
      'patient', 'patients', 'student', 'students', 'tenant', 'tenants', 'crm', 'profile',
      'profiles', 'account', 'accounts', 'inquiry', 'inquiries', 'enquiry', 'enquiries',
    ]),
  },
  {
    id: 'projects_operations',
    label: 'Projects & Operations',
    icon: 'building',
    order: 2,
    keywords: new Set([
      'project', 'projects', 'property', 'properties', 'building', 'buildings', 'tower', 'towers',
      'unit', 'units', 'floor', 'floors', 'site', 'sites', 'construction', 'milestone', 'milestones',
      'inventory', 'warehouse', 'warehouses', 'product', 'products', 'item', 'items', 'catalog',
      'asset', 'assets', 'shipment', 'shipments', 'delivery', 'deliveries', 'supply', 'facility',
      'facilities', 'plant', 'workorder', 'task', 'tasks', 'phase', 'phases', 'block', 'blocks',
      'plot', 'plots', 'flat', 'flats', 'apartment', 'apartments', 'sku',
    ]),
  },
  {
    id: 'payments_finance',
    label: 'Payments & Finance',
    icon: 'wallet',
    order: 3,
    keywords: new Set([
      'payment', 'payments', 'invoice', 'invoices', 'billing', 'bill', 'bills', 'transaction',
      'transactions', 'ledger', 'refund', 'refunds', 'tax', 'taxes', 'fee', 'fees', 'payout',
      'payouts', 'receipt', 'receipts', 'finance', 'financial', 'budget', 'budgets', 'cost',
      'costs', 'expense', 'expenses', 'credit', 'debit', 'loan', 'loans', 'installment',
      'installments', 'collection', 'collections', 'commission', 'commissions', 'salary',
      'payroll', 'bank', 'currency', 'exchange', 'rate', 'rates', 'price', 'pricing', 'dues',
      'outstanding', 'receivable', 'receivables', 'payable', 'payables', 'settlement',
    ]),
  },
  {
    id: 'sales_analytics',
    label: 'Sales & Analytics',
    icon: 'chart',
    order: 4,
    keywords: new Set([
      'sale', 'sales', 'order', 'orders', 'deal', 'deals', 'quote', 'quotes', 'contract',
      'contracts', 'revenue', 'profit', 'margin', 'pipeline', 'campaign', 'campaigns',
      'marketing', 'funnel', 'metric', 'metrics', 'kpi', 'kpis', 'report', 'reports',
      'summary', 'analytics', 'forecast', 'target', 'targets', 'performance', 'cancellation',
      'cancellations', 'cancel', 'churn', 'discount', 'discounts', 'offer', 'offers', 'channel',
      'channels', 'conversion', 'conversions',
    ]),
  },
  {
    id: 'geography_regions',
    label: 'Geography & Regions',
    icon: 'map',
    order: 5,
    keywords: new Set([
      'region', 'regions', 'country', 'countries', 'state', 'states', 'city', 'cities',
      'location', 'locations', 'address', 'addresses', 'branch', 'branches', 'store', 'stores',
      'office', 'offices', 'zone', 'zones', 'territory', 'territories', 'area', 'areas',
      'district', 'districts', 'postal', 'zip', 'geo', 'geography', 'map', 'coordinate',
      'coordinates', 'market', 'markets',
    ]),
  },
  {
    id: 'people_organization',
    label: 'People & Organization',
    icon: 'briefcase',
    order: 6,
    keywords: new Set([
      'employee', 'employees', 'staff', 'agent', 'agents', 'broker', 'brokers', 'manager',
      'managers', 'team', 'teams', 'department', 'departments', 'role', 'roles', 'hr',
      'attendance', 'shift', 'shifts', 'vendor', 'vendors', 'supplier', 'suppliers',
      'partner', 'partners', 'rep', 'reps', 'executive', 'executives',
    ]),
  },
  {
    id: 'reference_system',
    label: 'Reference & System',
    icon: 'sliders',
    order: 7,
    keywords: new Set([
      'config', 'configuration', 'setting', 'settings', 'lookup', 'status', 'statuses',
      'type', 'types', 'category', 'categories', 'tag', 'tags', 'log', 'logs', 'audit',
      'event', 'events', 'history', 'session', 'sessions', 'permission', 'permissions',
      'schedule', 'calendar', 'date', 'dates', 'metadata', 'migration', 'migrations',
    ]),
  },
];

const IGNORED_PREFIXES = new Set([
  'tbl', 'tb', 'dim', 'fact', 'fct', 'stg', 'raw', 'src', 'dbo', 'vw', 'v', 't', 'm', 'lkp', 'ref',
]);

function tokenize(input: string): string[] {
  if (!input) return [];
  return input
    .replace(/([a-z0-9])([A-Z])/g, '$1 $2')
    .toLowerCase()
    .split(/[^a-z0-9]+/)
    .filter(token => token.length >= 2 && !IGNORED_PREFIXES.has(token));
}

function scoreTableAgainstArchetypes(entry: SchemaTableEntry): { id: string; score: number } | null {
  const nameTokens = tokenize(entry.name);
  const descTokens = tokenize(entry.description ?? '');
  const colTokens: string[] = [];
  for (const [colName, colMeta] of Object.entries(entry.columns || {})) {
    colTokens.push(...tokenize(colName));
    if (colMeta?.hint) colTokens.push(...tokenize(colMeta.hint));
  }

  let bestId: string | null = null;
  let bestScore = 0;

  for (const arch of DOMAIN_ARCHETYPES) {
    let score = 0;
    for (const tok of nameTokens) {
      if (arch.keywords.has(tok)) score += 4;
    }
    for (const tok of descTokens) {
      if (arch.keywords.has(tok)) score += 2;
    }
    const seenCols = new Set<string>();
    for (const tok of colTokens) {
      if (arch.keywords.has(tok) && !seenCols.has(tok)) {
        seenCols.add(tok);
        score += 1;
      }
    }
    if (score > bestScore) {
      bestScore = score;
      bestId = arch.id;
    }
  }

  // Require confident match (>= 3 points: at least a name match, description+column, or 3 distinct columns)
  if (bestId && bestScore >= 3) {
    return { id: bestId, score: bestScore };
  }
  return null;
}

function humanizePrefix(prefix: string): string {
  return prefix.charAt(0).toUpperCase() + prefix.slice(1).toLowerCase();
}

export function groupSchemaTables(tables: SchemaTableEntry[]): SchemaGroup[] {
  if (!tables.length) return [];

  const assigned = new Map<string, string>(); // table.key -> groupId
  const customLabels = new Map<string, { label: string; icon: SchemaGroupIconKey; order: number }>();

  // Pass 1: Direct metadata/description/column scoring + spreadsheets separation
  for (const table of tables) {
    if (table.source === 'file') {
      assigned.set(table.key, 'spreadsheets');
      continue;
    }
    const match = scoreTableAgainstArchetypes(table);
    if (match) {
      assigned.set(table.key, match.id);
    }
  }

  // Pass 2: Relationship affinity for uncategorized SQL tables (if connected neighbors share a category)
  const bySourceAndName = new Map<string, SchemaTableEntry>();
  for (const t of tables) {
    bySourceAndName.set(`${t.sourceId}::${t.name.toLowerCase()}`, t);
  }

  for (const table of tables) {
    if (assigned.has(table.key) || !table.relationships?.length) continue;
    const neighborCounts = new Map<string, number>();
    let totalNeighbors = 0;
    for (const rel of table.relationships) {
      let neighborName: string | null = null;
      if (rel.from_table === table.name && rel.to_table !== table.name) {
        neighborName = rel.to_table;
      } else if (rel.to_table === table.name && rel.from_table !== table.name) {
        neighborName = rel.from_table;
      }
      if (!neighborName) continue;
      const neighbor = bySourceAndName.get(`${table.sourceId}::${neighborName.toLowerCase()}`);
      if (!neighbor) continue;
      const neighborGroup = assigned.get(neighbor.key);
      if (neighborGroup && neighborGroup !== 'other' && neighborGroup !== 'spreadsheets') {
        neighborCounts.set(neighborGroup, (neighborCounts.get(neighborGroup) ?? 0) + 1);
        totalNeighbors += 1;
      }
    }
    if (totalNeighbors > 0) {
      let topGroup: string | null = null;
      let topCount = 0;
      for (const [gid, count] of neighborCounts.entries()) {
        if (count > topCount) {
          topCount = count;
          topGroup = gid;
        }
      }
      if (topGroup && topCount / totalNeighbors >= 0.5) {
        assigned.set(table.key, topGroup);
      }
    }
  }

  // Pass 3: Prefix clustering for remaining uncategorized tables when >= 2 share a meaningful prefix
  const remaining = tables.filter(t => !assigned.has(t.key));
  const prefixBuckets = new Map<string, SchemaTableEntry[]>();
  for (const t of remaining) {
    const toks = tokenize(t.name);
    if (toks.length >= 2 && toks[0].length >= 3) {
      const bucket = prefixBuckets.get(toks[0]) ?? [];
      bucket.push(t);
      prefixBuckets.set(toks[0], bucket);
    }
  }
  let customOrder = 50;
  for (const [prefix, bucket] of prefixBuckets.entries()) {
    if (bucket.length >= 2) {
      const gid = `prefix_${prefix}`;
      customLabels.set(gid, {
        label: `${humanizePrefix(prefix)} Tables`,
        icon: 'folder',
        order: customOrder++,
      });
      for (const t of bucket) {
        assigned.set(t.key, gid);
      }
    }
  }

  // Pass 4: Fallback to Other Tables
  for (const t of tables) {
    if (!assigned.has(t.key)) {
      assigned.set(t.key, 'other');
    }
  }

  // Assemble groups cleanly sorted
  const grouped = new Map<string, SchemaTableEntry[]>();
  for (const t of tables) {
    const gid = assigned.get(t.key) ?? 'other';
    const list = grouped.get(gid) ?? [];
    list.push(t);
    grouped.set(gid, list);
  }

  const archetypeById = new Map(DOMAIN_ARCHETYPES.map(a => [a.id, a]));
  const result: Array<SchemaGroup & { _order: number }> = [];

  for (const [gid, list] of grouped.entries()) {
    list.sort((a, b) => a.name.localeCompare(b.name));
    if (gid === 'spreadsheets') {
      result.push({
        id: 'spreadsheets',
        label: 'Spreadsheets & Files',
        icon: 'sheet',
        tables: list,
        _order: 80,
      });
    } else if (gid === 'other') {
      result.push({
        id: 'other',
        label: 'Other Tables',
        icon: 'folder',
        tables: list,
        _order: 99,
      });
    } else if (archetypeById.has(gid)) {
      const arch = archetypeById.get(gid)!;
      result.push({
        id: arch.id,
        label: arch.label,
        icon: arch.icon,
        tables: list,
        _order: arch.order,
      });
    } else if (customLabels.has(gid)) {
      const meta = customLabels.get(gid)!;
      result.push({
        id: gid,
        label: meta.label,
        icon: meta.icon,
        tables: list,
        _order: meta.order,
      });
    }
  }

  result.sort((a, b) => a._order - b._order || a.label.localeCompare(b.label));
  return result.map(({ _order: _, ...group }) => group);
}

export function filterSchemaGroups(
  groups: SchemaGroup[],
  query: string,
  selectedGroupId = 'all',
  selectedSourceId = 'all',
): FilteredSchemaGroup[] {
  const needle = query.trim().toLowerCase();
  const out: FilteredSchemaGroup[] = [];

  for (const group of groups) {
    if (selectedGroupId !== 'all' && group.id !== selectedGroupId) continue;

    const matchedTables: SchemaTableEntry[] = [];
    const matchedColumnsByTable: Record<string, string[]> = {};

    for (const table of group.tables) {
      if (selectedSourceId !== 'all' && table.sourceId !== selectedSourceId) continue;

      if (!needle) {
        matchedTables.push(table);
        continue;
      }

      const nameMatch = table.name.toLowerCase().includes(needle);
      const descMatch = (table.description ?? '').toLowerCase().includes(needle);
      const dbMatch = table.db.toLowerCase().includes(needle);
      const groupMatch = group.label.toLowerCase().includes(needle);

      const matchingCols: string[] = [];
      for (const [colName, colMeta] of Object.entries(table.columns || {})) {
        if (
          colName.toLowerCase().includes(needle) ||
          (colMeta?.hint ?? '').toLowerCase().includes(needle) ||
          (colMeta?.type ?? '').toLowerCase().includes(needle)
        ) {
          matchingCols.push(colName);
        }
      }

      if (nameMatch || descMatch || dbMatch || groupMatch || matchingCols.length > 0) {
        matchedTables.push(table);
        if (matchingCols.length > 0) {
          matchedColumnsByTable[table.key] = matchingCols;
        }
      }
    }

    if (matchedTables.length > 0) {
      out.push({
        ...group,
        tables: matchedTables,
        matchedColumnsByTable,
      });
    }
  }

  return out;
}

export function getHighlightSegments(
  text: string,
  query: string,
): Array<{ text: string; match: boolean }> {
  const needle = query.trim();
  if (!needle || !text) return [{ text, match: false }];

  const lowerText = text.toLowerCase();
  const lowerNeedle = needle.toLowerCase();
  const segments: Array<{ text: string; match: boolean }> = [];
  let cursor = 0;

  while (cursor < text.length) {
    const idx = lowerText.indexOf(lowerNeedle, cursor);
    if (idx === -1) {
      segments.push({ text: text.slice(cursor), match: false });
      break;
    }
    if (idx > cursor) {
      segments.push({ text: text.slice(cursor, idx), match: false });
    }
    segments.push({ text: text.slice(idx, idx + needle.length), match: true });
    cursor = idx + needle.length;
  }

  return segments.length ? segments : [{ text, match: false }];
}
