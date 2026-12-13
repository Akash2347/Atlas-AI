/**
 * Pure, schema-driven ERD graph builder, verified cardinality resolver,
 * and connectivity-aware layered auto-layout engine.
 *
 * Zero hardcoded table names, column names, or dataset-specific layout rules.
 */
import type { Edge, Node } from '@xyflow/react';
import type { Column, DbSchema, SchemaRelationship } from '../../lib/api';

export type ErdSources = Record<string, DbSchema>;
export type ErdViewMode = 'relationships' | 'focus' | 'overview';
export type RelationshipVerificationStatus = 'verified' | 'inferred' | 'unverified';

export type TableHeaderTheme = {
  id: string;
  headerBg: string;
  headerBorder: string;
  accent: string;
  badgeBg: string;
};

// Restrained, high-contrast ERD table header tones (dark navy card aesthetic inspired by modern ERD tools).
export const TABLE_HEADER_THEMES: readonly TableHeaderTheme[] = [
  { id: 'blue', headerBg: '#1D4ED8', headerBorder: '#3B82F6', accent: '#60A5FA', badgeBg: 'rgba(59,130,246,0.22)' },
  { id: 'emerald', headerBg: '#047857', headerBorder: '#10B981', accent: '#34D399', badgeBg: 'rgba(16,185,129,0.22)' },
  { id: 'violet', headerBg: '#6D28D9', headerBorder: '#8B5CF6', accent: '#A78BFA', badgeBg: 'rgba(139,92,246,0.22)' },
  { id: 'amber', headerBg: '#B45309', headerBorder: '#F59E0B', accent: '#FBBF24', badgeBg: 'rgba(245,158,11,0.22)' },
  { id: 'cyan', headerBg: '#0E7490', headerBorder: '#06B6D4', accent: '#22D3EE', badgeBg: 'rgba(6,182,212,0.22)' },
  { id: 'rose', headerBg: '#BE123C', headerBorder: '#F43F5E', accent: '#FB7185', badgeBg: 'rgba(244,63,94,0.22)' },
  { id: 'indigo', headerBg: '#4338CA', headerBorder: '#6366F1', accent: '#818CF8', badgeBg: 'rgba(99,102,241,0.22)' },
  { id: 'teal', headerBg: '#0F766E', headerBorder: '#14B8A6', accent: '#2DD4BF', badgeBg: 'rgba(20,184,166,0.22)' },
];

export function headerThemeForTable(compositeId: string): TableHeaderTheme {
  let hash = 2166136261;
  for (let i = 0; i < compositeId.length; i += 1) {
    hash ^= compositeId.charCodeAt(i);
    hash = Math.imul(hash, 16777619);
  }
  return TABLE_HEADER_THEMES[Math.abs(hash) % TABLE_HEADER_THEMES.length];
}

export type ErdTableData = {
  sourceId: string;
  dialect: string;
  database: string;
  schema: string;
  table: string;
  fullTableName: string;
  description?: string;
  columns: Record<string, Column>;
  columnOrder: string[];
  primaryKeys: string[];
  foreignKeys: string[];
  uniqueConstraintCount: number;
  relationshipCount: number;
  showSourceBadge: boolean;
  headerTheme: TableHeaderTheme;
  // Runtime presentation flags (updated without recreating node positions)
  compact?: boolean;
  collapsed?: boolean;
  selected?: boolean;
  highlighted?: boolean;
  dimmed?: boolean;
  highlightedColumn?: string | null;
  onToggleCollapse?: (id: string) => void;
  onSelectColumn?: (tableId: string, columnName: string) => void;
};

export type ErdRelationshipData = SchemaRelationship & {
  sourceId: string;
  database: string;
  dialect: string;
  fromNodeId: string;
  toNodeId: string;
  cardinality: '1:1' | '1:N' | 'N:1' | 'N:M' | string;
  verificationStatus: RelationshipVerificationStatus;
  relationshipType: string;
  parallelIndex?: number;
  parallelCount?: number;
  highlighted?: boolean;
  dimmed?: boolean;
  selected?: boolean;
};

export type ErdTableNode = Node<ErdTableData, 'erdTable'>;
export type ErdRelationshipEdge = Edge<ErdRelationshipData, 'erdEdge'>;

export type ErdGraph = {
  nodes: ErdTableNode[];
  edges: ErdRelationshipEdge[];
  skippedRelationships: number;
  componentCount: number;
  isolatedCount: number;
};

