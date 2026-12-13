import { useEffect, useRef, useState, type ReactNode } from 'react';
import {
  Bell,
  BookOpenText,
  Check,
  ChevronDown,
  ChevronRight,
  Clock,
  Database,
  Edit3,
  FileSpreadsheet,
  Layers,
  LayoutDashboard,
  LoaderCircle,
  LogOut,
  Mail,
  Menu,
  MessageSquareText,
  PanelLeftClose,
  PanelLeftOpen,
  PanelRightClose,
  PanelRightOpen,
  Plus,
  Settings as SettingsIcon,
  Trash2,
  X,
  Zap,
} from 'lucide-react';
import { api, type Chat, type ModelSelection, type Overview, type User } from '../lib/api';
import { cn, initials } from '../lib/utils';
import { Badge, Button } from './UI';
import SchemaSidebar from './SchemaSidebar';
import ThemeToggle from './ThemeToggle';

export type Page = 'overview' | 'chat' | 'sources' | 'schema' | 'history' | 'settings' | 'email';

type Props = {
  children: ReactNode;
  user: User;
  page: Page;
  chatGenerating: boolean;
  setPage: (p: Page) => void;
  chats: Chat[];
  currentChatId: number | null;
  openChat: (id: number) => void;
  renameChat: (id: number, title: string) => Promise<void>;
  newChat: () => void;
  deleteChat: (id: number) => void;
  logout: () => void;
  overview: Overview | null;
  onModelChange: (selection: ModelSelection) => Promise<void>;
  mobile: boolean;
  setMobile: (value: boolean) => void;
  activeSourceId: string;
  setActiveSourceId: (id: string) => void;
  sourceRevision: number;
  schemaSidebarOpen: boolean;
  setSchemaSidebarOpen: (open: boolean) => void;
  onQuickPrompt: (prompt: string) => void;
};

const navItems: Array<{ key: Page; label: string; Icon: typeof MessageSquareText }> = [
  { key: 'chat', label: 'Chats', Icon: MessageSquareText },
  { key: 'sources', label: 'Data Sources', Icon: Database },
  { key: 'schema', label: 'Schema Explorer', Icon: BookOpenText },
  { key: 'history', label: 'Query History', Icon: Clock },
  { key: 'settings', label: 'Settings', Icon: SettingsIcon },
];

const pageTitles: Record<Page, string> = [
  ['overview', 'Workspace Overview'],
  ['chat', 'Chats'],
  ['sources', 'Data Sources'],
  ['schema', 'Schema Explorer'],
  ['history', 'Query History'],
  ['settings', 'Settings'],
  ['email', 'Email Reports'],
].reduce(
  (acc, [k, v]) => {
    acc[k as Page] = v;
    return acc;
  },
  {} as Record<Page, string>,
);

