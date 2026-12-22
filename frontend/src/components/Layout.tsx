import { useEffect, useMemo, useRef, useState, type ReactNode } from 'react';
import {
  Bell,
  BookOpenText,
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
  Plus,
  Search,
  Settings as SettingsIcon,
  Trash2,
  X,
} from 'lucide-react';
import { type Chat, type ModelSelection, type Overview, type User } from '../lib/api';
import { cn, initials } from '../lib/utils';
import { Badge, CollapsibleDeleteItem } from './UI';
import { useDeleteCollapse } from '../lib/useDeleteCollapse';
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
  onModelChange?: (selection: ModelSelection) => Promise<void>;
  mobile: boolean;
  setMobile: (value: boolean) => void;
  activeSourceId: string;
  setActiveSourceId: (id: string) => void;
  sourceRevision?: number;
  schemaSidebarOpen?: boolean;
  setSchemaSidebarOpen?: (open: boolean) => void;
  onQuickPrompt?: (prompt: string) => void;
  hideShell?: boolean;
};

const navItems: Array<{ key: Page; label: string; Icon: typeof MessageSquareText }> = [
  { key: 'chat', label: 'Chats', Icon: MessageSquareText },
  { key: 'sources', label: 'Data sources', Icon: Database },
  { key: 'schema', label: 'Schema explorer', Icon: BookOpenText },
  { key: 'history', label: 'Query history', Icon: Clock },
  { key: 'settings', label: 'Settings', Icon: SettingsIcon },
];