export const CARD_WIDTH = 276;
export const HEADER_SOURCE_HANDLE = 'hdr-src';
export const HEADER_TARGET_HANDLE = 'hdr-tgt';
export const HEADER_SOURCE_LEFT_HANDLE = 'hdr-src-l';
export const HEADER_TARGET_RIGHT_HANDLE = 'hdr-tgt-r';

export const idPart = (value: string) => encodeURIComponent(value).replaceAll(':', '%3A');
export const colHandleId = (col: string, kind: 'src' | 'tgt', side?: 'left' | 'right') => {
  if (kind === 'src' && side === 'left') return `col-src-l:${idPart(col)}`;
  if (kind === 'tgt' && side === 'right') return `col-tgt-r:${idPart(col)}`;
  return `col-${kind}:${idPart(col)}`;
};

export function tableIdentity(sourceId: string, source: DbSchema, tableName: string) {
  const parts = tableName.split('.');
  const schema = parts.length > 1 ? parts.slice(0, -1).join('.') : 'default';
  const table = parts.at(-1) || tableName;
  const database = source.label || sourceId;
  return {
    id: `${idPart(sourceId)}:${idPart(database)}:${idPart(schema)}:${idPart(table)}`,
    database,
    schema,
    table,
    fullTableName: tableName,
  };
}

export function visibleColumnsForNode(data: ErdTableData): string[] {
  if (data.collapsed) return [];
  if (data.compact) {
    // In Overview View, prioritize PK/FK columns first up to 5 columns
    const keySet = new Set([...data.primaryKeys, ...data.foreignKeys]);
    const keys = data.columnOrder.filter(c => keySet.has(c));
    const rest = data.columnOrder.filter(c => !keySet.has(c));
    return [...keys, ...rest].slice(0, 5);
  }
  // Full Plain / Relationship / Focus View: show up to 16 columns directly on card (scroll/inspector shows all)
  return data.columnOrder.slice(0, 16);
}

export function estimateCardHeight(data: ErdTableData): number {
  const headerH = 42;
  const footerH = 30;
  if (data.collapsed) return headerH + footerH;
  const visibleCount = visibleColumnsForNode(data).length;
  const overflowRow = data.columnOrder.length > visibleCount ? 26 : 0;
  return headerH + visibleCount * 26 + overflowRow + footerH + 8;
}

function sameColumnSet(a: string[], b: string[]): boolean {
  if (a.length !== b.length || a.length === 0) return false;
  const setA = new Set(a.map(s => s.toLowerCase()));
  return b.every(s => setA.has(s.toLowerCase()));
}

export function deriveVerifiedCardinality(
  rel: SchemaRelationship,
  fromTableMeta: DbSchema['tables'][string],
  fromPrimaryKeys: string[],
): string {
  if (rel.cardinality) return rel.cardinality;
  const status = (rel.verification_status || 'verified').toLowerCase();
  if (status !== 'verified') return 'Unverified';
  const fromCols = rel.from_columns || [];
  if (sameColumnSet(fromCols, fromPrimaryKeys)) return '1:1';
  const uniques = fromTableMeta.unique_constraints || [];
  if (uniques.some(group => sameColumnSet(fromCols, group))) return '1:1';
  return '1:N';
}

function normalizeVerificationStatus(raw?: string): RelationshipVerificationStatus {
  const lower = (raw || 'verified').toLowerCase();
  if (lower === 'inferred') return 'inferred';
  if (lower === 'unverified') return 'unverified';
  return 'verified';
}

type LayoutBlock = {
  width: number;
  height: number;
  coords: Map<string, { x: number; y: number }>;
};

const SNAP_GRID = 16;
const snap = (v: number) => Math.round(v / SNAP_GRID) * SNAP_GRID;

/**
 * Deterministic 2D force-guided ERD layout for a single connected component:
 * 1. Hub-centric spanning-tree elliptical seeding (subtree-weighted angular sectors, ~1.55:1 landscape).
 * 2. Rectangular card-size-aware force refinement (edge springs + box repulsion + gentle landscape gravity).
 * 3. Guaranteed zero-overlap minimum-displacement rectangular separation + 16px grid alignment.
 */
