import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import {
  Background,
  BackgroundVariant,
  MarkerType,
  MiniMap,
  ReactFlow,
  useNodesInitialized,
  useReactFlow,
  type NodeChangeset,
  type ReactFlowInstance,
  type Viewport,
} from '@xyflow/react';
import {
  ArrowLeft,
  Focus,
  GitBranch,
  LayoutGrid,
  Maximize2,
  Minimize2,
  Minus,
  Network,
  PanelLeftOpen,
  PanelRightOpen,
  Plus,
  RotateCcw,
  Scan,
  Search,
  X,
} from 'lucide-react';
import '@xyflow/react/dist/style.css';
import { api } from '../lib/api';
import { useTheme } from '../lib/theme';
import {
  buildErdGraph,
  CARD_WIDTH,
  computeAutoLayout,
  resolveEdgeHandlesForNodes,
  type ErdRelationshipEdge,
  type ErdSources,
  type ErdTableNode,
  type ErdViewMode,
} from './erd/erdGraph';
import ErdLeftExplorer from './erd/ErdLeftExplorer';
import ErdRelationshipEdgeView from './erd/ErdRelationshipEdge';
import ErdRightInspector from './erd/ErdRightInspector';
import ErdTableNodeView from './erd/ErdTableNode';

export { buildErdGraph as buildGraph };

const nodeTypes = { erdTable: ErdTableNodeView };
const edgeTypes = { erdEdge: ErdRelationshipEdgeView };
const CURRENT_LAYOUT_VERSION = 2;

function ToolbarButton({
  title,
  onClick,
  active = false,
  disabled = false,
  children,
}: {
  title: string;
  onClick: () => void;
  active?: boolean;
  disabled?: boolean;
  children: React.ReactNode;
}) {
  return (
    <button
      type="button"
      title={title}
      aria-label={title}
      disabled={disabled}
      onClick={onClick}
      className={`inline-flex items-center gap-1.5 rounded-lg border px-2 py-1.5 text-xs font-medium transition-colors disabled:cursor-not-allowed disabled:opacity-40 ${
        active
          ? 'border-[#55BFA3]/60 bg-[#0D9B78]/15 text-[#0D9B78] dark:border-[#55BFA3]/50 dark:bg-[#55BFA3]/15 dark:text-[#55BFA3]'
          : 'border-[#CBD6D1] bg-white text-[#3B4D48] hover:bg-[#F1F5F3] hover:text-[#172421] dark:border-[#292F30] dark:bg-[#101213] dark:text-[#C8CFD1] dark:hover:border-[#363E40] dark:hover:bg-[#1B1F20] dark:hover:text-[#F2F4F5]'
      }`}
    >
      {children}
    </button>
  );
}

function AutoFit({
  revision,
  nodeCount,
  skipOnceRef,
}: {
  revision: number;
  nodeCount: number;
  skipOnceRef: React.MutableRefObject<boolean>;
}) {
  const initialized = useNodesInitialized();
  const flow = useReactFlow<ErdTableNode, ErdRelationshipEdge>();
  const fitted = useRef(-1);
  useEffect(() => {
    if (!nodeCount || !initialized || fitted.current === revision) return;
    fitted.current = revision;
    if (skipOnceRef.current) {
      skipOnceRef.current = false;
      return;
    }
    const raf = window.requestAnimationFrame(() => {
      void flow.fitView({ padding: 0.12, duration: 240 });
    });
    return () => window.cancelAnimationFrame(raf);
  }, [flow, initialized, nodeCount, revision, skipOnceRef]);
  return null;
}

