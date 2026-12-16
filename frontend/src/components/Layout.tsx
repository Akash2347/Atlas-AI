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
  hideShell?: boolean;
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
  hideShell = false,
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
    <div className="flex h-full flex-col bg-white dark:bg-[#101213]">
      {/* Brand Header */}
      <div
        className={cn(
          'flex h-14 shrink-0 items-center border-b border-[#E1E8E5] dark:border-[#292F30]',
          collapsed ? 'justify-center px-2' : 'justify-between px-4',
        )}
      >
        <button
          type="button"
          onClick={() => navigate('overview')}
          className="flex min-w-0 items-center gap-2.5 text-left"
          title="Atlas AI — Workspace Overview"
        >
          <div className="flex h-8 w-8 shrink-0 items-center justify-center rounded-lg bg-[#0D9B78] text-white shadow-xs dark:bg-[#55BFA3] dark:text-[#0B0D0E]">
            <Layers size={17} strokeWidth={2.3} />
          </div>
          {!collapsed && (
            <div className="min-w-0">
              <div className="truncate font-display text-sm font-extrabold tracking-tight text-[#172421] dark:text-[#F2F4F5]">
                Atlas AI
              </div>
              <div className="truncate text-[11px] font-medium text-[#687873] dark:text-[#A3AAAD]">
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
            'flex w-full items-center justify-center gap-2 rounded-lg bg-[#0D9B78] py-2 text-xs font-semibold text-white shadow-xs transition-colors hover:bg-[#0A8265] dark:bg-[#55BFA3] dark:text-[#0B0D0E] dark:hover:bg-[#44AA8F]',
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
                            ? 'bg-[#D1EFE5] text-[#0A8265] dark:bg-[#55BFA3]/20 dark:text-[#55BFA3]'
                            : 'bg-[#F1F5F3] text-[#687873] dark:bg-[#151819] dark:text-[#A3AAAD]',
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
              <span className="text-[10px] font-semibold uppercase tracking-[0.08em] text-[#899791] dark:text-[#737B7E]">
                Recent Chats
              </span>
              {chats.length > 6 && (
                <button
                  type="button"
                  onClick={() => navigate('history')}
                  className="text-[10px] font-semibold text-[#0D9B78] hover:underline dark:text-[#55BFA3]"
                >
                  View all
                </button>
              )}
            </div>
            {!chats.length ? (
              <p className="px-2.5 py-2 text-[11px] text-[#899791] dark:text-[#737B7E]">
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
                          className="w-full rounded border border-[#0D9B78] bg-white px-2 py-1 text-xs text-[#172421] dark:border-[#55BFA3] dark:bg-[#151819] dark:text-[#F2F4F5]"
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
                          ? 'bg-[#E2F5EF] text-[#0D9B78] dark:bg-[#55BFA3]/15 dark:text-[#55BFA3]'
                          : 'text-[#687873] hover:bg-[#F7F9F8] hover:text-[#172421] dark:text-[#A3AAAD] dark:hover:bg-[#151819] dark:hover:text-[#F2F4F5]',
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
                              ? 'text-[#0D9B78] dark:text-[#55BFA3]'
                              : 'text-[#899791] dark:text-[#737B7E]',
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
                        className="rounded p-1 text-[#899791] opacity-0 transition hover:text-[#172421] group-hover:opacity-100 dark:hover:text-[#F2F4F5]"
                      >
                        <Edit3 size={12} />
                      </button>
                      <button
                        type="button"
                        onClick={() => deleteChat(chat.id)}
                        title="Delete chat"
                        aria-label={`Delete ${chat.title}`}
                        className="rounded p-1 text-[#899791] opacity-0 transition hover:text-[#C45151] group-hover:opacity-100 dark:hover:text-[#D97777]"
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
              <span className="text-[10px] font-semibold uppercase tracking-[0.08em] text-[#899791] dark:text-[#737B7E]">
                Connected Sources
              </span>
              <button
                type="button"
                onClick={() => navigate('sources')}
                className="text-[10px] font-semibold text-[#0D9B78] hover:underline dark:text-[#55BFA3]"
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
                className="flex w-full items-center gap-2 rounded-lg border border-dashed border-[#CBD6D1] bg-[#F7F9F8] px-2.5 py-2 text-left text-xs text-[#687873] hover:border-[#0D9B78] hover:text-[#0D9B78] dark:border-[#363E40] dark:bg-[#151819]/70 dark:text-[#A3AAAD] dark:hover:border-[#55BFA3] dark:hover:text-[#55BFA3]"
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
                        ? 'bg-[#E2F5EF] font-semibold text-[#0D9B78] dark:bg-[#55BFA3]/15 dark:text-[#55BFA3]'
                        : 'text-[#687873] hover:bg-[#F7F9F8] hover:text-[#172421] dark:text-[#A3AAAD] dark:hover:bg-[#151819] dark:hover:text-[#F2F4F5]',
                    )}
                  >
                    <span className="relative flex shrink-0 items-center">
                      {isFile ? (
                        <FileSpreadsheet size={15} className="text-[#168B61] dark:text-[#55B88A]" />
                      ) : (
                        <Database size={15} className="text-[#0D9B78] dark:text-[#55BFA3]" />
                      )}
                      <span className="absolute -bottom-0.5 -right-0.5 h-2 w-2 rounded-full border border-white bg-[#168B61] dark:border-[#101213] dark:bg-[#55B88A]" />
                    </span>
                    {!collapsed && (
                      <>
                        <span className="min-w-0 flex-1 truncate">{source.label}</span>
                        <span className="text-[10px] uppercase text-[#899791] dark:text-[#737B7E]">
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
        className="relative shrink-0 border-t border-[#E1E8E5] p-2.5 dark:border-[#292F30]"
        ref={profileMenuRef}
      >
        <button
          type="button"
          onClick={() => setProfileOpen(v => !v)}
          className={cn(
            'flex w-full items-center gap-2.5 rounded-lg p-1.5 text-left transition-colors hover:bg-[#F7F9F8] dark:hover:bg-[#151819]',
            collapsed && 'justify-center',
          )}
          aria-expanded={profileOpen}
          aria-label="User account menu"
        >
          <div className="flex h-8 w-8 shrink-0 items-center justify-center rounded-full border border-[#B7E4D6] bg-[#E2F5EF] text-xs font-bold text-[#0D9B78] dark:border-[#55BFA3]/35 dark:bg-[#55BFA3]/15 dark:text-[#55BFA3]">
            {initials(user.name)}
          </div>
          {!collapsed && (
            <>
              <div className="min-w-0 flex-1">
                <p className="truncate text-xs font-semibold text-[#172421] dark:text-[#F2F4F5]">
                  {user.name}
                </p>
                <p className="truncate text-[10px] text-[#687873] dark:text-[#A3AAAD]">
                  {user.email}
                </p>
              </div>
              <ChevronDown size={14} className="shrink-0 text-[#899791]" />
            </>
          )}
        </button>

        {profileOpen && (
          <div className="absolute bottom-[calc(100%+6px)] left-2.5 right-2.5 z-50 min-w-[210px] rounded-xl border border-[#E1E8E5] bg-white p-1.5 shadow-float dark:border-[#292F30] dark:bg-[#151819] dark:shadow-[0_12px_32px_rgba(0,0,0,0.6)]">
            <div className="border-b border-[#F1F5F3] px-2.5 py-2 dark:border-[#292F30]">
              <p className="truncate text-xs font-semibold text-[#172421] dark:text-[#F2F4F5]">
                {user.name}
              </p>
              <p className="truncate text-[11px] text-[#687873] dark:text-[#A3AAAD]">{user.email}</p>
            </div>
            <div className="py-1">
              <button
                type="button"
                onClick={() => {
                  setProfileOpen(false);
                  navigate('settings');
                }}
                className="flex w-full items-center gap-2 rounded-lg px-2.5 py-1.5 text-xs text-[#3B4D48] hover:bg-[#F7F9F8] dark:text-[#C8CFD1] dark:hover:bg-[#1B1F20]"
              >
                <SettingsIcon size={14} className="text-[#687873] dark:text-[#A3AAAD]" />
                Workspace Settings
              </button>
              <button
                type="button"
                onClick={() => {
                  setProfileOpen(false);
                  navigate('email');
                }}
                className="flex w-full items-center gap-2 rounded-lg px-2.5 py-1.5 text-xs text-[#3B4D48] hover:bg-[#F7F9F8] dark:text-[#C8CFD1] dark:hover:bg-[#1B1F20]"
              >
                <Mail size={14} className="text-[#687873] dark:text-[#A3AAAD]" />
                Email Reports
              </button>
            </div>
            <div className="border-t border-[#F1F5F3] pt-1 dark:border-[#292F30]">
              <button
                type="button"
                onClick={() => {
                  setProfileOpen(false);
                  logout();
                }}
                className="flex w-full items-center gap-2 rounded-lg px-2.5 py-1.5 text-xs font-medium text-[#C45151] hover:bg-[#FDEEEE] dark:text-[#D97777] dark:hover:bg-[#D97777]/15"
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
    <div
      className={
        hideShell
          ? 'flex min-h-screen w-full'
          : 'flex min-h-screen bg-[#F7F9F8] text-[#172421] transition-colors duration-150 dark:bg-[#0B0D0E] dark:text-[#F2F4F5]'
      }
    >
      {/* Desktop Left Sidebar */}
      {!hideShell && (
        <aside
          className={cn(
            'sticky top-0 hidden h-screen shrink-0 border-r border-[#E1E8E5] bg-white transition-[width] duration-200 dark:border-[#292F30] dark:bg-[#101213] lg:block',
            sidebarCollapsed ? 'w-[68px]' : 'w-[256px]',
          )}
        >
          {renderSidebarContent(sidebarCollapsed)}
        </aside>
      )}

      {/* Mobile Left Drawer */}
      {!hideShell && mobile && (
        <div className="fixed inset-0 z-50 lg:hidden">
          <button
            type="button"
            aria-label="Close navigation"
            onClick={() => setMobile(false)}
            className="absolute inset-0 bg-black/45 backdrop-blur-[1px]"
          />
          <aside className="relative h-full w-[268px] border-r border-[#E1E8E5] bg-white shadow-float dark:border-[#292F30] dark:bg-[#101213]">
            {renderSidebarContent(false)}
          </aside>
        </div>
      )}

      {/* Central Workspace Column */}
      <div className="flex min-w-0 flex-1 flex-col">
        {/* Top Navigation Bar */}
        {!hideShell && (
          <header className="sticky top-0 z-30 flex h-14 shrink-0 items-center justify-between gap-3 border-b border-[#E1E8E5] bg-white px-4 transition-colors duration-150 dark:border-[#292F30] dark:bg-[#101213] lg:px-6">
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
                className="font-medium text-[#687873] hover:text-[#172421] dark:text-[#A3AAAD] dark:hover:text-[#F2F4F5]"
              >
                Atlas AI
              </button>
              <ChevronRight size={13} className="shrink-0 text-[#CBD6D1] dark:text-[#363E40]" />
              <span
                className={cn(
                  'truncate font-semibold',
                  page === 'chat' && currentChat
                    ? 'text-[#687873] dark:text-[#A3AAAD]'
                    : 'text-[#172421] dark:text-[#F2F4F5]',
                )}
              >
                {pageTitles[page]}
              </span>
              {page === 'chat' && (
                <>
                  <ChevronRight size={13} className="shrink-0 text-[#CBD6D1] dark:text-[#363E40]" />
                  <span className="max-w-[220px] truncate font-semibold text-[#172421] dark:text-[#F2F4F5] sm:max-w-[320px]">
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
                className="inline-flex items-center gap-1.5 rounded-full border border-[#B7E4D6] bg-[#E2F5EF] px-2.5 py-1 text-xs font-semibold text-[#0D9B78] hover:bg-[#D1EFE5] dark:border-[#55BFA3]/35 dark:bg-[#55BFA3]/15 dark:text-[#55BFA3] dark:hover:bg-[#55BFA3]/25"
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
                className="inline-flex items-center gap-2 rounded-lg border border-[#E1E8E5] bg-[#F7F9F8] px-2.5 py-1.5 text-xs font-medium text-[#3B4D48] transition-colors hover:border-[#CBD6D1] hover:bg-white dark:border-[#292F30] dark:bg-[#151819] dark:text-[#C8CFD1] dark:hover:border-[#363E40] dark:hover:bg-[#1B1F20]"
              >
                <span
                  className={cn(
                    'h-2 w-2 rounded-full',
                    connectedSources.length > 0
                      ? 'bg-[#168B61] dark:bg-[#55B88A]'
                      : 'bg-[#899791] dark:bg-[#737B7E]',
                  )}
                />
                <span className="max-w-[150px] truncate">
                  {activeSource
                    ? activeSource.label
                    : connectedSources.length > 0
                      ? `All Sources (${connectedSources.length})`
                      : 'No Sources'}
                </span>
                <ChevronDown size={13} className="text-[#687873] dark:text-[#A3AAAD]" />
              </button>

              {sourceMenuOpen && (
                <div
                  role="listbox"
                  aria-label="Active data source"
                  className="absolute right-0 top-[calc(100%+6px)] z-50 w-64 rounded-xl border border-[#E1E8E5] bg-white p-1.5 shadow-float dark:border-[#292F30] dark:bg-[#151819] dark:shadow-[0_12px_32px_rgba(0,0,0,0.6)]"
                >
                  <div className="px-2.5 py-1.5 text-[10px] font-semibold uppercase tracking-[0.08em] text-[#899791] dark:text-[#737B7E]">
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
                    className="flex w-full items-center justify-between rounded-lg px-2.5 py-2 text-left text-xs hover:bg-[#F7F9F8] dark:hover:bg-[#1B1F20]"
                  >
                    <span className="font-medium text-[#172421] dark:text-[#F2F4F5]">
                      All Connected Sources ({connectedSources.length})
                    </span>
                    {activeSourceId === 'all' && (
                      <Check size={14} className="text-[#0D9B78] dark:text-[#55BFA3]" />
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
                        className="flex w-full items-center gap-2 rounded-lg px-2.5 py-2 text-left text-xs hover:bg-[#F7F9F8] dark:hover:bg-[#1B1F20]"
                      >
                        {isFile ? (
                          <FileSpreadsheet
                            size={14}
                            className="shrink-0 text-[#168B61] dark:text-[#55B88A]"
                          />
                        ) : (
                          <Database
                            size={14}
                            className="shrink-0 text-[#0D9B78] dark:text-[#55BFA3]"
                          />
                        )}
                        <span className="min-w-0 flex-1 truncate font-medium text-[#3B4D48] dark:text-[#C8CFD1]">
                          {src.label}
                        </span>
                        {activeSourceId === src.id && (
                          <Check size={14} className="shrink-0 text-[#0D9B78] dark:text-[#55BFA3]" />
                        )}
                      </button>
                    );
                  })}
                  <div className="mt-1 border-t border-[#F1F5F3] pt-1 dark:border-[#292F30]">
                    <button
                      type="button"
                      onClick={() => {
                        setSourceMenuOpen(false);
                        navigate('sources');
                      }}
                      className="flex w-full items-center gap-1.5 rounded-lg px-2.5 py-1.5 text-xs font-semibold text-[#0D9B78] hover:bg-[#E2F5EF] dark:text-[#55BFA3] dark:hover:bg-[#55BFA3]/15"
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
                className="inline-flex items-center gap-1.5 rounded-lg border border-[#E1E8E5] bg-white px-2.5 py-1.5 text-xs font-medium text-[#3B4D48] transition-colors hover:border-[#CBD6D1] hover:bg-[#F7F9F8] dark:border-[#292F30] dark:bg-[#151819] dark:text-[#C8CFD1] dark:hover:border-[#363E40] dark:hover:bg-[#1B1F20]"
              >
                {modelBusy ? (
                  <LoaderCircle size={13} className="animate-spin text-[#0D9B78] dark:text-[#55BFA3]" />
                ) : (
                  <Zap size={13} className="text-[#0D9B78] dark:text-[#55BFA3]" />
                )}
                <span>{modelLabel}</span>
                <ChevronDown size={13} className="text-[#687873] dark:text-[#A3AAAD]" />
              </button>

              {modelOpen && (
                <div
                  role="listbox"
                  aria-label="Select AI model"
                  className="absolute right-0 top-[calc(100%+6px)] z-50 w-64 rounded-xl border border-[#E1E8E5] bg-white p-1.5 shadow-float dark:border-[#292F30] dark:bg-[#151819] dark:shadow-[0_12px_32px_rgba(0,0,0,0.6)]"
                >
                  <div className="px-2.5 py-1.5 text-[10px] font-semibold uppercase tracking-[0.08em] text-[#899791] dark:text-[#737B7E]">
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
                      className="flex w-full items-start gap-2.5 rounded-lg px-2.5 py-2 text-left hover:bg-[#F7F9F8] dark:hover:bg-[#1B1F20]"
                    >
                      <span className="mt-0.5 w-4 shrink-0 text-[#0D9B78] dark:text-[#55BFA3]">
                        {selectedProvider === option.provider && <Check size={14} />}
                      </span>
                      <span className="min-w-0 flex-1">
                        <span className="block text-xs font-semibold text-[#172421] dark:text-[#F2F4F5]">
                          {option.providerLabel}
                        </span>
                        <span className="mt-0.5 block truncate text-[11px] text-[#687873] dark:text-[#C8CFD1]">
                          {option.label}
                        </span>
                        <span className="mt-0.5 block text-[10px] text-[#899791] dark:text-[#737B7E]">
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
                        ? 'bg-[#A97928] dark:bg-[#D6A85C]'
                        : 'bg-[#0D9B78] dark:bg-[#55BFA3]',
                    )}
                  />
                )}
              </button>
              {notifOpen && (
                <div className="absolute right-0 top-[calc(100%+6px)] z-50 w-72 rounded-xl border border-[#E1E8E5] bg-white p-3 shadow-float dark:border-[#292F30] dark:bg-[#151819] dark:shadow-[0_12px_32px_rgba(0,0,0,0.6)]">
                  <div className="mb-2 flex items-center justify-between">
                    <span className="text-xs font-bold text-[#172421] dark:text-[#F2F4F5]">
                      Workspace Status
                    </span>
                    <Badge tone="good">Online</Badge>
                  </div>
                  <div className="space-y-2 text-xs">
                    <div className="rounded-lg border border-[#E1E8E5] bg-[#F7F9F8] p-2.5 dark:border-[#292F30] dark:bg-[#101213]">
                      <div className="font-semibold text-[#172421] dark:text-[#F2F4F5]">
                        Connected Data Sources
                      </div>
                      <p className="mt-0.5 text-[11px] text-[#687873] dark:text-[#A3AAAD]">
                        {overview?.connected_databases ?? 0} SQL databases ·{' '}
                        {overview?.loaded_sheets ?? 0} spreadsheet sheets ready
                      </p>
                    </div>
                    <div className="rounded-lg border border-[#E1E8E5] bg-[#F7F9F8] p-2.5 dark:border-[#292F30] dark:bg-[#101213]">
                      <div className="font-semibold text-[#172421] dark:text-[#F2F4F5]">
                        Verified Analysis Engine
                      </div>
                      <p className="mt-0.5 text-[11px] text-[#687873] dark:text-[#A3AAAD]">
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
                  '!border-[#B7E4D6] !bg-[#E2F5EF] !text-[#0D9B78] dark:!border-[#55BFA3]/40 dark:!bg-[#55BFA3]/15 dark:!text-[#55BFA3]',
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
              className="hidden h-8 w-8 items-center justify-center rounded-full border border-[#B7E4D6] bg-[#E2F5EF] text-xs font-bold text-[#0D9B78] dark:border-[#55BFA3]/35 dark:bg-[#55BFA3]/15 dark:text-[#55BFA3] sm:flex"
            >
              {initials(user.name)}
            </button>
          </div>
        </header>
        )}

        {/* Main Workspace Body */}
        <main
          className={
            hideShell
              ? 'min-w-0 flex-1'
              : cn(
                  'min-w-0 flex-1',
                  page === 'chat'
                    ? 'flex flex-col'
                    : 'mx-auto w-full max-w-[1320px] px-4 py-6 sm:px-6 lg:px-8',
                )
          }
        >
          {children}
        </main>
      </div>

      {/* Right Collapsible & Resizable Schema Explorer */}
      {!hideShell && (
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
      )}
    </div>
  );
}