function layoutConnectedComponent(
  group: string[],
  nodeMap: Map<string, ErdTableNode>,
  adj: Map<string, Set<string>>,
  directedOut: Map<string, Set<string>>,
): LayoutBlock {
  const n = group.length;
  const coords = new Map<string, { x: number; y: number }>();
  if (n === 0) return { width: 0, height: 0, coords };

  const heights = group.map(id => {
    const node = nodeMap.get(id);
    return node ? estimateCardHeight(node.data) : 220;
  });

  if (n === 1) {
    coords.set(group[0], { x: 0, y: 0 });
    return { width: CARD_WIDTH, height: heights[0], coords };
  }

  // Fast clean horizontal pair for 2-table components (parent left, child right)
  if (n === 2) {
    const [a, b] = group;
    const aIsParent = directedOut.get(a)?.has(b);
    const leftId = aIsParent ? a : b;
    const rightId = aIsParent ? b : a;
    const leftH = estimateCardHeight(nodeMap.get(leftId)!.data);
    const rightH = estimateCardHeight(nodeMap.get(rightId)!.data);
    const maxH = Math.max(leftH, rightH);
    coords.set(leftId, { x: 0, y: snap((maxH - leftH) / 2) });
    coords.set(rightId, { x: snap(CARD_WIDTH + 144), y: snap((maxH - rightH) / 2) });
    return { width: snap(CARD_WIDTH * 2 + 144), height: maxH, coords };
  }

  const groupSet = new Set(group);
  const nameOf = (id: string) => nodeMap.get(id)?.data.table || id;
  const degOf = (id: string) => {
    let d = 0;
    for (const nb of adj.get(id) || []) if (groupSet.has(nb)) d += 1;
    return d;
  };

  // Sort deterministically: highest-connectivity hub first
  const ordered = [...group].sort((a, b) => degOf(b) - degOf(a) || nameOf(a).localeCompare(nameOf(b)));
  const indexOf = new Map(ordered.map((id, idx) => [id, idx]));
  const w = ordered.map(() => CARD_WIDTH);
  const h = ordered.map(id => {
    const node = nodeMap.get(id);
    return node ? estimateCardHeight(node.data) : 220;
  });
  const deg = ordered.map(id => degOf(id));
  const mass = deg.map(d => 1 + 0.55 * Math.sqrt(d));

  // Build unique undirected edge index pairs within component
  const uniqueEdges: Array<[number, number]> = [];
  const edgePairSeen = new Set<string>();
  for (let i = 0; i < n; i += 1) {
    for (const nb of adj.get(ordered[i]) || []) {
      const j = indexOf.get(nb);
      if (j === undefined || j <= i) continue;
      const key = `${i}:${j}`;
      if (!edgePairSeen.has(key)) {
        edgePairSeen.add(key);
        uniqueEdges.push([i, j]);
      }
    }
  }

  // Stage 1: Hub-centric BFS spanning tree with subtree-weighted elliptical 2D angular sectors
  const rootIdx = 0;
  const treeChildren: number[][] = Array.from({ length: n }, () => []);
  const depth = new Int32Array(n).fill(-1);
  depth[rootIdx] = 0;
  const bfsOrder: number[] = [rootIdx];
  for (let q = 0; q < bfsOrder.length; q += 1) {
    const u = bfsOrder[q];
    const neighbors = [...(adj.get(ordered[u]) || [])]
      .map(nb => indexOf.get(nb))
      .filter((idx): idx is number => idx !== undefined && depth[idx] === -1)
      .sort((a, b) => deg[b] - deg[a] || nameOf(ordered[a]).localeCompare(nameOf(ordered[b])));
    for (const v of neighbors) {
      if (depth[v] !== -1) continue;
      depth[v] = depth[u] + 1;
      treeChildren[u].push(v);
      bfsOrder.push(v);
    }
  }

  const subtreeWeight = new Float64Array(n).fill(1);
  for (let q = bfsOrder.length - 1; q >= 0; q -= 1) {
    const u = bfsOrder[q];
    let sum = 1;
    for (const c of treeChildren[u]) sum += subtreeWeight[c];
    subtreeWeight[u] = sum;
  }

  const cx = new Float64Array(n);
  const cy = new Float64Array(n);
  const rootChildrenCount = treeChildren[rootIdx].length;
  const ringScale = Math.max(1, Math.min(1.85, rootChildrenCount / 6));

  function seedSubtree(u: number, angleStart: number, angleEnd: number) {
    const children = treeChildren[u];
    if (!children.length) return;
    let totalW = 0;
    for (const c of children) totalW += subtreeWeight[c];
    let cursor = angleStart;
    for (const c of children) {
      const span = ((angleEnd - angleStart) * subtreeWeight[c]) / Math.max(1, totalW);
      const mid = cursor + span / 2;
      const d = depth[c];
      const rx = d * (CARD_WIDTH + 200) * (d === 1 ? ringScale : 1);
      const ry = d * 310 * (d === 1 ? ringScale : 1);
      cx[c] = rx * Math.cos(mid);
      cy[c] = ry * Math.sin(mid);
      seedSubtree(c, cursor, cursor + span);
      cursor += span;
    }
  }
  seedSubtree(rootIdx, -Math.PI, Math.PI);

  // Stage 2: Box-aware 2D force-directed refinement (deterministic cooling, no randomness)
  const iterations = Math.min(180, Math.max(100, n * 5));
  const fx = new Float64Array(n);
  const fy = new Float64Array(n);

  for (let iter = 0; iter < iterations; iter += 1) {
    const cooling = 1 - iter / iterations;
    const maxStep = 92 * cooling + 3;
    fx.fill(0);
    fy.fill(0);

    // Pairwise box-aware repulsion
    for (let i = 0; i < n; i += 1) {
      for (let j = i + 1; j < n; j += 1) {
        let dx = cx[i] - cx[j];
        let dy = cy[i] - cy[j];
        if (Math.abs(dx) < 0.01 && Math.abs(dy) < 0.01) {
          const angle = ((i * 7 + j * 13) % 360) * (Math.PI / 180);
          dx = Math.cos(angle);
          dy = Math.sin(angle);
        }
        const reqX = (w[i] + w[j]) / 2 + 104;
        const reqY = (h[i] + h[j]) / 2 + 78;
        const nx = dx / reqX;
        const ny = dy / reqY;
        const nd = Math.hypot(nx, ny);
        if (nd < 2.4) {
          const strength = nd < 1.0 ? 2.5 / Math.max(nd, 0.14) : 0.7 / (nd * nd);
          const ux = (nx / nd) * reqX * 0.15 * strength;
          const uy = (ny / nd) * reqY * 0.15 * strength;
          fx[i] += ux;
          fy[i] += uy;
          fx[j] -= ux;
          fy[j] -= uy;
        }
      }
    }

    // Verified relationship spring attraction
    for (let e = 0; e < uniqueEdges.length; e += 1) {
      const [a, b] = uniqueEdges[e];
      const dx = cx[b] - cx[a];
      const dy = cy[b] - cy[a];
      const reqX = (w[a] + w[b]) / 2 + 124;
      const reqY = (h[a] + h[b]) / 2 + 92;
      const nx = dx / reqX;
      const ny = dy / reqY;
      const nd = Math.hypot(nx, ny);
      if (nd > 0.01) {
        const delta = nd - 1.15;
        const pull = delta > 0 ? delta * 0.22 : delta * 0.09;
        const sx = (nx / nd) * reqX * pull;
        const sy = (ny / nd) * reqY * pull;
        fx[a] += sx;
        fy[a] += sy;
        fx[b] -= sx;
        fy[b] -= sy;
      }
    }

    // Gentle landscape centering gravity (2x stronger Y pull than X pull keeps ~1.55:1 widescreen aspect)
    let meanX = 0;
    let meanY = 0;
    for (let i = 0; i < n; i += 1) {
      meanX += cx[i];
      meanY += cy[i];
    }
    meanX /= n;
    meanY /= n;
    for (let i = 0; i < n; i += 1) {
      fx[i] -= (cx[i] - meanX) * 0.01;
      fy[i] -= (cy[i] - meanY) * 0.04;
    }

    // Integrate bounded by cooling step and hub mass
    for (let i = 0; i < n; i += 1) {
      const mx = fx[i] / mass[i];
      const my = fy[i] / mass[i];
      const mag = Math.hypot(mx, my);
      if (mag > 0.001) {
        const scale = Math.min(mag, maxStep) / mag;
        cx[i] += mx * scale;
        cy[i] += my * scale;
      }
    }
  }

  // Stage 3: Guaranteed zero-overlap rectangular separation with generous connector channels
  const PAD_X = 88;
  const PAD_Y = 68;
  for (let pass = 0; pass < 160; pass += 1) {
    let anyOverlap = false;
    for (let i = 0; i < n; i += 1) {
      for (let j = i + 1; j < n; j += 1) {
        const dx = cx[j] - cx[i];
        const dy = cy[j] - cy[i];
        const reqX = (w[i] + w[j]) / 2 + PAD_X;
        const reqY = (h[i] + h[j]) / 2 + PAD_Y;
        const ox = reqX - Math.abs(dx);
        const oy = reqY - Math.abs(dy);
        if (ox > 0 && oy > 0) {
          anyOverlap = true;
          const totalM = mass[i] + mass[j];
          const shareI = mass[j] / totalM;
          const shareJ = mass[i] / totalM;
          // Favor horizontal resolution so tall table cards spread naturally across widescreen 2D canvas
          if (ox / reqX <= (oy / reqY) * 1.42) {
            const dir = dx === 0 ? (i < j ? 1 : -1) : Math.sign(dx);
            const push = ox + 2;
            cx[i] -= dir * push * shareI;
            cx[j] += dir * push * shareJ;
          } else {
            const dir = dy === 0 ? (i < j ? 1 : -1) : Math.sign(dy);
            const push = oy + 2;
            cy[i] -= dir * push * shareI;
            cy[j] += dir * push * shareJ;
          }
        }
      }
    }
    if (!anyOverlap) break;
  }

  // Convert center coords to snapped top-left coords and guarantee zero overlap after grid snap
  const tx = ordered.map((_, i) => snap(cx[i] - w[i] / 2));
  const ty = ordered.map((_, i) => snap(cy[i] - h[i] / 2));
  const MIN_SNAP_PAD_X = 72;
  const MIN_SNAP_PAD_Y = 56;
  for (let pass = 0; pass < 40; pass += 1) {
    let adjusted = false;
    for (let i = 0; i < n; i += 1) {
      for (let j = i + 1; j < n; j += 1) {
        const dx = tx[j] + w[j] / 2 - (tx[i] + w[i] / 2);
        const dy = ty[j] + h[j] / 2 - (ty[i] + h[i] / 2);
        const ox = (w[i] + w[j]) / 2 + MIN_SNAP_PAD_X - Math.abs(dx);
        const oy = (h[i] + h[j]) / 2 + MIN_SNAP_PAD_Y - Math.abs(dy);
        if (ox > 0 && oy > 0) {
          adjusted = true;
          if (ox <= oy * 1.15) {
            const step = Math.ceil(ox / SNAP_GRID) * SNAP_GRID;
            if (dx >= 0) tx[j] += step;
            else tx[i] += step;
          } else {
            const step = Math.ceil(oy / SNAP_GRID) * SNAP_GRID;
            if (dy >= 0) ty[j] += step;
            else ty[i] += step;
          }
        }
      }
    }
    if (!adjusted) break;
  }

  let minX = Infinity;
  let minY = Infinity;
  let maxX = -Infinity;
  let maxY = -Infinity;
  for (let i = 0; i < n; i += 1) {
    minX = Math.min(minX, tx[i]);
    minY = Math.min(minY, ty[i]);
    maxX = Math.max(maxX, tx[i] + w[i]);
    maxY = Math.max(maxY, ty[i] + h[i]);
  }
  for (let i = 0; i < n; i += 1) {
    coords.set(ordered[i], { x: tx[i] - minX, y: ty[i] - minY });
  }
  return { width: maxX - minX, height: maxY - minY, coords };
}