export default function PlainView({
  sources,
  sourceScopeKey,
  onClose,
}: {
  sources: ErdSources;
  sourceScopeKey?: string;
  onClose: () => void;
}) {
  const { theme } = useTheme();
  const isDark = theme === 'dark';
  const workspaceRef = useRef<HTMLDivElement>(null);
  const flowRef = useRef<ReactFlowInstance<ErdTableNode, ErdRelationshipEdge> | null>(null);
  const savedPositionsRef = useRef(new Map<string, { x: number; y: number }>());
  const skipNextAutoFitRef = useRef(false);
  const saveTimerRef = useRef<number | null>(null);
  const layoutLoadedRef = useRef(false);

  const initialSourceScope = useMemo(() => {
    if (sourceScopeKey && sourceScopeKey !== 'all') return sourceScopeKey;
    const keys = Object.keys(sources || {});
    return keys.length === 1 ? keys[0] : 'all';
  }, [sourceScopeKey, sources]);

  const [sourceMode, setSourceMode] = useState<string>(initialSourceScope);
  useEffect(() => {
    setSourceMode(initialSourceScope);
  }, [initialSourceScope]);
  const [viewMode, setViewMode] = useState<ErdViewMode>('relationships');
  const [nodes, setNodes] = useState<ErdTableNode[]>([]);
  const nodesRef = useRef<ErdTableNode[]>([]);
  nodesRef.current = nodes;
  const [layoutRevision, setLayoutRevision] = useState(0);
  const [selectedTableId, setSelectedTableId] = useState<string | null>(null);
  const [selectedEdgeId, setSelectedEdgeId] = useState<string | null>(null);
  const [highlightedColumn, setHighlightedColumn] = useState<{ tableId: string; column: string } | null>(null);
  const [focusDepth, setFocusDepth] = useState(1);
  const [hiddenIds, setHiddenIds] = useState<Set<string>>(() => new Set());
  const [collapsedIds, setCollapsedIds] = useState<Set<string>>(() => new Set());
  const [leftOpen, setLeftOpen] = useState(true);
  const [rightOpen, setRightOpen] = useState(true);
  const [searchQuery, setSearchQuery] = useState('');
  const [isNativeFullscreen, setIsNativeFullscreen] = useState(false);
  const [zoom, setZoom] = useState(100);
  const [viewportState, setViewportState] = useState<Viewport | null>(null);

  const graph = useMemo(() => buildErdGraph(sources, sourceMode), [sources, sourceMode]);

  // Persist user-scoped workspace layout (positions, viewport, panels, viewMode, visibility) with 600ms debounce.
  const scheduleLayoutSave = useCallback(
    (overrides?: {
      positions?: Map<string, { x: number; y: number }>;
      viewport?: Viewport | null;
      leftOpen?: boolean;
      rightOpen?: boolean;
      viewMode?: ErdViewMode;
      hiddenIds?: Set<string>;
      collapsedIds?: Set<string>;
    }) => {
      if (!layoutLoadedRef.current || typeof window === 'undefined') return;
      if (saveTimerRef.current !== null) window.clearTimeout(saveTimerRef.current);
      saveTimerRef.current = window.setTimeout(() => {
        const posMap = overrides?.positions ?? savedPositionsRef.current;
        const posObj: Record<string, { x: number; y: number }> = {};
        posMap.forEach((v, k) => {
          posObj[k] = { x: Math.round(v.x * 100) / 100, y: Math.round(v.y * 100) / 100 };
        });
        const vp = overrides?.viewport !== undefined ? overrides.viewport : viewportState;
        void api
          .saveSchemaLayout({
            scope_key: sourceMode,
            layout_version: CURRENT_LAYOUT_VERSION,
            positions: posObj,
            viewport: vp ? { x: vp.x, y: vp.y, zoom: vp.zoom } : null,
            left_open: overrides?.leftOpen ?? leftOpen,
            right_open: overrides?.rightOpen ?? rightOpen,
            view_mode: overrides?.viewMode ?? viewMode,
            hidden_ids: [...(overrides?.hiddenIds ?? hiddenIds)],
            collapsed_ids: [...(overrides?.collapsedIds ?? collapsedIds)],
          })
          .catch(() => undefined);
      }, 600);
    },
    [sourceMode, viewportState, leftOpen, rightOpen, viewMode, hiddenIds, collapsedIds],
  );

  // Build graph nodes and hydrate persisted per-user layout when datasource scope changes.
  useEffect(() => {
    let active = true;
    layoutLoadedRef.current = false;
    savedPositionsRef.current = new Map();

    // Immediately render auto-laid-out graph while loading persisted positions
    setNodes(graph.nodes);
    setSelectedTableId(null);
    setSelectedEdgeId(null);
    setHighlightedColumn(null);
    setFocusDepth(1);
    setLayoutRevision(r => r + 1);

    if (typeof window !== 'undefined') {
      void api
        .schemaLayout(sourceMode)
        .then(saved => {
          if (!active || !saved) return;
          const isCurrentLayout = (saved.layout_version ?? 1) >= CURRENT_LAYOUT_VERSION;
          const persistedPos = isCurrentLayout ? saved.positions || {} : {};
          const nextMap = new Map<string, { x: number; y: number }>();
          let matchedAny = false;
          for (const node of graph.nodes) {
            const p = persistedPos[node.id];
            if (p && typeof p.x === 'number' && typeof p.y === 'number') {
              nextMap.set(node.id, { x: p.x, y: p.y });
              matchedAny = true;
            }
          }
          savedPositionsRef.current = nextMap;
          if (matchedAny) {
            setNodes(
              graph.nodes.map(n => (nextMap.has(n.id) ? { ...n, position: nextMap.get(n.id)! } : n)),
            );
          }
          if (typeof saved.left_open === 'boolean') setLeftOpen(saved.left_open);
          if (typeof saved.right_open === 'boolean') setRightOpen(saved.right_open);
          if (saved.view_mode) setViewMode(saved.view_mode);
          if (Array.isArray(saved.hidden_ids)) setHiddenIds(new Set(saved.hidden_ids));
          if (Array.isArray(saved.collapsed_ids)) setCollapsedIds(new Set(saved.collapsed_ids));
          if (isCurrentLayout && saved.viewport && flowRef.current) {
            skipNextAutoFitRef.current = true;
            void flowRef.current.setViewport(saved.viewport, { duration: 0 });
            setViewportState(saved.viewport);
            setZoom(Math.round(saved.viewport.zoom * 100));
          }
          layoutLoadedRef.current = true;
        })
        .catch(() => {
          layoutLoadedRef.current = true;
        });
    }

    return () => {
      active = false;
      if (saveTimerRef.current !== null) window.clearTimeout(saveTimerRef.current);
    };
  }, [graph, sourceMode]);

  useEffect(() => {
    const onFsChange = () => {
      if (document.fullscreenElement !== workspaceRef.current) setIsNativeFullscreen(false);
    };
    document.addEventListener('fullscreenchange', onFsChange);
    return () => document.removeEventListener('fullscreenchange', onFsChange);
  }, []);

  // Multi-hop Focus neighborhood calculation (supports expanding connected tables in Focus View)
  const focusNeighborhood = useMemo(() => {
    const result = new Set<string>();
    if (!selectedTableId) return result;
    result.add(selectedTableId);
    let frontier = new Set<string>([selectedTableId]);
    for (let hop = 0; hop < focusDepth; hop += 1) {
      const nextFrontier = new Set<string>();
      for (const edge of graph.edges) {
        if (frontier.has(edge.source) && !result.has(edge.target)) {
          result.add(edge.target);
          nextFrontier.add(edge.target);
        }
        if (frontier.has(edge.target) && !result.has(edge.source)) {
          result.add(edge.source);
          nextFrontier.add(edge.source);
        }
      }
      frontier = nextFrontier;
      if (!frontier.size) break;
    }
    return result;
  }, [graph.edges, selectedTableId, focusDepth]);

  const handleToggleCollapse = useCallback(
    (nodeId: string) => {
      setCollapsedIds(prev => {
        const next = new Set(prev);
        if (next.has(nodeId)) next.delete(nodeId);
        else next.add(nodeId);
        scheduleLayoutSave({ collapsedIds: next });
        return next;
      });
    },
    [scheduleLayoutSave],
  );

  const selectTable = useCallback((id: string, { center = true }: { center?: boolean } = {}) => {
    setHiddenIds(prev => {
      if (!prev.has(id)) return prev;
      const next = new Set(prev);
      next.delete(id);
      return next;
    });
    setSelectedTableId(id);
    setSelectedEdgeId(null);
    setHighlightedColumn(null);
    setFocusDepth(1);
    setRightOpen(true);
    if (center) {
      const node = flowRef.current?.getNode(id);
      if (node) {
        void flowRef.current?.setCenter(node.position.x + CARD_WIDTH / 2, node.position.y + 120, {
          zoom: Math.max(flowRef.current.getZoom(), 0.85),
          duration: 240,
        });
      }
    }
  }, []);

  const handleSelectColumn = useCallback(
    (tableId: string, columnName: string) => {
      setHiddenIds(prev => {
        if (!prev.has(tableId)) return prev;
        const next = new Set(prev);
        next.delete(tableId);
        return next;
      });
      setSelectedTableId(tableId);
      setHighlightedColumn({ tableId, column: columnName });
      setRightOpen(true);
      // Highlight matching relationship if this column participates in a verified FK
      const rel = graph.edges.find(
        e =>
          (e.source === tableId && e.data?.from_columns.includes(columnName)) ||
          (e.target === tableId && e.data?.to_columns.includes(columnName)),
      );
      setSelectedEdgeId(rel ? rel.id : null);
      const node = flowRef.current?.getNode(tableId);
      if (node) {
        void flowRef.current?.setCenter(node.position.x + CARD_WIDTH / 2, node.position.y + 120, {
          zoom: Math.max(flowRef.current.getZoom(), 0.85),
          duration: 240,
        });
      }
    },
    [graph.edges],
  );

  const handleSelectEdge = useCallback((edgeId: string) => {
    setSelectedEdgeId(edgeId);
    setSelectedTableId(null);
    setHighlightedColumn(null);
    setRightOpen(true);
  }, []);

  const handleFocusTable = useCallback(
    (tableId: string) => {
      setSelectedTableId(tableId);
      setSelectedEdgeId(null);
      setViewMode('focus');
      setFocusDepth(1);
      scheduleLayoutSave({ viewMode: 'focus' });
      const node = flowRef.current?.getNode(tableId);
      if (node) {
        void flowRef.current?.setCenter(node.position.x + CARD_WIDTH / 2, node.position.y + 120, {
          zoom: Math.max(flowRef.current.getZoom(), 0.85),
          duration: 250,
        });
      }
    },
    [scheduleLayoutSave],
  );

  const selectedEdgeObj = useMemo(
    () => (selectedEdgeId ? graph.edges.find(e => e.id === selectedEdgeId) || null : null),
    [graph.edges, selectedEdgeId],
  );

  const selectedTableObj = useMemo(
    () => (selectedTableId ? nodes.find(n => n.id === selectedTableId) || null : null),
    [nodes, selectedTableId],
  );

  const visibleNodes = useMemo(() => {
    const q = searchQuery.trim().toLowerCase();
    return nodes
      .filter(node => {
        if (hiddenIds.has(node.id)) return false;
        if (!q) return true;
        return (
          node.data.table.toLowerCase().includes(q) ||
          node.data.schema.toLowerCase().includes(q) ||
          node.data.database.toLowerCase().includes(q) ||
          node.data.columnOrder.some(c => c.toLowerCase().includes(q))
        );
      })
      .map(node => {
        const isSelected = node.id === selectedTableId;
        const isEdgeEndpoint = Boolean(
          selectedEdgeObj && (selectedEdgeObj.source === node.id || selectedEdgeObj.target === node.id),
        );
        const inFocus = viewMode === 'focus' && selectedTableId ? focusNeighborhood.has(node.id) : true;
        const isNeighborHighlight =
          (viewMode === 'focus' && Boolean(selectedTableId) && inFocus && !isSelected) || isEdgeEndpoint;
        return {
          ...node,
          data: {
            ...node.data,
            compact: viewMode === 'overview',
            collapsed: collapsedIds.has(node.id),
            selected: isSelected,
            highlighted: isNeighborHighlight,
            dimmed: viewMode === 'focus' && Boolean(selectedTableId) && !inFocus,
            highlightedColumn: highlightedColumn?.tableId === node.id ? highlightedColumn.column : null,
            onToggleCollapse: handleToggleCollapse,
            onSelectColumn: handleSelectColumn,
          },
        };
      });
  }, [
    nodes,
    hiddenIds,
    searchQuery,
    selectedTableId,
    selectedEdgeObj,
    viewMode,
    focusNeighborhood,
    collapsedIds,
    highlightedColumn,
    handleToggleCollapse,
    handleSelectColumn,
  ]);

  const visibleNodeMap = useMemo(() => new Map(visibleNodes.map(n => [n.id, n])), [visibleNodes]);

  const visibleEdges = useMemo(() => {
    const filtered = graph.edges.filter(e => visibleNodeMap.has(e.source) && visibleNodeMap.has(e.target));
    const handleBound = resolveEdgeHandlesForNodes(filtered, visibleNodeMap);
    return handleBound.map(edge => {
      const isSelected = edge.id === selectedEdgeId;
      const touchesSelectedTable = Boolean(
        selectedTableId && (edge.source === selectedTableId || edge.target === selectedTableId),
      );
      const insideFocus =
        viewMode === 'focus' && selectedTableId
          ? focusNeighborhood.has(edge.source) && focusNeighborhood.has(edge.target)
          : true;
      const isDimmed = viewMode === 'focus' && Boolean(selectedTableId) && !insideFocus;
      const isVerified = edge.data?.verificationStatus === 'verified';
      return {
        ...edge,
        selected: isSelected,
        markerEnd: {
          type: MarkerType.ArrowClosed,
          width: 14,
          height: 14,
          color: isSelected ? '#55BFA3' : touchesSelectedTable ? '#55BFA3' : isVerified ? '#55BFA3' : '#A97928',
        },
        data: edge.data
          ? {
              ...edge.data,
              selected: isSelected,
              highlighted: touchesSelectedTable,
              dimmed: isDimmed,
            }
          : undefined,
      };
    });
  }, [graph.edges, visibleNodeMap, selectedEdgeId, selectedTableId, viewMode, focusNeighborhood]);

  const onNodesChange = useCallback((changes: NodeChangeset<ErdTableNode>) => {
    setNodes(current => changes.applyTo(current));
  }, []);

  const handleNodeDragStop = useCallback(
    (_: unknown, draggedNode: ErdTableNode) => {
      const nextMap = new Map<string, { x: number; y: number }>();
      for (const n of nodesRef.current) {
        nextMap.set(n.id, n.id === draggedNode.id ? draggedNode.position : n.position);
      }
      savedPositionsRef.current = nextMap;
      scheduleLayoutSave({ positions: nextMap });
    },
    [scheduleLayoutSave],
  );

  const handleAutoLayout = useCallback(() => {
    const activeSet = new Set(visibleNodes.map(n => n.id));
    const activeEdges = graph.edges.filter(e => activeSet.has(e.source) && activeSet.has(e.target));
    const freshPositions = computeAutoLayout(visibleNodes, activeEdges);
    const nextMap = new Map(savedPositionsRef.current);
    freshPositions.forEach((pos, id) => nextMap.set(id, pos));
    savedPositionsRef.current = nextMap;
    setNodes(current =>
      current.map(n => {
        const pos = freshPositions.get(n.id);
        return pos ? { ...n, position: pos } : n;
      }),
    );
    skipNextAutoFitRef.current = false;
    setLayoutRevision(r => r + 1);
    scheduleLayoutSave({ positions: nextMap });
  }, [visibleNodes, graph.edges, scheduleLayoutSave]);

  const handleResetView = useCallback(() => {
    savedPositionsRef.current = new Map();
    setHiddenIds(new Set());
    setCollapsedIds(new Set());
    setSearchQuery('');
    setSelectedTableId(null);
    setSelectedEdgeId(null);
    setHighlightedColumn(null);
    setViewMode('relationships');
    setFocusDepth(1);
    setNodes(graph.nodes);
    setLayoutRevision(r => r + 1);
    scheduleLayoutSave({
      positions: new Map(),
      hiddenIds: new Set(),
      collapsedIds: new Set(),
      viewMode: 'relationships',
    });
  }, [graph.nodes, scheduleLayoutSave]);

  const toggleVisibility = useCallback(
    (id: string) => {
      setHiddenIds(current => {
        const next = new Set(current);
        if (next.has(id)) next.delete(id);
        else next.add(id);
        scheduleLayoutSave({ hiddenIds: next });
        return next;
      });
    },
    [scheduleLayoutSave],
  );

  useEffect(() => {
    if (typeof document === 'undefined') return;
    const prevBodyOverflow = document.body.style.overflow;
    const prevHtmlOverflow = document.documentElement.style.overflow;
    document.body.style.overflow = 'hidden';
    document.documentElement.style.overflow = 'hidden';
    return () => {
      document.body.style.overflow = prevBodyOverflow;
      document.documentElement.style.overflow = prevHtmlOverflow;
    };
  }, []);

  const toggleNativeFullscreen = async () => {
    if (isNativeFullscreen) {
      if (document.fullscreenElement) await document.exitFullscreen().catch(() => undefined);
      setIsNativeFullscreen(false);
      return;
    }
    setIsNativeFullscreen(true);
    await workspaceRef.current?.requestFullscreen?.().catch(() => undefined);
  };

  const workspace = (
    <div
      ref={workspaceRef}
      data-testid="erd-plain-view-workspace"
      style={{ backgroundColor: isDark ? '#0B0D0E' : '#F7F9F8' }}
      className="fixed inset-0 z-[100] isolate flex h-screen w-screen flex-col overflow-hidden bg-[#F7F9F8] text-[#172421] dark:bg-[#0B0D0E] dark:text-[#F2F4F5]"
    >
      {/* Compact Top Navigation Toolbar */}
      <header className="flex flex-wrap items-center gap-2 border-b border-[#E1E8E5] bg-white px-3 py-2 dark:border-[#1B1F20] dark:bg-[#101213]">
        <ToolbarButton title="Back to Schema Explorer" onClick={onClose}>
          <ArrowLeft size={13} />
          <span>Back</span>
        </ToolbarButton>

        <div className="flex items-center gap-1.5 border-r border-[#E1E8E5] pr-2.5 dark:border-[#1B1F20]">
          <span className="flex h-6 w-6 items-center justify-center rounded-md bg-[#0A8265] text-white">
            <GitBranch size={13} />
          </span>
          <span className="font-display text-xs font-bold tracking-tight text-[#172421] dark:text-[#F2F4F5]">
            Atlas
          </span>
          <span className="text-[11px] text-[#899791]">/</span>
          <span className="text-xs font-semibold text-[#0D9B78] dark:text-[#55BFA3]">Plain View</span>
        </div>

        {/* Functional View Switcher */}
        <div
          role="tablist"
          aria-label="Schema View Mode"
          className="flex rounded-lg border border-[#E1E8E5] bg-[#F1F5F3] p-0.5 dark:border-[#1B1F20] dark:bg-[#0B0D0E]"
        >
          {(
            [
              ['relationships', 'Relationship View'],
              ['focus', 'Focus View'],
              ['overview', 'Overview View'],
            ] as const
          ).map(([mode, label]) => (
            <button
              key={mode}
              type="button"
              role="tab"
              aria-selected={viewMode === mode}
              onClick={() => {
                setViewMode(mode);
                scheduleLayoutSave({ viewMode: mode });
              }}
              className={`rounded-md px-2.5 py-1 text-[11px] font-semibold transition-colors ${
                viewMode === mode
                  ? 'bg-white text-[#0A8265] shadow-xs dark:bg-[#1B1F20] dark:text-[#55BFA3]'
                  : 'text-[#687873] hover:text-[#172421] dark:text-[#737B7E] dark:hover:text-[#F2F4F5]'
              }`}
            >
              {label}
            </button>
          ))}
        </div>

        {/* Datasource Selector */}
        <select
          aria-label="Datasource"
          data-testid="erd-datasource-select"
          value={sourceMode}
          onChange={e => setSourceMode(e.target.value)}
          className="rounded-lg border border-[#CBD6D1] bg-white px-2.5 py-1.5 text-xs font-medium text-[#172421] focus:border-[#55BFA3] focus:outline-none dark:border-[#292F30] dark:bg-[#101213] dark:text-[#F2F4F5]"
        >
          <option value="all">All Sources ({Object.keys(sources).length})</option>
          {Object.entries(sources).map(([id, source]) => (
            <option key={id} value={id}>
              {source.label || id}
            </option>
          ))}
        </select>

        {/* Global Search */}
        <div className="relative min-w-[160px] max-w-xs flex-1">
          <Search
            size={13}
            className="pointer-events-none absolute left-2.5 top-1/2 -translate-y-1/2 text-[#899791] dark:text-[#737B7E]"
          />
          <input
            type="text"
            value={searchQuery}
            onChange={e => setSearchQuery(e.target.value)}
            placeholder="Search tables or columns..."
            aria-label="Search tables or columns"
            className="w-full rounded-lg border border-[#CBD6D1] bg-white py-1.5 pl-8 pr-7 text-xs text-[#172421] placeholder:text-[#899791] focus:border-[#55BFA3] focus:outline-none dark:border-[#292F30] dark:bg-[#101213] dark:text-[#F2F4F5] dark:placeholder:text-[#737B7E]"
          />
          {searchQuery && (
            <button
              type="button"
              onClick={() => setSearchQuery('')}
              aria-label="Clear global search"
              className="absolute right-2 top-1/2 -translate-y-1/2 text-[#899791] hover:text-[#172421] dark:hover:text-[#F2F4F5]"
            >
              <X size={12} />
            </button>
          )}
        </div>

        {/* Graph Controls */}
        <div className="ml-auto flex flex-wrap items-center gap-1">
          <ToolbarButton title="Auto Layout visible tables" onClick={handleAutoLayout}>
            <LayoutGrid size={13} />
            <span className="hidden sm:inline">Auto Layout</span>
          </ToolbarButton>

          <div className="mx-0.5 flex items-center gap-0.5 rounded-lg border border-[#CBD6D1] bg-white px-1 py-0.5 dark:border-[#292F30] dark:bg-[#101213]">
            <button
              type="button"
              title="Zoom out"
              aria-label="Zoom out"
              onClick={() => void flowRef.current?.zoomOut({ duration: 150 })}
              className="rounded p-1 text-[#687873] hover:bg-[#F1F5F3] dark:text-[#C8CFD1] dark:hover:bg-[#1B1F20]"
            >
              <Minus size={12} />
            </button>
            <span className="min-w-10 text-center font-mono text-[11px] font-semibold tabular-nums text-[#3B4D48] dark:text-[#C8CFD1]">
              {zoom}%
            </span>
            <button
              type="button"
              title="Zoom in"
              aria-label="Zoom in"
              onClick={() => void flowRef.current?.zoomIn({ duration: 150 })}
              className="rounded p-1 text-[#687873] hover:bg-[#F1F5F3] dark:text-[#C8CFD1] dark:hover:bg-[#1B1F20]"
            >
              <Plus size={12} />
            </button>
          </div>

          <ToolbarButton
            title="Fit to screen"
            onClick={() => void flowRef.current?.fitView({ padding: 0.16, duration: 220 })}
          >
            <Scan size={13} />
          </ToolbarButton>

          <ToolbarButton title="Reset view & layout" onClick={handleResetView}>
            <RotateCcw size={13} />
          </ToolbarButton>

          <ToolbarButton
            title={isNativeFullscreen ? 'Exit fullscreen' : 'Toggle fullscreen'}
            onClick={() => void toggleNativeFullscreen()}
          >
            {isNativeFullscreen ? <Minimize2 size={13} /> : <Maximize2 size={13} />}
          </ToolbarButton>

          <ToolbarButton
            title={rightOpen ? 'Hide inspector' : 'Show inspector'}
            active={rightOpen}
            onClick={() => {
              setRightOpen(v => {
                scheduleLayoutSave({ rightOpen: !v });
                return !v;
              });
            }}
          >
            <PanelRightOpen size={13} />
          </ToolbarButton>
        </div>
      </header>

      {/* Main 3-Pane Workspace */}
      <div className="relative flex min-h-0 flex-1">
        {leftOpen ? (
          <ErdLeftExplorer
            nodes={nodes}
            selectedTableId={selectedTableId}
            highlightedColumn={highlightedColumn}
            hiddenIds={hiddenIds}
            searchQuery={searchQuery}
            onSearchChange={setSearchQuery}
            onSelectTable={id => selectTable(id)}
            onSelectColumn={handleSelectColumn}
            onToggleVisibility={toggleVisibility}
            onShowAll={() => {
              const empty = new Set<string>();
              setHiddenIds(empty);
              scheduleLayoutSave({ hiddenIds: empty });
            }}
            onHideAll={() => {
              const all = new Set(nodes.map(n => n.id));
              setHiddenIds(all);
              scheduleLayoutSave({ hiddenIds: all });
            }}
            onCollapseSidebar={() => {
              setLeftOpen(false);
              scheduleLayoutSave({ leftOpen: false });
            }}
          />
        ) : (
          <button
            type="button"
            onClick={() => {
              setLeftOpen(true);
              scheduleLayoutSave({ leftOpen: true });
            }}
            title="Open database explorer"
            aria-label="Open database explorer"
            className="absolute left-3 top-3 z-20 inline-flex items-center gap-1.5 rounded-lg border border-[#CBD6D1] bg-white/95 px-2.5 py-1.5 text-xs font-semibold text-[#3B4D48] shadow-md backdrop-blur hover:bg-[#F7F9F8] dark:border-[#292F30] dark:bg-[#0B0D0E]/95 dark:text-[#C8CFD1] dark:hover:border-[#55BFA3]/60"
          >
            <PanelLeftOpen size={14} />
            Explorer
          </button>
        )}

        {/* Central Interactive ERD Canvas */}
        <main
          style={{ backgroundColor: isDark ? '#0B0D0E' : '#F7F9F8' }}
          className="relative min-w-0 flex-1 bg-[#F7F9F8] dark:bg-[#0B0D0E]"
        >
          {/* Focus Mode Banner */}
          {viewMode === 'focus' && (
            <div className="pointer-events-auto absolute left-1/2 top-3 z-20 flex -translate-x-1/2 items-center gap-2 rounded-full border border-[#55BFA3]/40 bg-white/95 px-3.5 py-1.5 text-xs shadow-lg backdrop-blur dark:bg-[#0B0D0E]/95">
              <Focus size={13} className="text-[#55BFA3]" />
              {selectedTableObj ? (
                <>
                  <span className="font-semibold text-[#172421] dark:text-[#F2F4F5]">
                    Focus: <span className="font-mono">{selectedTableObj.data.table}</span>
                  </span>
                  <span className="text-[11px] text-[#687873] dark:text-[#A3AAAD]">
                    ({focusNeighborhood.size} tables · {focusDepth} {focusDepth === 1 ? 'hop' : 'hops'})
                  </span>
                  <button
                    type="button"
                    onClick={() => setFocusDepth(d => Math.min(4, d + 1))}
                    className="rounded-md bg-[#E2F5EF] px-2 py-0.5 text-[11px] font-semibold text-[#0A8265] hover:bg-[#D1EFE5] dark:bg-[#172724] dark:text-[#55BFA3] dark:hover:bg-[#1E332F]"
                  >
                    + Expand
                  </button>
                </>
              ) : (
                <span className="text-[#687873] dark:text-[#C8CFD1]">
                  Click any table card to focus its connected network
                </span>
              )}
              <button
                type="button"
                onClick={() => {
                  setViewMode('relationships');
                  setFocusDepth(1);
                  scheduleLayoutSave({ viewMode: 'relationships' });
                }}
                className="ml-1 rounded-md border border-[#CBD6D1] px-2 py-0.5 text-[11px] font-semibold text-[#687873] hover:bg-[#F1F5F3] dark:border-[#292F30] dark:text-[#C8CFD1] dark:hover:bg-[#1B1F20]"
              >
                Exit Focus
              </button>
            </div>
          )}

          {nodes.length === 0 ? (
            <div className="flex h-full flex-col items-center justify-center gap-2 p-6 text-center">
              <Network size={28} className="text-[#687873]" />
              <p className="text-sm font-semibold text-[#172421] dark:text-[#F2F4F5]">
                No tables available in this datasource
              </p>
              <p className="max-w-sm text-xs text-[#687873] dark:text-[#A3AAAD]">
                Connect a SQL database or choose another datasource above to visualize its schema.
              </p>
            </div>
          ) : (
            <ReactFlow<ErdTableNode, ErdRelationshipEdge>
              nodes={visibleNodes}
              edges={visibleEdges}
              nodeTypes={nodeTypes}
              edgeTypes={edgeTypes}
              onInit={instance => {
                flowRef.current = instance;
                setZoom(Math.round(instance.getZoom() * 100));
              }}
              onNodesChange={onNodesChange}
              onNodeDragStop={handleNodeDragStop}
              onNodeClick={(_, node) => selectTable(node.id, { center: false })}
              onEdgeClick={(_, edge) => handleSelectEdge(edge.id)}
              onPaneClick={() => {
                setSelectedTableId(null);
                setSelectedEdgeId(null);
                setHighlightedColumn(null);
              }}
              onMove={(_, viewport) => setZoom(Math.round(viewport.zoom * 100))}
              onMoveEnd={(_, viewport) => {
                setViewportState(viewport);
                setZoom(Math.round(viewport.zoom * 100));
                scheduleLayoutSave({ viewport });
              }}
              minZoom={0.1}
              maxZoom={2.2}
              panOnDrag
              zoomOnScroll
              nodesDraggable
              onlyRenderVisibleElements={nodes.length > 35}
              style={{ backgroundColor: isDark ? '#0B0D0E' : '#F7F9F8' }}
            >
              <Background
                variant={BackgroundVariant.Dots}
                gap={22}
                size={1.25}
                color={isDark ? '#252A2B' : '#CFD9D5'}
                bgColor={isDark ? '#0B0D0E' : '#F7F9F8'}
              />
              <MiniMap
                position="top-right"
                pannable
                zoomable
                nodeColor={n => (n as ErdTableNode).data?.headerTheme?.accent || '#55BFA3'}
                maskColor={isDark ? 'rgba(11, 13, 14, 0.72)' : 'rgba(247, 249, 248, 0.72)'}
                style={{
                  backgroundColor: isDark ? '#101213' : '#FFFFFF',
                  border: isDark ? '1px solid #292F30' : '1px solid #E1E8E5',
                  borderRadius: 10,
                }}
              />
              <AutoFit
                revision={layoutRevision}
                nodeCount={visibleNodes.length}
                skipOnceRef={skipNextAutoFitRef}
              />
            </ReactFlow>
          )}
        </main>

        {/* Collapsible Right Contextual Inspector */}
        {rightOpen && (
          <ErdRightInspector
            selectedTable={selectedTableObj}
            selectedEdge={selectedEdgeObj}
            allNodes={nodes}
            allEdges={graph.edges}
            visibleNodeCount={visibleNodes.length}
            componentCount={graph.componentCount}
            isolatedCount={graph.isolatedCount}
            highlightedColumn={highlightedColumn?.tableId === selectedTableId ? highlightedColumn?.column ?? null : null}
            onSelectTable={id => selectTable(id)}
            onSelectEdge={handleSelectEdge}
            onSelectColumn={handleSelectColumn}
            onFocusTable={handleFocusTable}
            onClose={() => {
              setRightOpen(false);
              scheduleLayoutSave({ rightOpen: false });
            }}
          />
        )}
      </div>

      {/* Compact Bottom Status Bar */}
      <footer className="flex min-h-8 flex-wrap items-center gap-3 border-t border-[#E1E8E5] bg-white px-3.5 py-1 text-[11px] text-[#687873] dark:border-[#1B1F20] dark:bg-[#101213] dark:text-[#737B7E]">
        <span className="font-semibold text-[#172421] dark:text-[#C8CFD1]">
          {visibleNodes.length}/{graph.nodes.length} tables
        </span>
        <span>·</span>
        <span>{graph.edges.length} verified relationships</span>
        <span>·</span>
        <span>{visibleEdges.length} visible links</span>
        {selectedEdgeObj?.data && (
          <span className="ml-auto truncate font-mono text-[#0D9B78] dark:text-[#55BFA3]">
            {selectedEdgeObj.data.from_table}.{selectedEdgeObj.data.from_columns.join(', ')} →{' '}
            {selectedEdgeObj.data.to_table}.{selectedEdgeObj.data.to_columns.join(', ')} ({selectedEdgeObj.data.cardinality})
          </span>
        )}
      </footer>
    </div>
  );

  if (typeof document !== 'undefined' && document.body) {
    return createPortal(workspace, document.body);
  }
  return workspace;
}