const pageTitles: Record<Page, string> = {
  overview: 'Dashboard',
  chat: 'Chats',
  sources: 'Data sources',
  schema: 'Schema explorer',
  history: 'Query history',
  settings: 'Settings',
  email: 'Email reports',
};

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
  mobile,
  setMobile,
  activeSourceId,
  setActiveSourceId,
  hideShell = false,
}: Props) {
  const [sidebarCollapsed, setSidebarCollapsed] = useState(false);
  const [notifOpen, setNotifOpen] = useState(false);
  const [profileOpen, setProfileOpen] = useState(false);
  const [searchOpen, setSearchOpen] = useState(false);
  const [globalQuery, setGlobalQuery] = useState('');
  const [editingChatId, setEditingChatId] = useState<number | null>(null);
  const [editingTitle, setEditingTitle] = useState('');
  const chatDelete = useDeleteCollapse();

  const notifMenuRef = useRef<HTMLDivElement>(null);
  const profileMenuRef = useRef<HTMLDivElement>(null);
  const searchInputRef = useRef<HTMLInputElement>(null);

  const connectedSources = overview?.sources ?? [];
  const currentChat = chats.find(c => c.id === currentChatId);

  useEffect(() => {
    const outside = (event: MouseEvent) => {
      const target = event.target as Node;
      if (!notifMenuRef.current?.contains(target)) setNotifOpen(false);
      if (!profileMenuRef.current?.contains(target)) setProfileOpen(false);
    };
    const onKeyDown = (event: KeyboardEvent) => {
      if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === 'k') {
        event.preventDefault();
        setSearchOpen(prev => !prev);
        return;
      }
      if (event.key === 'Escape') {
        setNotifOpen(false);
        setProfileOpen(false);
        setSearchOpen(false);
      }
    };
    document.addEventListener('mousedown', outside);
    document.addEventListener('keydown', onKeyDown);
    return () => {
      document.removeEventListener('mousedown', outside);
      document.removeEventListener('keydown', onKeyDown);
    };
  }, []);

  useEffect(() => {
    if (searchOpen) {
      setGlobalQuery('');
      requestAnimationFrame(() => searchInputRef.current?.focus());
    }
  }, [searchOpen]);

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

  const searchResults = useMemo(() => {
    const q = globalQuery.trim().toLowerCase();
    const pages: Array<{ key: Page; label: string; Icon: typeof MessageSquareText }> = [
      { key: 'overview', label: 'Dashboard', Icon: LayoutDashboard },
      ...navItems,
      { key: 'email', label: 'Email reports', Icon: Mail },
    ];
    const matchedPages = q ? pages.filter(p => p.label.toLowerCase().includes(q)) : pages;
    const matchedChats = (q ? chats.filter(c => c.title.toLowerCase().includes(q)) : chats).slice(0, 6);
    const matchedSources = (
      q
        ? connectedSources.filter(
            s => s.label.toLowerCase().includes(q) || s.kind.toLowerCase().includes(q),
          )
        : connectedSources
    ).slice(0, 5);
    return { matchedPages, matchedChats, matchedSources };
  }, [globalQuery, chats, connectedSources]);

  const activeNavIndex =
    page === 'overview'
      ? 0
      : page === 'chat'
        ? 1
        : page === 'sources'
          ? 2
          : page === 'schema'
            ? 3
            : page === 'history'
              ? 4
              : 5;

  const renderSidebarContent = (collapsed: boolean) => (
    <div className="flex h-full flex-col bg-[#F6F2EA] dark:bg-[#141619]">
      {/* Brand Header */}
      <div
        className={cn(
          'flex h-14 shrink-0 items-center border-b border-[#D4CCBC] dark:border-[#2C3038]',
          collapsed ? 'justify-center px-2' : 'justify-between px-4',
        )}
      >
        <button
          type="button"
          onClick={() => navigate('overview')}
          className="flex min-w-0 items-center gap-2.5 text-left"
          title="Atlas — Dashboard"
        >
          <div className="flex h-8 w-8 shrink-0 items-center justify-center rounded bg-[#14213D] text-[#FAF7F2] dark:bg-[#FAF7F2] dark:text-[#0E0F11]">
            <Layers size={16} strokeWidth={2} />
          </div>
          {!collapsed && (
            <div className="min-w-0">
              <div className="truncate font-display text-[16px] font-bold tracking-[-0.015em] text-[#14213D] dark:text-[#FAF7F2]">
                Atlas
              </div>
              <div className="truncate text-[11px] font-medium text-[#3E4A63] dark:text-[#C5C9D0]">
                Data analyst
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
            <X size={16} strokeWidth={1.5} />
          </button>
        )}
      </div>

      {/* Primary Action */}
      <div className={cn('shrink-0 px-3 pt-3 pb-2', collapsed && 'px-2')}>
        <button
          type="button"
          onClick={newChat}
          title="New analysis"
          className={cn(
            'flex h-9 w-full items-center justify-center gap-2 rounded-full bg-[#14213D] text-[13px] font-semibold text-[#FAF7F2] transition-all duration-state-change ease-state-change hover:bg-[#1E3159] active:scale-[0.97] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[#7B5902]/45 dark:bg-[#FAF7F2] dark:text-[#0E0F11] dark:hover:bg-[#EDE7DC] dark:focus-visible:ring-[#EEC067]/50',
            collapsed ? 'px-0' : 'px-3.5',
          )}
        >
          <Plus size={16} strokeWidth={2} />
          {!collapsed && <span>New analysis</span>}
        </button>
      </div>

      {/* Scrollable Navigation + Conversations + Connected Sources */}
      <div className="min-h-0 flex-1 space-y-6 overflow-y-auto px-2.5 py-2">
        <nav className="relative space-y-0.5" aria-label="Main navigation">
          {/* Reference Interaction #2: Sidebar Tab Pill Glide */}
          <div
            aria-hidden="true"
            data-testid="sidebar-nav-pill"
            className="pointer-events-none absolute left-0 right-0 h-9 rounded border border-[#D4CCBC] bg-white shadow-xs transition-transform duration-tab-pill-glide ease-tab-pill-glide dark:border-[#2C3038] dark:bg-[#24272D] dark:shadow-none"
            style={{ transform: `translateY(${activeNavIndex * 38}px)` }}
          />
          <button
            type="button"
            onClick={() => navigate('overview')}
            title="Dashboard"
            className={cn(
              'nav-item',
              collapsed && 'justify-center px-2',
              page === 'overview' && 'nav-active',
            )}
          >
            <LayoutDashboard size={16} strokeWidth={1.6} className="shrink-0" />
            {!collapsed && <span className="flex-1 truncate">Dashboard</span>}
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
                <Icon size={16} strokeWidth={1.6} className="shrink-0" />
                {!collapsed && (
                  <>
                    <span className="flex-1 truncate">{label}</span>
                    {badgeCount !== null && badgeCount > 0 && (
                      <span
                        className={cn(
                          'rounded-full px-1.5 py-0.5 font-mono text-[10px] font-semibold tabular-nums',
                          key === 'sources'
                            ? 'bg-[#F7E6C4] text-[#412D00] dark:bg-[#3B2B08] dark:text-[#FFDEA4]'
                            : 'bg-[#E6DFD0] text-[#3E4A63] dark:bg-[#1C1E22] dark:text-[#C5C9D0]',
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
          <div className="border-t border-[#D4CCBC] pt-3 dark:border-[#2C3038]">
            <div className="mb-2 flex items-center justify-between px-2.5">
              <span className="text-[11px] font-semibold uppercase tracking-[0.05em] text-[#3E4A63] dark:text-[#C5C9D0]">
                Recent chats
              </span>
              {chats.length > 6 && (
                <button
                  type="button"
                  onClick={() => navigate('history')}
                  className="text-[11px] font-semibold text-[#7B5902] hover:underline dark:text-[#EEC067]"
                >
                  View all
                </button>
              )}
            </div>
            {!chats.length ? (
              <p className="px-2.5 py-1.5 text-xs text-[#6E778C] dark:text-[#8B919E]">
                No conversations yet
              </p>
            ) : (
              <div className="space-y-0.5">
                {chats.slice(0, 7).map(chat => {
                  const isCurrent = currentChatId === chat.id && page === 'chat';
                  if (editingChatId === chat.id) {
                    return (
                      <form
                        key={chat.id}
                        noValidate
                        onSubmit={e => {
                          e.preventDefault();
                          if (!editingTitle.trim()) return;
                          void submitRename(chat.id);
                        }}
                        className="px-2 py-1"
                      >
                        <input
                          autoFocus
                          aria-label="Rename conversation"
                          aria-invalid={!editingTitle.trim() ? true : undefined}
                          value={editingTitle}
                          onChange={e => setEditingTitle(e.target.value)}
                          onBlur={() => void submitRename(chat.id)}
                          className={`w-full rounded-sm border bg-white px-2 py-1 text-xs text-[#14213D] dark:bg-[#181A1E] dark:text-[#FAF7F2] ${
                            !editingTitle.trim()
                              ? 'border-[#BA1A1A] dark:border-[#FFB4AB]'
                              : 'border-[#7B5902] dark:border-[#EEC067]'
                          }`}
                        />
                        {!editingTitle.trim() && (
                          <p role="alert" className="mt-0.5 text-[10.5px] font-medium text-[#BA1A1A] dark:text-[#FFB4AB]">
                            Title cannot be empty.
                          </p>
                        )}
                      </form>
                    );
                  }
                  return (
                    <CollapsibleDeleteItem key={chat.id} collapsing={chatDelete.isCollapsing(chat.id)}>
                      <div
                        className={cn(
                          'group flex h-8 items-center rounded pr-1 transition-colors duration-state-change',
                          isCurrent
                            ? 'bg-[#D9E2FF] font-semibold text-[#0D1B36] dark:bg-[#262A32] dark:text-[#EDF0FF]'
                            : 'text-[#3E4A63] hover:bg-[#EFE9DD] hover:text-[#14213D] dark:text-[#C5C9D0] dark:hover:bg-[#1C1E22] dark:hover:text-[#FAF7F2]',
                        )}
                      >
                        <button
                          type="button"
                          onClick={() => {
                            openChat(chat.id);
                            setMobile(false);
                          }}
                          className="flex min-w-0 flex-1 items-center gap-2 pl-2.5 text-left text-xs"
                        >
                          <MessageSquareText
                            size={14}
                            strokeWidth={1.5}
                            className={cn(
                              'shrink-0',
                              isCurrent
                                ? 'text-[#14213D] dark:text-[#EEC067]'
                                : 'text-[#6E778C] dark:text-[#8B919E]',
                            )}
                          />
                          <span className="min-w-0 flex-1 truncate">{chat.title}</span>
                        </button>
                        <button
                          type="button"
                          onClick={() => {
                            setEditingChatId(chat.id);
                            setEditingTitle(chat.title);
                          }}
                          title="Rename chat"
                          aria-label={`Rename ${chat.title}`}
                          className="rounded-full p-1 text-[#6E778C] opacity-0 transition-opacity hover:text-[#14213D] group-hover:opacity-100 dark:text-[#8B919E] dark:hover:text-[#FAF7F2]"
                        >
                          <Edit3 size={12} strokeWidth={1.5} />
                        </button>
                        <button
                          type="button"
                          disabled={chatDelete.isDeleting(chat.id)}
                          onClick={() =>
                            void chatDelete.runDelete(
                              String(chat.id),
                              async () => {},
                              () => deleteChat(chat.id),
                            )
                          }
                          title="Delete chat"
                          aria-label={`Delete ${chat.title}`}
                          className="rounded-full p-1 text-[#6E778C] opacity-0 transition-opacity hover:text-[#BA1A1A] group-hover:opacity-100 disabled:opacity-40 dark:text-[#8B919E] dark:hover:text-[#FFB4AB]"
                        >
                          <Trash2 size={12} strokeWidth={1.5} />
                        </button>
                      </div>
                    </CollapsibleDeleteItem>
                  );
                })}
              </div>
            )}
          </div>
        )}

        {/* Connected Sources */}
        <div className="border-t border-[#D4CCBC] pt-3 dark:border-[#2C3038]">
          {!collapsed && (
            <div className="mb-2 flex items-center justify-between px-2.5">
              <span className="text-[11px] font-semibold uppercase tracking-[0.05em] text-[#3E4A63] dark:text-[#C5C9D0]">
                Data sources
              </span>
              <button
                type="button"
                onClick={() => navigate('sources')}
                className="text-[11px] font-semibold text-[#7B5902] hover:underline dark:text-[#EEC067]"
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
                className="flex w-full items-center gap-2 rounded-full border border-dashed border-[#D4CCBC] bg-white px-3 py-1.5 text-left text-xs text-[#3E4A63] transition-colors hover:border-[#7B5902] hover:text-[#7B5902] dark:border-[#2C3038] dark:bg-[#181A1E] dark:text-[#C5C9D0] dark:hover:border-[#EEC067] dark:hover:text-[#EEC067]"
              >
                <Plus size={14} strokeWidth={1.5} />
                <span>Connect source</span>
              </button>
            )
          ) : (
            <div className="space-y-1">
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
                      'flex h-8 w-full items-center gap-2 rounded px-2.5 text-left text-xs transition-colors duration-state-change',
                      collapsed && 'justify-center px-2',
                      isSelected
                        ? 'bg-[#D9E2FF] font-semibold text-[#0D1B36] dark:bg-[#262A32] dark:text-[#EDF0FF]'
                        : 'bg-[#EFE9DD]/70 text-[#14213D] hover:bg-[#E6DFD0] dark:bg-[#1C1E22] dark:text-[#FAF7F2] dark:hover:bg-[#24272D]',
                    )}
                  >
                    <span className="relative flex shrink-0 items-center">
                      {isFile ? (
                        <FileSpreadsheet size={14} strokeWidth={1.6} />
                      ) : (
                        <Database size={14} strokeWidth={1.6} />
                      )}
                      <span className="absolute -bottom-0.5 -right-0.5 h-1.5 w-1.5 rounded-full bg-[#166534] ring-1 ring-[#F6F2EA] dark:bg-[#4ADE80] dark:ring-[#141619]" />
                    </span>
                    {!collapsed && (
                      <>
                        <span className="min-w-0 flex-1 truncate">{source.label}</span>
                        <span className="font-mono text-[10px] text-[#3E4A63] dark:text-[#C5C9D0]">
                          {isFile ? 'sheet' : source.kind}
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

      {/* Bottom User Profile & Origin-Aware Dropdown */}
      <div
        className="relative shrink-0 border-t border-[#D4CCBC] p-2.5 dark:border-[#2C3038]"
        ref={profileMenuRef}
      >
        <button
          type="button"
          onClick={() => setProfileOpen(v => !v)}
          className={cn(
            'flex w-full items-center gap-2.5 rounded-full p-1.5 text-left transition-colors duration-state-change hover:bg-[#EFE9DD] dark:hover:bg-[#1C1E22]',
            collapsed && 'justify-center',
          )}
          aria-expanded={profileOpen}
          aria-label="User account menu"
        >
          <div className="flex h-8 w-8 shrink-0 items-center justify-center rounded-full bg-[#14213D] text-xs font-semibold text-[#FAF7F2] dark:bg-[#FAF7F2] dark:text-[#0E0F11]">
            {initials(user.name)}
          </div>
          {!collapsed && (
            <>
              <div className="min-w-0 flex-1">
                <p className="truncate text-xs font-semibold text-[#14213D] dark:text-[#FAF7F2]">
                  {user.name}
                </p>
                <p className="truncate text-[11px] text-[#3E4A63] dark:text-[#C5C9D0]">
                  {user.email}
                </p>
              </div>
              <ChevronDown size={14} strokeWidth={1.5} className="mr-1 shrink-0 text-[#6E778C] dark:text-[#8B919E]" />
            </>
          )}
        </button>

        <div
          data-open={profileOpen ? 'true' : 'false'}
          style={{ transformOrigin: 'bottom left' }}
          className="origin-menu absolute bottom-[calc(100%+6px)] left-2.5 right-2.5 z-50 min-w-[216px] rounded-md border border-[#D4CCBC] bg-white p-1.5 shadow-float dark:border-[#2C3038] dark:bg-[#1C1E22] dark:shadow-[0_12px_28px_rgba(8,14,33,0.65)]"
        >
          <div className="border-b border-[#D4CCBC] px-3 py-2 dark:border-[#2C3038]">
            <p className="truncate text-xs font-semibold text-[#14213D] dark:text-[#FAF7F2]">
              {user.name}
            </p>
            <p className="truncate text-[11px] text-[#3E4A63] dark:text-[#C5C9D0]">{user.email}</p>
          </div>
          <div className="py-1">
            <button
              type="button"
              onClick={() => {
                setProfileOpen(false);
                navigate('settings');
              }}
              className="flex w-full items-center gap-2 rounded px-3 py-1.5 text-xs font-medium text-[#14213D] transition-colors hover:bg-[#F6F2EA] dark:text-[#FAF7F2] dark:hover:bg-[#24272D]"
            >
              <SettingsIcon size={14} strokeWidth={1.5} className="text-[#3E4A63] dark:text-[#C5C9D0]" />
              Settings
            </button>
            <button
              type="button"
              onClick={() => {
                setProfileOpen(false);
                navigate('email');
              }}
              className="flex w-full items-center gap-2 rounded px-3 py-1.5 text-xs font-medium text-[#14213D] transition-colors hover:bg-[#F6F2EA] dark:text-[#FAF7F2] dark:hover:bg-[#24272D]"
            >
              <Mail size={14} strokeWidth={1.5} className="text-[#3E4A63] dark:text-[#C5C9D0]" />
              Email reports
            </button>
          </div>
          <div className="border-t border-[#D4CCBC] pt-1 dark:border-[#2C3038]">
            <button
              type="button"
              onClick={() => {
                setProfileOpen(false);
                logout();
              }}
              className="flex w-full items-center gap-2 rounded px-3 py-1.5 text-xs font-semibold text-[#BA1A1A] transition-colors hover:bg-[#FFDAD6] dark:text-[#FFB4AB] dark:hover:bg-[#4A1519]"
            >
              <LogOut size={14} strokeWidth={1.5} />
              Sign out
            </button>
          </div>
        </div>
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
          : 'flex min-h-screen bg-[#FCF9F4] text-[#14213D] transition-colors duration-150 dark:bg-[#0E0F11] dark:text-[#FAF7F2]'
      }
    >
      {/* Desktop Left Sidebar */}
      {!hideShell && (
        <aside
          className={cn(
            'sticky top-0 hidden h-screen shrink-0 border-r border-[#D4CCBC] bg-[#F6F2EA] transition-[width] duration-tab-pill-glide ease-tab-pill-glide dark:border-[#2C3038] dark:bg-[#141619] lg:block',
            sidebarCollapsed ? 'w-[64px]' : 'w-[256px]',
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
            className="absolute inset-0 bg-[#14213D]/40 transition-opacity duration-skeleton-handoff dark:bg-[#080E21]/70"
          />
          <aside className="relative h-full w-[264px] border-r border-[#D4CCBC] bg-[#F6F2EA] shadow-float dark:border-[#2C3038] dark:bg-[#141619]">
            {renderSidebarContent(false)}
          </aside>
        </div>
      )}

      {/* Central Workspace Column */}
      <div className="flex min-w-0 flex-1 flex-col">
        {/* Top Navigation Bar — navigation & global utilities only */}
        {!hideShell && (
          <header className="sticky top-0 z-30 flex h-14 shrink-0 items-center justify-between gap-3 border-b border-[#D4CCBC] bg-[#FCF9F4]/95 px-4 backdrop-blur-xs transition-colors duration-150 dark:border-[#2C3038] dark:bg-[#141619]/95 lg:px-6">
            {/* Left: Sidebar Toggle + Breadcrumbs */}
            <div className="flex min-w-0 items-center gap-2">
              <button
                type="button"
                onClick={() => setMobile(true)}
                aria-label="Open menu"
                className="icon-button lg:hidden"
              >
                <Menu size={16} strokeWidth={1.6} />
              </button>
              <button
                type="button"
                onClick={() => setSidebarCollapsed(v => !v)}
                aria-label={sidebarCollapsed ? 'Expand sidebar' : 'Collapse sidebar'}
                title={sidebarCollapsed ? 'Expand sidebar' : 'Collapse sidebar'}
                className="icon-button hidden lg:inline-flex"
              >
                {sidebarCollapsed ? (
                  <PanelLeftOpen size={16} strokeWidth={1.6} />
                ) : (
                  <PanelLeftClose size={16} strokeWidth={1.6} />
                )}
              </button>

              <nav aria-label="Breadcrumb" className="flex min-w-0 items-center gap-1.5 text-xs">
                <button
                  type="button"
                  onClick={() => navigate('overview')}
                  className="font-semibold text-[#3E4A63] transition-colors hover:text-[#14213D] dark:text-[#C5C9D0] dark:hover:text-[#FAF7F2]"
                >
                  Atlas
                </button>
                <ChevronRight size={13} strokeWidth={1.5} className="shrink-0 text-[#B8AF9D] dark:text-[#3C424D]" />
                <span
                  className={cn(
                    'truncate font-semibold',
                    page === 'chat' && currentChat
                      ? 'text-[#3E4A63] dark:text-[#C5C9D0]'
                      : 'text-[#14213D] dark:text-[#FAF7F2]',
                  )}
                >
                  {pageTitles[page]}
                </span>
                {page === 'chat' && (
                  <>
                    <ChevronRight size={13} strokeWidth={1.5} className="shrink-0 text-[#B8AF9D] dark:text-[#3C424D]" />
                    <span className="max-w-[180px] truncate font-semibold text-[#14213D] dark:text-[#FAF7F2] sm:max-w-[260px]">
                      {currentChat ? currentChat.title : 'New analysis'}
                    </span>
                  </>
                )}
              </nav>
            </div>

            {/* Right: Theme Toggle (Squash) + Origin-Aware Notifications */}
            <div className="flex shrink-0 items-center gap-2.5">
              {chatGenerating && page !== 'chat' && (
                <button
                  type="button"
                  onClick={() => navigate('chat')}
                  className="inline-flex h-8 items-center gap-1.5 rounded-full border border-[#E5C98B] bg-[#F7E6C4] px-3 text-xs font-semibold text-[#412D00] transition-colors hover:bg-[#EFE0BC] dark:border-[#6B5014] dark:bg-[#3B2B08] dark:text-[#FFDEA4]"
                >
                  <LoaderCircle size={13} strokeWidth={1.75} className="animate-spin" />
                  <span className="hidden sm:inline">Analysis running</span>
                </button>
              )}

              {/* Light / Dark Mode Theme Control (Toggle Squash) */}
              <ThemeToggle />

              {/* Origin-Aware Notifications Popover */}
              <div className="relative" ref={notifMenuRef}>
                <button
                  type="button"
                  onClick={() => setNotifOpen(v => !v)}
                  aria-label="Workspace notifications"
                  aria-expanded={notifOpen}
                  title="Workspace status"
                  className="icon-button relative border border-transparent hover:border-[#D4CCBC] dark:hover:border-[#2C3038]"
                >
                  <Bell size={16} strokeWidth={1.6} />
                  {(chatGenerating || schemaErrorsCount > 0) && (
                    <span
                      className={cn(
                        'absolute right-1.5 top-1.5 h-1.5 w-1.5 rounded-full',
                        schemaErrorsCount > 0
                          ? 'bg-[#BA1A1A] dark:bg-[#FFB4AB]'
                          : 'bg-[#7B5902] dark:bg-[#EEC067]',
                      )}
                    />
                  )}
                </button>
                <div
                  data-open={notifOpen ? 'true' : 'false'}
                  style={{ transformOrigin: 'top right' }}
                  className="origin-menu absolute right-0 top-[calc(100%+6px)] z-50 w-72 rounded-md border border-[#D4CCBC] bg-white p-3 shadow-float dark:border-[#2C3038] dark:bg-[#1C1E22] dark:shadow-[0_12px_28px_rgba(8,14,33,0.65)]"
                >
                  <div className="mb-2.5 flex items-center justify-between">
                    <span className="text-xs font-semibold text-[#14213D] dark:text-[#FAF7F2]">
                      Workspace status
                    </span>
                    <Badge tone="good">Online</Badge>
                  </div>
                  <div className="space-y-2 text-xs">
                    <div className="rounded border border-[#D4CCBC] bg-[#F6F2EA] p-2.5 dark:border-[#2C3038] dark:bg-[#181A1E]">
                      <div className="font-semibold text-[#14213D] dark:text-[#FAF7F2]">
                        Connected data sources
                      </div>
                      <p className="mt-0.5 text-[11px] tabular-nums text-[#3E4A63] dark:text-[#C5C9D0]">
                        {overview?.connected_databases ?? 0} SQL databases ·{' '}
                        {overview?.loaded_sheets ?? 0} spreadsheet sheets ready
                      </p>
                    </div>
                    <div className="rounded border border-[#D4CCBC] bg-[#F6F2EA] p-2.5 dark:border-[#2C3038] dark:bg-[#181A1E]">
                      <div className="font-semibold text-[#14213D] dark:text-[#FAF7F2]">
                        Verified query engine
                      </div>
                      <p className="mt-0.5 text-[11px] text-[#3E4A63] dark:text-[#C5C9D0]">
                        Read-only SQL validation and grounded interpretation active
                      </p>
                    </div>
                  </div>
                </div>
              </div>

              {/* Top-right Circular User Profile Avatar */}
              <button
                type="button"
                onClick={() => navigate('settings')}
                title={`${user.name} — Settings`}
                aria-label={`${user.name} — Settings`}
                className="flex h-8 w-8 items-center justify-center rounded-full bg-[#14213D] text-xs font-semibold text-[#FAF7F2] transition-transform duration-state-change hover:opacity-90 active:scale-95 dark:bg-[#FAF7F2] dark:text-[#0E0F11]"
              >
                {initials(user.name)}
              </button>
            </div>
          </header>
        )}

        {/* Main Workspace Body (preserve element position when hideShell toggles!) */}
        <main
          className={
            hideShell
              ? 'min-w-0 flex-1'
              : cn(
                  'min-w-0 flex-1',
                  page === 'chat'
                    ? 'flex flex-col'
                    : 'mx-auto w-full max-w-[1400px] px-4 py-6 sm:px-6 lg:px-8',
                )
          }
        >
          {children}
        </main>
      </div>

      {/* Global Search / Command Dialog (accessible via Ctrl+K / Cmd+K) */}
      {!hideShell && searchOpen && (
        <div
          className="fixed inset-0 z-[70] flex items-start justify-center bg-black/55 px-4 pt-[12vh]"
          onMouseDown={e => {
            if (e.target === e.currentTarget) setSearchOpen(false);
          }}
        >
          <div
            role="dialog"
            aria-modal="true"
            aria-label="Global workspace search"
            className="w-full max-w-lg overflow-hidden rounded-2xl border border-[#E1E8E5] bg-white shadow-float dark:border-[#292F30] dark:bg-[#151819] dark:shadow-[0_20px_48px_rgba(0,0,0,0.65)]"
          >
            <div className="flex items-center gap-2.5 border-b border-[#E1E8E5] px-4 py-3 dark:border-[#292F30]">
              <Search size={16} strokeWidth={1.5} className="shrink-0 text-[#687873] dark:text-[#9AA3A0]" />
              <input
                ref={searchInputRef}
                type="text"
                value={globalQuery}
                onChange={e => setGlobalQuery(e.target.value)}
                placeholder="Jump to page, conversation, or data source"
                className="w-full bg-transparent text-[13px] text-[#172421] placeholder:text-[#899791] focus:outline-none dark:text-[#F1F3F2] dark:placeholder:text-[#6E7875]"
              />
              <kbd className="kbd-cap rounded-full px-2">Esc</kbd>
            </div>

            <div className="max-h-[380px] overflow-y-auto p-2">
              <button
                type="button"
                onClick={() => {
                  setSearchOpen(false);
                  newChat();
                }}
                className="flex w-full items-center gap-2.5 rounded-xl px-3 py-2 text-left text-xs font-medium text-[#0D9B78] transition-colors hover:bg-[#E6F5F0] dark:text-[#55BFA3] dark:hover:bg-[#192B27]"
              >
                <Plus size={15} strokeWidth={1.5} />
                <span>Start new analysis</span>
              </button>

              {searchResults.matchedPages.length > 0 && (
                <div className="mt-2">
                  <div className="px-3 py-1 text-[11px] font-medium text-[#687873] dark:text-[#9AA3A0]">
                    Workspace
                  </div>
                  {searchResults.matchedPages.map(({ key, label, Icon }) => (
                    <button
                      key={key}
                      type="button"
                      onClick={() => {
                        setSearchOpen(false);
                        navigate(key);
                      }}
                      className="flex w-full items-center gap-2.5 rounded-xl px-3 py-2 text-left text-xs text-[#172421] transition-colors hover:bg-[#F1F5F3] dark:text-[#F1F3F2] dark:hover:bg-[#1B1F20]"
                    >
                      <Icon size={15} strokeWidth={1.5} className="text-[#687873] dark:text-[#9AA3A0]" />
                      <span className="flex-1 truncate">{label}</span>
                      {page === key && (
                        <span className="text-[11px] text-[#0D9B78] dark:text-[#55BFA3]">Current</span>
                      )}
                    </button>
                  ))}
                </div>
              )}

              {searchResults.matchedChats.length > 0 && (
                <div className="mt-2 border-t border-[#E1E8E5] pt-2 dark:border-[#292F30]">
                  <div className="px-3 py-1 text-[11px] font-medium text-[#687873] dark:text-[#9AA3A0]">
                    Recent chats
                  </div>
                  {searchResults.matchedChats.map(chat => (
                    <button
                      key={chat.id}
                      type="button"
                      onClick={() => {
                        setSearchOpen(false);
                        openChat(chat.id);
                      }}
                      className="flex w-full items-center gap-2.5 rounded-xl px-3 py-2 text-left text-xs text-[#172421] transition-colors hover:bg-[#F1F5F3] dark:text-[#F1F3F2] dark:hover:bg-[#1B1F20]"
                    >
                      <MessageSquareText size={14} strokeWidth={1.5} className="shrink-0 text-[#687873] dark:text-[#9AA3A0]" />
                      <span className="min-w-0 flex-1 truncate">{chat.title}</span>
                    </button>
                  ))}
                </div>
              )}

              {searchResults.matchedSources.length > 0 && (
                <div className="mt-2 border-t border-[#E1E8E5] pt-2 dark:border-[#292F30]">
                  <div className="px-3 py-1 text-[11px] font-medium text-[#687873] dark:text-[#9AA3A0]">
                    Connected sources
                  </div>
                  {searchResults.matchedSources.map(src => (
                    <button
                      key={src.id}
                      type="button"
                      onClick={() => {
                        setSearchOpen(false);
                        setActiveSourceId(src.id);
                        navigate('schema');
                      }}
                      className="flex w-full items-center gap-2.5 rounded-xl px-3 py-2 text-left text-xs text-[#172421] transition-colors hover:bg-[#F1F5F3] dark:text-[#F1F3F2] dark:hover:bg-[#1B1F20]"
                    >
                      <Database size={14} strokeWidth={1.5} className="shrink-0 text-[#687873] dark:text-[#9AA3A0]" />
                      <span className="min-w-0 flex-1 truncate">{src.label}</span>
                      <span className="font-mono text-[10px] text-[#899791] dark:text-[#6E7875]">
                        {src.kind}
                      </span>
                    </button>
                  ))}
                </div>
              )}

              {searchResults.matchedPages.length === 0 &&
                searchResults.matchedChats.length === 0 &&
                searchResults.matchedSources.length === 0 && (
                  <p className="px-3 py-6 text-center text-xs text-[#687873] dark:text-[#9AA3A0]">
                    No matching pages, conversations, or data sources
                  </p>
                )}
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