function layoutIsolatedBlock(isolated: string[], nodeMap: Map<string, ErdTableNode>): LayoutBlock {
  const coords = new Map<string, { x: number; y: number }>();
  if (!isolated.length) return { width: 0, height: 0, coords };

  const sorted = [...isolated].sort((a, b) =>
    (nodeMap.get(a)?.data.table || a).localeCompare(nodeMap.get(b)?.data.table || b),
  );
  const cols = Math.min(5, Math.max(1, Math.min(sorted.length, Math.ceil(Math.sqrt(sorted.length * 1.65)))));
  const COL_GAP = 72;
  const ROW_GAP = 56;
  const colHeights = new Array<number>(cols).fill(0);
  let maxX = 0;
  let maxY = 0;

  for (const id of sorted) {
    let bestCol = 0;
    for (let c = 1; c < cols; c += 1) {
      if (colHeights[c] < colHeights[bestCol]) bestCol = c;
    }
    const x = snap(bestCol * (CARD_WIDTH + COL_GAP));
    const y = snap(colHeights[bestCol]);
    coords.set(id, { x, y });
    const node = nodeMap.get(id);
    const cardH = node ? estimateCardHeight(node.data) : 200;
    colHeights[bestCol] = y + cardH + ROW_GAP;
    maxX = Math.max(maxX, x + CARD_WIDTH);
    maxY = Math.max(maxY, y + cardH);
  }

  return { width: maxX, height: maxY, coords };
}