export default function Layout({
  children,
  user,
  page,
  chatGenerating,
  setPage,
  chats,
  currentChatId,
  openChat,
  renameChat,
  newChat,
  deleteChat,
  logout,
  overview,
  onModelChange,
  mobile,
  setMobile,
  activeSourceId,
  setActiveSourceId,
  sourceRevision,
  schemaSidebarOpen,
  setSchemaSidebarOpen,
  onQuickPrompt,
}: Props) {
  const [sidebarCollapsed, setSidebarCollapsed] = useState(false);
  const [modelOpen, setModelOpen] = useState(false);
  const [modelBusy, setModelBusy] = useState(false);
  const [openAIModels, setOpenAIModels] = useState<string[]>([]);
  const [sourceMenuOpen, setSourceMenuOpen] = useState(false);
  const [notifOpen, setNotifOpen] = useState(false);
  const [profileOpen, setProfileOpen] = useState(false);
  const [editingChatId, setEditingChatId] = useState<number | null>(null);
  const [editingTitle, setEditingTitle] = useState('');

  const modelMenuRef = useRef<HTMLDivElement>(null);
  const sourceMenuRef = useRef<HTMLDivElement>(null);
  const notifMenuRef = useRef<HTMLDivElement>(null);
  const profileMenuRef = useRef<HTMLDivElement>(null);

  const selectedProvider = overview?.provider ?? 'nvidia';
  const selectedModel = overview?.model ?? 'z-ai/glm-5.3';
  const modelLabel =
    selectedProvider === 'nvidia'
      ? 'GLM-5.3'
      : selectedProvider === 'amd'
        ? selectedModel || 'AMD Token Lab'
        : selectedProvider === 'openai'
          ? selectedModel || 'OpenAI'
          : 'Gemini 3.6 Flash';

  const connectedSources = overview?.sources ?? [];
  const activeSource = connectedSources.find(s => s.id === activeSourceId);
  const currentChat = chats.find(c => c.id === currentChatId);

  useEffect(() => {
    const outside = (event: MouseEvent) => {
      const target = event.target as Node;
      if (!modelMenuRef.current?.contains(target)) setModelOpen(false);
      if (!sourceMenuRef.current?.contains(target)) setSourceMenuOpen(false);
      if (!notifMenuRef.current?.contains(target)) setNotifOpen(false);
      if (!profileMenuRef.current?.contains(target)) setProfileOpen(false);
    };
    const escape = (event: KeyboardEvent) => {
      if (event.key === 'Escape') {
        setModelOpen(false);
        setSourceMenuOpen(false);
        setNotifOpen(false);
        setProfileOpen(false);
      }
    };
    document.addEventListener('mousedown', outside);
    document.addEventListener('keydown', escape);
    return () => {
      document.removeEventListener('mousedown', outside);
      document.removeEventListener('keydown', escape);
    };
  }, []);

  useEffect(() => {
    if (!modelOpen || !overview?.provider_status?.openai) return;
    void api
      .modelHealth('openai')
      .then(result => setOpenAIModels(result.models ?? []))
      .catch(() => setOpenAIModels([]));
  }, [modelOpen, overview?.provider_status?.openai]);

  const chooseModel = async (selection: ModelSelection) => {
    if (
      (selection.provider === selectedProvider && selection.model === selectedModel) ||
      modelBusy ||
      !selection.model
    )
      return;
    setModelBusy(true);
    try {
      await onModelChange(selection);
      setModelOpen(false);
    } finally {
      setModelBusy(false);
    }
  };

  const modelOptions: Array<{
    provider: ModelSelection['provider'];
    model: string;
    providerLabel: string;
    label: string;
    note: string;
  }> = [
    {
      provider: 'nvidia',
      model: overview?.available_models?.nvidia ?? 'z-ai/glm-5.3',
      providerLabel: 'NVIDIA NIM',
      label: 'GLM-5.3',
      note: 'Primary SQL model',
    },
    {
      provider: 'gemini',
      model: overview?.available_models?.gemini ?? 'gemini-3.6-flash',
      providerLabel: 'Google Gemini',
      label: 'Gemini 3.6 Flash',
      note: 'Alternative provider',
    },
    {
      provider: 'amd',
      model: overview?.available_models?.amd ?? '',
      providerLabel: 'AMD Token Lab',
      label: overview?.available_models?.amd || 'Model not configured',
      note: overview?.provider_status?.amd ? 'Configured' : 'Missing API key or model',
    },
    ...(openAIModels.length ? openAIModels : [overview?.available_models?.openai ?? ''])
      .filter(Boolean)
      .map(model => ({
        provider: 'openai' as const,
        model,
        providerLabel: 'OpenAI',
        label: model,
        note: overview?.provider_status?.openai ? 'Configured' : 'Missing API key or model',
      })),
  ];

  const navigate = (to: Page) => {
    setPage(to);
    setMobile(false);
  };

  const submitRename = async (id: number) => {
    const trimmed = editingTitle.trim();
    setEditingChatId(null);
    if (!trimmed) return;
    await renameChat(id, trimmed);
  };

  const renderSidebarContent = (collapsed: boolean) => (
    <div className="flex h-full flex-col bg-white dark:bg-[#111C31]">
      {/* Brand Header */}
      <div
        className={cn(
          'flex h-14 shrink-0 items-center border-b border-[#E2E8F0] dark:border-[#29384F]',
          collapsed ? 'justify-center px-2' : 'justify-between px-4',
        )}
      >
        <button
          type="button"
          onClick={() => navigate('overview')}
          className="flex min-w-0 items-center gap-2.5 text-left"
          title="Atlas AI — Workspace Overview"
        >
          <div className="flex h-8 w-8 shrink-0 items-center justify-center rounded-lg bg-[#2563EB] text-white shadow-xs dark:bg-[#3B82F6]">
            <Layers size={17} strokeWidth={2.3} />
          </div>
          {!collapsed && (
            <div className="min-w-0">
              <div className="truncate font-display text-sm font-extrabold tracking-tight text-[#111827] dark:text-[#F1F5F9]">
                Atlas AI
              </div>
              <div className="truncate text-[11px] font-medium text-[#64748B] dark:text-[#94A3B8]">
                Your AI Data Analyst
              </div>
            </div>
          )}
        </button>
        {!collapsed && (
          <button
            type="button"
            onClick={() => setMobile(false)}
            aria-label="Close navigation"
            className="icon-button lg:hidden"
          >
            <X size={17} />
          </button>
        )}
      </div>

      {/* Prominent New Chat CTA */}
      <div className={cn('shrink-0 px-3 pt-3.5 pb-2', collapsed && 'px-2')}>
        <button
          type="button"
          onClick={newChat}
          title="New Chat"
          className={cn(
            'flex w-full items-center justify-center gap-2 rounded-lg bg-[#2563EB] py-2 text-xs font-semibold text-white shadow-xs transition-colors hover:bg-[#1D4ED8] dark:bg-[#3B82F6] dark:hover:bg-[#2563EB]',
            collapsed ? 'px-0' : 'px-3',
          )}
        >
          <Plus size={16} strokeWidth={2.4} />
          {!collapsed && <span>New Chat</span>}
        </button>
      </div>

      {/* Scrollable Navigation + Conversations + Connected Sources */}
      <div className="min-h-0 flex-1 space-y-5 overflow-y-auto px-2.5 py-2">
        <nav className="space-y-0.5" aria-label="Main navigation">
          <button
            type="button"
            onClick={() => navigate('overview')}
            title="Overview"
            className={cn(
              'nav-item',
              collapsed && 'justify-center px-2',
              page === 'overview' && 'nav-active',
            )}
          >
            <LayoutDashboard size={16} className="shrink-0" />
            {!collapsed && <span className="flex-1 truncate">Overview</span>}
          </button>
          {navItems.map(({ key, label, Icon }) => {
            const active = page === key || (key === 'settings' && page === 'email');
            const badgeCount =
              key === 'sources' && overview
                ? overview.connected_databases + overview.loaded_sheets
                : key === 'history' && chats.length
                  ? chats.length
                  : null;
            return (
              <button
                key={key}
                type="button"
                onClick={() => navigate(key)}
                title={label}
                className={cn(
                  'nav-item',
                  collapsed && 'justify-center px-2',
                  active && 'nav-active',
                )}
              >
                <Icon size={16} className="shrink-0" />
                {!collapsed && (
                  <>
                    <span className="flex-1 truncate">{label}</span>
                    {badgeCount !== null && badgeCount > 0 && (
                      <span
                        className={cn(
                          'rounded-full px-1.5 py-0.5 text-[10px] font-semibold tabular-nums',
                          active
                            ? 'bg-[#DBEAFE] text-[#1D4ED8] dark:bg-[#60A5FA]/20 dark:text-[#93C5FD]'
                            : 'bg-[#F1F5F9] text-[#64748B] dark:bg-[#172338] dark:text-[#94A3B8]',
                        )}
                      >
                        {badgeCount}
                      </span>
                    )}
                  </>
                )}
              </button>
            );
          })}
        </nav>

        {/* Recent Chats */}
        {!collapsed && (
          <div>
            <div className="mb-1.5 flex items-center justify-between px-2.5">
              <span className="text-[10px] font-semibold uppercase tracking-[0.08em] text-[#94A3B8] dark:text-[#7C8FA6]">
                Recent Chats
              </span>
              {chats.length > 6 && (
                <button
                  type="button"
                  onClick={() => navigate('history')}
                  className="text-[10px] font-semibold text-[#2563EB] hover:underline dark:text-[#60A5FA]"
                >
                  View all
                </button>
              )}
            </div>
            {!chats.length ? (
              <p className="px-2.5 py-2 text-[11px] text-[#94A3B8] dark:text-[#7C8FA6]">
                Ask a question to start your first analysis.
              </p>
            ) : (
              <div className="space-y-0.5">
                {chats.slice(0, 7).map(chat => {
                  const isCurrent = currentChatId === chat.id && page === 'chat';
                  if (editingChatId === chat.id) {
                    return (
                      <form
                        key={chat.id}
                        onSubmit={e => {
                          e.preventDefault();
                          void submitRename(chat.id);
                        }}
                        className="px-2 py-1"
                      >
                        <input
                          autoFocus
                          value={editingTitle}
                          onChange={e => setEditingTitle(e.target.value)}
                          onBlur={() => void submitRename(chat.id)}
                          className="w-full rounded border border-[#2563EB] bg-white px-2 py-1 text-xs text-[#111827] dark:border-[#60A5FA] dark:bg-[#172338] dark:text-[#F1F5F9]"
                        />
                      </form>
                    );
                  }
                  return (
                    <div
                      key={chat.id}
                      className={cn(
                        'group flex items-center rounded-lg pr-1 transition-colors',
                        isCurrent
                          ? 'bg-[#EFF6FF] text-[#2563EB] dark:bg-[#60A5FA]/15 dark:text-[#60A5FA]'
                          : 'text-[#475569] hover:bg-[#F8FAFC] hover:text-[#111827] dark:text-[#94A3B8] dark:hover:bg-[#172338] dark:hover:text-[#F1F5F9]',
                      )}
                    >
                      <button
                        type="button"
                        onClick={() => {
                          openChat(chat.id);
                          setMobile(false);
                        }}
                        className="flex min-w-0 flex-1 items-center gap-2 py-1.5 pl-2.5 text-left text-xs"
                      >
                        <MessageSquareText
                          size={13}
                          className={cn(
                            'shrink-0',
                            isCurrent
                              ? 'text-[#2563EB] dark:text-[#60A5FA]'
                              : 'text-[#94A3B8] dark:text-[#64748B]',
                          )}
                        />
                        <span className="min-w-0 flex-1 truncate font-medium">{chat.title}</span>
                      </button>
                      <button
                        type="button"
                        onClick={() => {
                          setEditingChatId(chat.id);
                          setEditingTitle(chat.title);
                        }}
                        title="Rename chat"
                        aria-label={`Rename ${chat.title}`}
                        className="rounded p-1 text-[#94A3B8] opacity-0 transition hover:text-[#111827] group-hover:opacity-100 dark:hover:text-[#F1F5F9]"
                      >
                        <Edit3 size={12} />
                      </button>
                      <button
                        type="button"
                        onClick={() => deleteChat(chat.id)}
                        title="Delete chat"
                        aria-label={`Delete ${chat.title}`}
                        className="rounded p-1 text-[#94A3B8] opacity-0 transition hover:text-[#EF4444] group-hover:opacity-100 dark:hover:text-[#F87171]"
                      >
                        <Trash2 size={12} />
                      </button>
                    </div>
                  );
                })}
              </div>
            )}
          </div>
        )}

        {/* Connected Sources Section */}
        <div>
          {!collapsed && (
            <div className="mb-1.5 flex items-center justify-between px-2.5">
              <span className="text-[10px] font-semibold uppercase tracking-[0.08em] text-[#94A3B8] dark:text-[#7C8FA6]">
                Connected Sources
              </span>
              <button
                type="button"
                onClick={() => navigate('sources')}
                className="text-[10px] font-semibold text-[#2563EB] hover:underline dark:text-[#60A5FA]"
              >
                Manage
              </button>
            </div>
          )}
          {connectedSources.length === 0 ? (
            !collapsed && (
              <button
                type="button"
                onClick={() => navigate('sources')}
                className="flex w-full items-center gap-2 rounded-lg border border-dashed border-[#CBD5E1] bg-[#F8FAFC] px-2.5 py-2 text-left text-xs text-[#64748B] hover:border-[#2563EB] hover:text-[#2563EB] dark:border-[#384B66] dark:bg-[#172338]/70 dark:text-[#94A3B8] dark:hover:border-[#60A5FA] dark:hover:text-[#60A5FA]"
              >
                <Plus size={13} />
                <span>Connect database or file</span>
              </button>
            )
          ) : (
            <div className="space-y-0.5">
              {connectedSources.map(source => {
                const isSelected = activeSourceId === source.id;
                const isFile = source.kind === 'file' || source.kind === 'excel';
                return (
                  <button
                    key={source.id}
                    type="button"
                    onClick={() => {
                      setActiveSourceId(isSelected ? 'all' : source.id);
                      if (page !== 'chat' && page !== 'schema') navigate('chat');
                    }}
                    title={`${source.label} (${isFile ? 'Spreadsheet' : source.kind.toUpperCase()})`}
                    className={cn(
                      'flex w-full items-center gap-2 rounded-lg px-2.5 py-1.5 text-left text-xs transition-colors',
                      collapsed && 'justify-center px-2',
                      isSelected
                        ? 'bg-[#EFF6FF] font-semibold text-[#2563EB] dark:bg-[#60A5FA]/15 dark:text-[#60A5FA]'
                        : 'text-[#475569] hover:bg-[#F8FAFC] hover:text-[#111827] dark:text-[#94A3B8] dark:hover:bg-[#172338] dark:hover:text-[#F1F5F9]',
                    )}
                  >
                    <span className="relative flex shrink-0 items-center">
                      {isFile ? (
                        <FileSpreadsheet size={15} className="text-[#10B981] dark:text-[#34D399]" />
                      ) : (
                        <Database size={15} className="text-[#2563EB] dark:text-[#60A5FA]" />
                      )}
                      <span className="absolute -bottom-0.5 -right-0.5 h-2 w-2 rounded-full border border-white bg-[#10B981] dark:border-[#111C31] dark:bg-[#34D399]" />
                    </span>
                    {!collapsed && (
                      <>
                        <span className="min-w-0 flex-1 truncate">{source.label}</span>
                        <span className="text-[10px] uppercase text-[#94A3B8] dark:text-[#7C8FA6]">
                          {isFile ? 'CSV/XLS' : source.kind}
                        </span>
                      </>
                    )}
                  </button>
                );
              })}
            </div>
          )}
        </div>
      </div>

      {/* Bottom User Profile & Dropdown */}
      <div
        className="relative shrink-0 border-t border-[#E2E8F0] p-2.5 dark:border-[#29384F]"
        ref={profileMenuRef}
      >
        <button
          type="button"
          onClick={() => setProfileOpen(v => !v)}
          className={cn(
            'flex w-full items-center gap-2.5 rounded-lg p-1.5 text-left transition-colors hover:bg-[#F8FAFC] dark:hover:bg-[#172338]',
            collapsed && 'justify-center',
          )}
          aria-expanded={profileOpen}
          aria-label="User account menu"
        >
          <div className="flex h-8 w-8 shrink-0 items-center justify-center rounded-full border border-[#BFDBFE] bg-[#EFF6FF] text-xs font-bold text-[#2563EB] dark:border-[#60A5FA]/35 dark:bg-[#60A5FA]/15 dark:text-[#60A5FA]">
            {initials(user.name)}
          </div>
          {!collapsed && (
            <>
              <div className="min-w-0 flex-1">
                <p className="truncate text-xs font-semibold text-[#111827] dark:text-[#F1F5F9]">
                  {user.name}
                </p>
                <p className="truncate text-[10px] text-[#64748B] dark:text-[#94A3B8]">
                  {user.email}
                </p>
              </div>
              <ChevronDown size={14} className="shrink-0 text-[#94A3B8]" />
            </>
          )}
        </button>

        {profileOpen && (
          <div className="absolute bottom-[calc(100%+6px)] left-2.5 right-2.5 z-50 min-w-[210px] rounded-xl border border-[#E2E8F0] bg-white p-1.5 shadow-float dark:border-[#29384F] dark:bg-[#172338] dark:shadow-[0_12px_32px_rgba(2,6,23,0.6)]">
            <div className="border-b border-[#F1F5F9] px-2.5 py-2 dark:border-[#29384F]">
              <p className="truncate text-xs font-semibold text-[#111827] dark:text-[#F1F5F9]">
                {user.name}
              </p>
              <p className="truncate text-[11px] text-[#64748B] dark:text-[#94A3B8]">{user.email}</p>
            </div>
            <div className="py-1">
              <button
                type="button"
                onClick={() => {
                  setProfileOpen(false);
                  navigate('settings');
                }}
                className="flex w-full items-center gap-2 rounded-lg px-2.5 py-1.5 text-xs text-[#334155] hover:bg-[#F8FAFC] dark:text-[#CBD5E1] dark:hover:bg-[#1E2D47]"
              >
                <SettingsIcon size={14} className="text-[#64748B] dark:text-[#94A3B8]" />
                Workspace Settings
              </button>
              <button
                type="button"
                onClick={() => {
                  setProfileOpen(false);
                  navigate('email');
                }}
                className="flex w-full items-center gap-2 rounded-lg px-2.5 py-1.5 text-xs text-[#334155] hover:bg-[#F8FAFC] dark:text-[#CBD5E1] dark:hover:bg-[#1E2D47]"
              >
                <Mail size={14} className="text-[#64748B] dark:text-[#94A3B8]" />
                Email Reports
              </button>
            </div>
            <div className="border-t border-[#F1F5F9] pt-1 dark:border-[#29384F]">
              <button
                type="button"
                onClick={() => {
                  setProfileOpen(false);
                  logout();
                }}
                className="flex w-full items-center gap-2 rounded-lg px-2.5 py-1.5 text-xs font-medium text-[#DC2626] hover:bg-[#FEF2F2] dark:text-[#F87171] dark:hover:bg-[#F87171]/15"
              >
                <LogOut size={14} />
                Sign out
              </button>
            </div>
          </div>
        )}
      </div>
    </div>
  );

  const schemaErrorsCount = overview?.schema_status
    ? Object.values(overview.schema_status).filter(s => s === 'inspection_error').length
    : 0;

  return (
    <div className="flex min-h-screen bg-[#F5F7FB] text-[#111827] transition-colors duration-150 dark:bg-[#0F172A] dark:text-[#F1F5F9]">
      {/* Desktop Left Sidebar */}
      <aside
        className={cn(
          'sticky top-0 hidden h-screen shrink-0 border-r border-[#E2E8F0] bg-white transition-[width] duration-200 dark:border-[#29384F] dark:bg-[#111C31] lg:block',
          sidebarCollapsed ? 'w-[68px]' : 'w-[256px]',
        )}
      >
        {renderSidebarContent(sidebarCollapsed)}
      </aside>

      {/* Mobile Left Drawer */}
      {mobile && (
        <div className="fixed inset-0 z-50 lg:hidden">
          <button
            type="button"
            aria-label="Close navigation"
            onClick={() => setMobile(false)}
            className="absolute inset-0 bg-slate-900/45 backdrop-blur-[1px]"
          />
          <aside className="relative h-full w-[268px] border-r border-[#E2E8F0] bg-white shadow-float dark:border-[#29384F] dark:bg-[#111C31]">
            {renderSidebarContent(false)}
          </aside>
        </div>
      )}

      {/* Central Workspace Column */}
      <div className="flex min-w-0 flex-1 flex-col">
        {/* Top Navigation Bar */}
        <header className="sticky top-0 z-30 flex h-14 shrink-0 items-center justify-between gap-3 border-b border-[#E2E8F0] bg-white px-4 transition-colors duration-150 dark:border-[#29384F] dark:bg-[#111C31] lg:px-6">
          {/* Left: Collapse + Breadcrumbs */}
          <div className="flex min-w-0 items-center gap-2">
            <button
              type="button"
              onClick={() => setMobile(true)}
              aria-label="Open menu"
              className="icon-button lg:hidden"
            >
              <Menu size={18} />
            </button>
            <button
              type="button"
              onClick={() => setSidebarCollapsed(v => !v)}
              aria-label={sidebarCollapsed ? 'Expand sidebar' : 'Collapse sidebar'}
              title={sidebarCollapsed ? 'Expand sidebar' : 'Collapse sidebar'}
              className="icon-button hidden lg:inline-flex"
            >
              {sidebarCollapsed ? <PanelLeftOpen size={16} /> : <PanelLeftClose size={16} />}
            </button>

            <nav aria-label="Breadcrumb" className="flex min-w-0 items-center gap-1.5 text-xs">
              <button
                type="button"
                onClick={() => navigate('overview')}
                className="font-medium text-[#64748B] hover:text-[#111827] dark:text-[#94A3B8] dark:hover:text-[#F1F5F9]"
              >
                Atlas AI
              </button>
              <ChevronRight size={13} className="shrink-0 text-[#CBD5E1] dark:text-[#475569]" />
              <span
                className={cn(
                  'truncate font-semibold',
                  page === 'chat' && currentChat
                    ? 'text-[#64748B] dark:text-[#94A3B8]'
                    : 'text-[#111827] dark:text-[#F1F5F9]',
                )}
              >
                {pageTitles[page]}
              </span>
              {page === 'chat' && (
                <>
                  <ChevronRight size={13} className="shrink-0 text-[#CBD5E1] dark:text-[#475569]" />
                  <span className="max-w-[220px] truncate font-semibold text-[#111827] dark:text-[#F1F5F9] sm:max-w-[320px]">
                    {currentChat ? currentChat.title : 'New Analysis'}
                  </span>
                </>
              )}
            </nav>
          </div>

          {/* Right: Active Source Selector + Model Selector + Theme Toggle + Notifications + Schema Panel Toggle + Avatar */}
          <div className="flex shrink-0 items-center gap-2">
            {chatGenerating && page !== 'chat' && (
              <button
                type="button"
                onClick={() => navigate('chat')}
                className="inline-flex items-center gap-1.5 rounded-full border border-[#BFDBFE] bg-[#EFF6FF] px-2.5 py-1 text-xs font-semibold text-[#2563EB] hover:bg-[#DBEAFE] dark:border-[#60A5FA]/35 dark:bg-[#60A5FA]/15 dark:text-[#60A5FA] dark:hover:bg-[#60A5FA]/25"
              >
                <LoaderCircle size={13} className="animate-spin" />
                <span className="hidden sm:inline">Analysis running</span>
              </button>
            )}

            {/* Active Database / Source Selector */}
            <div className="relative hidden sm:block" ref={sourceMenuRef}>
              <button
                type="button"
                onClick={() => setSourceMenuOpen(v => !v)}
                aria-haspopup="listbox"
                aria-expanded={sourceMenuOpen}
                className="inline-flex items-center gap-2 rounded-lg border border-[#E2E8F0] bg-[#F8FAFC] px-2.5 py-1.5 text-xs font-medium text-[#334155] transition-colors hover:border-[#CBD5E1] hover:bg-white dark:border-[#29384F] dark:bg-[#172338] dark:text-[#CBD5E1] dark:hover:border-[#384B66] dark:hover:bg-[#1E2D47]"
              >
                <span
                  className={cn(
                    'h-2 w-2 rounded-full',
                    connectedSources.length > 0
                      ? 'bg-[#10B981] dark:bg-[#34D399]'
                      : 'bg-[#94A3B8] dark:bg-[#64748B]',
                  )}
                />
                <span className="max-w-[150px] truncate">
                  {activeSource
                    ? activeSource.label
                    : connectedSources.length > 0
                      ? `All Sources (${connectedSources.length})`
                      : 'No Sources'}
                </span>
                <ChevronDown size={13} className="text-[#64748B] dark:text-[#94A3B8]" />
              </button>

              {sourceMenuOpen && (
                <div
                  role="listbox"
                  aria-label="Active data source"
                  className="absolute right-0 top-[calc(100%+6px)] z-50 w-64 rounded-xl border border-[#E2E8F0] bg-white p-1.5 shadow-float dark:border-[#29384F] dark:bg-[#172338] dark:shadow-[0_12px_32px_rgba(2,6,23,0.6)]"
                >
                  <div className="px-2.5 py-1.5 text-[10px] font-semibold uppercase tracking-[0.08em] text-[#94A3B8] dark:text-[#7C8FA6]">
                    Active Source Scope
                  </div>
                  <button
                    type="button"
                    role="option"
                    aria-selected={activeSourceId === 'all'}
                    onClick={() => {
                      setActiveSourceId('all');
                      setSourceMenuOpen(false);
                    }}
                    className="flex w-full items-center justify-between rounded-lg px-2.5 py-2 text-left text-xs hover:bg-[#F8FAFC] dark:hover:bg-[#1E2D47]"
                  >
                    <span className="font-medium text-[#111827] dark:text-[#F1F5F9]">
                      All Connected Sources ({connectedSources.length})
                    </span>
                    {activeSourceId === 'all' && (
                      <Check size={14} className="text-[#2563EB] dark:text-[#60A5FA]" />
                    )}
                  </button>
                  {connectedSources.map(src => {
                    const isFile = src.kind === 'file' || src.kind === 'excel';
                    return (
                      <button
                        key={src.id}
                        type="button"
                        role="option"
                        aria-selected={activeSourceId === src.id}
                        onClick={() => {
                          setActiveSourceId(src.id);
                          setSourceMenuOpen(false);
                        }}
                        className="flex w-full items-center gap-2 rounded-lg px-2.5 py-2 text-left text-xs hover:bg-[#F8FAFC] dark:hover:bg-[#1E2D47]"
                      >
                        {isFile ? (
                          <FileSpreadsheet
                            size={14}
                            className="shrink-0 text-[#10B981] dark:text-[#34D399]"
                          />
                        ) : (
                          <Database
                            size={14}
                            className="shrink-0 text-[#2563EB] dark:text-[#60A5FA]"
                          />
                        )}
                        <span className="min-w-0 flex-1 truncate font-medium text-[#334155] dark:text-[#CBD5E1]">
                          {src.label}
                        </span>
                        {activeSourceId === src.id && (
                          <Check size={14} className="shrink-0 text-[#2563EB] dark:text-[#60A5FA]" />
                        )}
                      </button>
                    );
                  })}
                  <div className="mt-1 border-t border-[#F1F5F9] pt-1 dark:border-[#29384F]">
                    <button
                      type="button"
                      onClick={() => {
                        setSourceMenuOpen(false);
                        navigate('sources');
                      }}
                      className="flex w-full items-center gap-1.5 rounded-lg px-2.5 py-1.5 text-xs font-semibold text-[#2563EB] hover:bg-[#EFF6FF] dark:text-[#60A5FA] dark:hover:bg-[#60A5FA]/15"
                    >
                      <Plus size={13} />
                      Manage Data Sources
                    </button>
                  </div>
                </div>
              )}
            </div>

            {/* AI Model Selector */}
            <div className="relative hidden md:block" ref={modelMenuRef}>
              <button
                type="button"
                aria-haspopup="listbox"
                aria-expanded={modelOpen}
                disabled={modelBusy}
                onClick={() => setModelOpen(v => !v)}
                className="inline-flex items-center gap-1.5 rounded-lg border border-[#E2E8F0] bg-white px-2.5 py-1.5 text-xs font-medium text-[#334155] transition-colors hover:border-[#CBD5E1] hover:bg-[#F8FAFC] dark:border-[#29384F] dark:bg-[#172338] dark:text-[#CBD5E1] dark:hover:border-[#384B66] dark:hover:bg-[#1E2D47]"
              >
                {modelBusy ? (
                  <LoaderCircle size={13} className="animate-spin text-[#2563EB] dark:text-[#60A5FA]" />
                ) : (
                  <Zap size={13} className="text-[#2563EB] dark:text-[#60A5FA]" />
                )}
                <span>{modelLabel}</span>
                <ChevronDown size={13} className="text-[#64748B] dark:text-[#94A3B8]" />
              </button>

              {modelOpen && (
                <div
                  role="listbox"
                  aria-label="Select AI model"
                  className="absolute right-0 top-[calc(100%+6px)] z-50 w-64 rounded-xl border border-[#E2E8F0] bg-white p-1.5 shadow-float dark:border-[#29384F] dark:bg-[#172338] dark:shadow-[0_12px_32px_rgba(2,6,23,0.6)]"
                >
                  <div className="px-2.5 py-1.5 text-[10px] font-semibold uppercase tracking-[0.08em] text-[#94A3B8] dark:text-[#7C8FA6]">
                    SQL Generation Model
                  </div>
                  {modelOptions.map(option => (
                    <button
                      key={`${option.provider}:${option.model}`}
                      type="button"
                      role="option"
                      aria-selected={selectedProvider === option.provider}
                      onClick={() =>
                        void chooseModel({ provider: option.provider, model: option.model })
                      }
                      className="flex w-full items-start gap-2.5 rounded-lg px-2.5 py-2 text-left hover:bg-[#F8FAFC] dark:hover:bg-[#1E2D47]"
                    >
                      <span className="mt-0.5 w-4 shrink-0 text-[#2563EB] dark:text-[#60A5FA]">
                        {selectedProvider === option.provider && <Check size={14} />}
                      </span>
                      <span className="min-w-0 flex-1">
                        <span className="block text-xs font-semibold text-[#111827] dark:text-[#F1F5F9]">
                          {option.providerLabel}
                        </span>
                        <span className="mt-0.5 block truncate text-[11px] text-[#475569] dark:text-[#CBD5E1]">
                          {option.label}
                        </span>
                        <span className="mt-0.5 block text-[10px] text-[#94A3B8] dark:text-[#7C8FA6]">
                          {option.note}
                        </span>
                      </span>
                    </button>
                  ))}
                </div>
              )}
            </div>

            {/* Light / Dark Mode Theme Control */}
            <ThemeToggle />

            {/* Notifications Popover */}
            <div className="relative" ref={notifMenuRef}>
              <button
                type="button"
                onClick={() => setNotifOpen(v => !v)}
                aria-label="Workspace notifications"
                title="Workspace status & notifications"
                className="icon-button relative"
              >
                <Bell size={16} />
                {(chatGenerating || schemaErrorsCount > 0) && (
                  <span
                    className={cn(
                      'absolute right-1.5 top-1.5 h-2 w-2 rounded-full',
                      schemaErrorsCount > 0
                        ? 'bg-[#F59E0B] dark:bg-[#FBBF24]'
                        : 'bg-[#2563EB] dark:bg-[#60A5FA]',
                    )}
                  />
                )}
              </button>
              {notifOpen && (
                <div className="absolute right-0 top-[calc(100%+6px)] z-50 w-72 rounded-xl border border-[#E2E8F0] bg-white p-3 shadow-float dark:border-[#29384F] dark:bg-[#172338] dark:shadow-[0_12px_32px_rgba(2,6,23,0.6)]">
                  <div className="mb-2 flex items-center justify-between">
                    <span className="text-xs font-bold text-[#111827] dark:text-[#F1F5F9]">
                      Workspace Status
                    </span>
                    <Badge tone="good">Online</Badge>
                  </div>
                  <div className="space-y-2 text-xs">
                    <div className="rounded-lg border border-[#E2E8F0] bg-[#F8FAFC] p-2.5 dark:border-[#29384F] dark:bg-[#111C31]">
                      <div className="font-semibold text-[#111827] dark:text-[#F1F5F9]">
                        Connected Data Sources
                      </div>
                      <p className="mt-0.5 text-[11px] text-[#64748B] dark:text-[#94A3B8]">
                        {overview?.connected_databases ?? 0} SQL databases ·{' '}
                        {overview?.loaded_sheets ?? 0} spreadsheet sheets ready
                      </p>
                    </div>
                    <div className="rounded-lg border border-[#E2E8F0] bg-[#F8FAFC] p-2.5 dark:border-[#29384F] dark:bg-[#111C31]">
                      <div className="font-semibold text-[#111827] dark:text-[#F1F5F9]">
                        Verified Analysis Engine
                      </div>
                      <p className="mt-0.5 text-[11px] text-[#64748B] dark:text-[#94A3B8]">
                        Schema discovery & grounded result verification active
                      </p>
                    </div>
                  </div>
                </div>
              )}
            </div>

            {/* Right Schema Explorer Toggle */}
            <Button
              type="button"
              variant="ghost"
              onClick={() => setSchemaSidebarOpen(!schemaSidebarOpen)}
              title={schemaSidebarOpen ? 'Hide Schema Explorer' : 'Open Schema Explorer'}
              aria-label={schemaSidebarOpen ? 'Hide Schema Explorer' : 'Open Schema Explorer'}
              className={cn(
                '!px-2.5 !py-1.5 !text-xs',
                schemaSidebarOpen &&
                  '!border-[#BFDBFE] !bg-[#EFF6FF] !text-[#2563EB] dark:!border-[#60A5FA]/40 dark:!bg-[#60A5FA]/15 dark:!text-[#60A5FA]',
              )}
            >
              {schemaSidebarOpen ? <PanelRightClose size={15} /> : <PanelRightOpen size={15} />}
              <span className="hidden lg:inline">Schema</span>
            </Button>

            {/* Top-right Avatar */}
            <button
              type="button"
              onClick={() => navigate('settings')}
              title={`${user.name} — Settings`}
              className="hidden h-8 w-8 items-center justify-center rounded-full border border-[#BFDBFE] bg-[#EFF6FF] text-xs font-bold text-[#2563EB] dark:border-[#60A5FA]/35 dark:bg-[#60A5FA]/15 dark:text-[#60A5FA] sm:flex"
            >
              {initials(user.name)}
            </button>
          </div>
        </header>

        {/* Main Workspace Body */}
        <main
          className={cn(
            'min-w-0 flex-1',
            page === 'chat'
              ? 'flex flex-col'
              : 'mx-auto w-full max-w-[1320px] px-4 py-6 sm:px-6 lg:px-8',
          )}
        >
          {children}
        </main>
      </div>

      {/* Right Collapsible & Resizable Schema Explorer */}
      <SchemaSidebar
        open={schemaSidebarOpen}
        onClose={() => setSchemaSidebarOpen(false)}
        activeSourceId={activeSourceId}
        sourceRevision={sourceRevision}
        onOpenFullSchema={() => navigate('schema')}
        onAskAboutTable={prompt => {
          onQuickPrompt(prompt);
          navigate('chat');
        }}
      />
    </div>
  );
}