/**
 * 2D hub-centric force-guided ERD auto-layout with connected component detection,
 * rectangular overlap prevention, and widescreen 2D landscape packing.
 */
export function computeAutoLayout(
  nodes: ErdTableNode[],
  edges: ErdRelationshipEdge[],
): Map<string, { x: number; y: number }> {
  const positions = new Map<string, { x: number; y: number }>();
  if (!nodes.length) return positions;

  // Group nodes by sourceId so multi-source schemas sit cleanly side-by-side
  const bySource = new Map<string, ErdTableNode[]>();
  for (const node of nodes) {
    const list = bySource.get(node.data.sourceId) || [];
    list.push(node);
    bySource.set(node.data.sourceId, list);
  }

  const nodeMap = new Map(nodes.map(n => [n.id, n]));
  let sourceOffsetX = 64;

  for (const [, sourceNodes] of bySource) {
    const sourceSet = new Set(sourceNodes.map(n => n.id));
    const sourceEdges = edges.filter(e => sourceSet.has(e.source) && sourceSet.has(e.target) && e.source !== e.target);

    const adj = new Map<string, Set<string>>(sourceNodes.map(n => [n.id, new Set()]));
    const directedOut = new Map<string, Set<string>>(sourceNodes.map(n => [n.id, new Set()]));

    for (const edge of sourceEdges) {
      adj.get(edge.source)?.add(edge.target);
      adj.get(edge.target)?.add(edge.source);
      // Parent (referenced PK table = edge.target) -> child (FK table = edge.source)
      directedOut.get(edge.target)?.add(edge.source);
    }

    const visited = new Set<string>();
    const connectedGroups: string[][] = [];
    const isolated: string[] = [];

    for (const node of sourceNodes) {
      if (visited.has(node.id)) continue;
      if ((adj.get(node.id)?.size ?? 0) === 0) {
        visited.add(node.id);
        isolated.push(node.id);
        continue;
      }
      const group: string[] = [];
      const queue = [node.id];
      visited.add(node.id);
      while (queue.length) {
        const cur = queue.shift()!;
        group.push(cur);
        for (const nxt of adj.get(cur) || []) {
          if (!visited.has(nxt)) {
            visited.add(nxt);
            queue.push(nxt);
          }
        }
      }
      connectedGroups.push(group);
    }

    connectedGroups.sort((a, b) => b.length - a.length);

    // Lay out each connected component independently in 2D, plus isolated block
    const blocks: LayoutBlock[] = connectedGroups.map(group =>
      layoutConnectedComponent(group, nodeMap, adj, directedOut),
    );
    if (isolated.length > 0) {
      blocks.push(layoutIsolatedBlock(isolated, nodeMap));
    }

    // Pack blocks onto 2D landscape shelves targeting ~1.6:1 overall aspect ratio
    const BLOCK_GAP_X = 160;
    const BLOCK_GAP_Y = 144;
    const totalArea = blocks.reduce(
      (sum, b) => sum + (b.width + BLOCK_GAP_X) * (b.height + BLOCK_GAP_Y),
      0,
    );
    const maxBlockW = Math.max(CARD_WIDTH, ...blocks.map(b => b.width));
    const targetShelfWidth = Math.max(maxBlockW, Math.sqrt(totalArea * 1.65));

    let shelfX = 0;
    let shelfY = 64;
    let shelfHeight = 0;
    let sourceMaxX = sourceOffsetX + CARD_WIDTH;

    for (const block of blocks) {
      if (shelfX > 0 && shelfX + block.width > targetShelfWidth) {
        shelfX = 0;
        shelfY = snap(shelfY + shelfHeight + BLOCK_GAP_Y);
        shelfHeight = 0;
      }
      const baseX = snap(sourceOffsetX + shelfX);
      const baseY = shelfY;
      block.coords.forEach((p, id) => {
        positions.set(id, { x: baseX + p.x, y: baseY + p.y });
      });
      sourceMaxX = Math.max(sourceMaxX, baseX + block.width);
      shelfX = snap(shelfX + block.width + BLOCK_GAP_X);
      shelfHeight = Math.max(shelfHeight, block.height);
    }

    sourceOffsetX = snap(sourceMaxX + 256);
  }

  return positions;
}

export function buildErdGraph(sources: ErdSources, sourceMode: string): ErdGraph {
  const selected =
    sourceMode === 'all'
      ? Object.entries(sources)
      : sources[sourceMode]
        ? [[sourceMode, sources[sourceMode]] as const]
        : [];
  const showSourceBadge = selected.length > 1;
  const nodes: ErdTableNode[] = [];
  const edges: ErdRelationshipEdge[] = [];
  let skippedRelationships = 0;

  for (const [sourceId, source] of selected) {
    const names = Object.keys(source.tables || {});
    const relationships = (source.relationships || []).filter(relationship => {
      const valid =
        names.includes(relationship.from_table) &&
        names.includes(relationship.to_table) &&
        relationship.from_columns?.length &&
        relationship.to_columns?.length &&
        relationship.from_columns.length === relationship.to_columns.length &&
        relationship.from_columns.every(col => col in (source.tables[relationship.from_table]?.columns || {})) &&
        relationship.to_columns.every(col => col in (source.tables[relationship.to_table]?.columns || {}));
      if (!valid) skippedRelationships += 1;
      return valid;
    });

    const identities = new Map(names.map(name => [name, tableIdentity(sourceId, source, name)]));
    const foreignKeys = new Map(names.map(name => [name, new Set<string>()]));
    const relCounts = new Map(names.map(name => [name, 0]));

    relationships.forEach(rel => {
      rel.from_columns.forEach(col => foreignKeys.get(rel.from_table)?.add(col));
      relCounts.set(rel.from_table, (relCounts.get(rel.from_table) || 0) + 1);
      if (rel.to_table !== rel.from_table) {
        relCounts.set(rel.to_table, (relCounts.get(rel.to_table) || 0) + 1);
      }
    });

    const pkMap = new Map<string, string[]>();
    for (const name of names) {
      const identity = identities.get(name)!;
      const tableMeta = source.tables[name];
      const columns = tableMeta?.columns || {};
      const columnOrder = Object.keys(columns);
      const primaryKeys = columnOrder.filter(c => Boolean(columns[c]?.primary_key));
      pkMap.set(name, primaryKeys);

      nodes.push({
        id: identity.id,
        type: 'erdTable',
        position: { x: 0, y: 0 },
        data: {
          sourceId,
          dialect: source.dialect || 'sql',
          database: identity.database,
          schema: identity.schema,
          table: identity.table,
          fullTableName: name,
          description: tableMeta?.description,
          columns,
          columnOrder,
          primaryKeys,
          foreignKeys: [...(foreignKeys.get(name) || [])],
          uniqueConstraintCount: (tableMeta?.unique_constraints || []).length,
          relationshipCount: relCounts.get(name) || 0,
          showSourceBadge,
          headerTheme: headerThemeForTable(identity.id),
        },
      });
    }

    relationships.forEach((rel, index) => {
      const from = identities.get(rel.from_table)!;
      const to = identities.get(rel.to_table)!;
      const status = normalizeVerificationStatus(rel.verification_status);
      const cardinality = deriveVerifiedCardinality(rel, source.tables[rel.from_table], pkMap.get(rel.from_table) || []);
      const firstFromCol = rel.from_columns[0];
      const firstToCol = rel.to_columns[0];

      edges.push({
        id: `${idPart(sourceId)}:${index}:${from.id}:${idPart(firstFromCol)}:${to.id}:${idPart(firstToCol)}`,
        source: from.id,
        target: to.id,
        sourceHandle: colHandleId(firstFromCol, 'src'),
        targetHandle: colHandleId(firstToCol, 'tgt'),
        type: 'erdEdge',
        data: {
          ...rel,
          sourceId,
          database: source.label || sourceId,
          dialect: source.dialect || 'sql',
          fromNodeId: from.id,
          toNodeId: to.id,
          cardinality,
          verificationStatus: status,
          relationshipType: status === 'verified' ? 'Foreign Key' : 'Inferred Relationship',
        },
      });
    });
  }

  const autoPositions = computeAutoLayout(nodes, edges);
  for (const node of nodes) {
    node.position = autoPositions.get(node.id) || { x: 60, y: 60 };
  }

  // Count connected components & isolated tables for workspace overview stats
  const adj = new Map<string, Set<string>>(nodes.map(n => [n.id, new Set()]));
  for (const e of edges) {
    if (e.source !== e.target) {
      adj.get(e.source)?.add(e.target);
      adj.get(e.target)?.add(e.source);
    }
  }
  const seen = new Set<string>();
  let componentCount = 0;
  let isolatedCount = 0;
  for (const n of nodes) {
    if (seen.has(n.id)) continue;
    if ((adj.get(n.id)?.size ?? 0) === 0) {
      seen.add(n.id);
      isolatedCount += 1;
      continue;
    }
    componentCount += 1;
    const q = [n.id];
    seen.add(n.id);
    while (q.length) {
      const c = q.shift()!;
      for (const nxt of adj.get(c) || []) {
        if (!seen.has(nxt)) {
          seen.add(nxt);
          q.push(nxt);
        }
      }
    }
  }

  return { nodes, edges, skippedRelationships, componentCount, isolatedCount };
}

/**
 * Dynamically bind edge handles to the closest horizontal side of the visible source/target
 * columns (or header handles when collapsed/truncated), and annotate parallel edges between
 * the same table pair so routes and cardinality badges stay clearly separated.
 */
export function resolveEdgeHandlesForNodes(
  edges: ErdRelationshipEdge[],
  nodeMap: Map<string, ErdTableNode>,
): ErdRelationshipEdge[] {
  const pairTotals = new Map<string, number>();
  const pairSeen = new Map<string, number>();
  for (const edge of edges) {
    const pairKey = edge.source < edge.target ? `${edge.source}||${edge.target}` : `${edge.target}||${edge.source}`;
    pairTotals.set(pairKey, (pairTotals.get(pairKey) || 0) + 1);
  }

  return edges.map(edge => {
    const srcNode = nodeMap.get(edge.source);
    const tgtNode = nodeMap.get(edge.target);
    const srcCols = srcNode ? new Set(visibleColumnsForNode(srcNode.data)) : new Set<string>();
    const tgtCols = tgtNode ? new Set(visibleColumnsForNode(tgtNode.data)) : new Set<string>();
    const fromCol = edge.data?.from_columns?.[0];
    const toCol = edge.data?.to_columns?.[0];

    const srcX = srcNode?.position.x ?? 0;
    const tgtX = tgtNode?.position.x ?? CARD_WIDTH + 100;
    const dx = tgtX - srcX;

    // Pick closest horizontal connection sides so edges flow cleanly in 2D without wrapping backward
    let srcSide: 'left' | 'right' = 'right';
    let tgtSide: 'left' | 'right' = 'left';
    if (edge.source === edge.target) {
      srcSide = 'right';
      tgtSide = 'right';
    } else if (dx < -CARD_WIDTH * 0.55) {
      // Target sits cleanly to the LEFT of source
      srcSide = 'left';
      tgtSide = 'right';
    } else if (Math.abs(dx) <= CARD_WIDTH * 0.55) {
      // Vertically stacked in roughly the same X band: connect cleanly along the right channel
      srcSide = 'right';
      tgtSide = 'right';
    }

    const sourceHandle =
      fromCol && srcCols.has(fromCol)
        ? colHandleId(fromCol, 'src', srcSide)
        : srcSide === 'left'
          ? HEADER_SOURCE_LEFT_HANDLE
          : HEADER_SOURCE_HANDLE;
    const targetHandle =
      toCol && tgtCols.has(toCol)
        ? colHandleId(toCol, 'tgt', tgtSide)
        : tgtSide === 'right'
          ? HEADER_TARGET_RIGHT_HANDLE
          : HEADER_TARGET_HANDLE;

    const pairKey = edge.source < edge.target ? `${edge.source}||${edge.target}` : `${edge.target}||${edge.source}`;
    const parallelCount = pairTotals.get(pairKey) || 1;
    const parallelIndex = pairSeen.get(pairKey) || 0;
    pairSeen.set(pairKey, parallelIndex + 1);

    if (
      edge.sourceHandle === sourceHandle &&
      edge.targetHandle === targetHandle &&
      edge.data?.parallelIndex === parallelIndex &&
      edge.data?.parallelCount === parallelCount
    ) {
      return edge;
    }
    return {
      ...edge,
      sourceHandle,
      targetHandle,
      data: edge.data ? { ...edge.data, parallelIndex, parallelCount } : edge.data,
    };
  });
}
