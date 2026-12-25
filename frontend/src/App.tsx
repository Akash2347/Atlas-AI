import { Component, Suspense, lazy, type ReactNode, useCallback, useEffect, useState } from 'react';
import { LoaderCircle } from 'lucide-react';
import { Toaster, toast } from 'sonner';
import type { Chat, ModelSelection, Overview, User } from './lib/api';
import { api } from './lib/api';
import { DEFAULT_ERROR_MESSAGE, sanitizeErrorMessage } from './lib/errorSanitizer';
import { chatRuntime } from './lib/chatRuntime';
import { clearSchemaClientCache } from './lib/schemaCache';
import { ThemeProvider, useTheme } from './lib/theme';
import type { Page } from './components/Layout';
import Layout from './components/Layout';
import Auth from './pages/Auth';
import ChatPage from './pages/Chat';

const Home = lazy(() => import('./pages/Overview'));
const Sources = lazy(() => import('./pages/Sources'));
const Schema = lazy(() => import('./pages/Schema'));
const Email = lazy(() => import('./pages/Email'));
const History = lazy(() => import('./pages/History'));
const Settings = lazy(() => import('./pages/Settings'));
const AdminPanel = lazy(() => import('./pages/AdminPanel'));

export const TOAST_AUTO_DISMISS_MS = 1500;

export function resolvePageFromPathname(pathname: string): Page {
  const clean = (pathname || '/').replace(/\/+$/, '') || '/';
  if (clean === '/admin' || clean.startsWith('/admin/')) return 'admin';
  if (clean === '/overview') return 'overview';
  if (clean === '/sources') return 'sources';
  if (clean === '/schema') return 'schema';
  if (clean === '/history') return 'history';
  if (clean === '/settings') return 'settings';
  if (clean === '/email') return 'email';
  return 'chat';
}

export function pathForPage(page: Page): string {
  return page === 'chat' ? '/chat' : `/${page}`;
}

function ThemedToaster() {
  const { theme } = useTheme();
  return (
    <Toaster
      richColors
      position="top-right"
      theme={theme}
      closeButton
      duration={TOAST_AUTO_DISMISS_MS}
      toastOptions={{ duration: TOAST_AUTO_DISMISS_MS }}
    />
  );
}

class AppErrorBoundary extends Component<{ children: ReactNode }, { hasError: boolean }> {
  state = { hasError: false };
  static getDerivedStateFromError() {
    return { hasError: true };
  }
  componentDidCatch() {
    // Keep UI safe; never render raw exception messages or stack traces.
  }
  render() {
    if (this.state.hasError) {
      return (
        <div className="flex min-h-screen flex-col items-center justify-center gap-4 bg-[#F7F9F8] px-4 text-center dark:bg-[#0B0D0E]">
          <div className="max-w-md rounded-xl border border-[#E1E8E5] bg-white p-6 shadow-xs dark:border-[#292F30] dark:bg-[#151819] dark:shadow-none">
            <h1 className="font-display text-lg font-semibold text-[#172421] dark:text-[#F1F3F2]">
              Something went wrong
            </h1>
            <p className="mt-2 text-[13px] text-[#687873] dark:text-[#9AA3A0]">
              {DEFAULT_ERROR_MESSAGE}
            </p>
            <button
              type="button"
              onClick={() => window.location.reload()}
              className="btn-primary mt-4"
            >
              Reload Atlas
            </button>
          </div>
        </div>
      );
    }
    return this.props.children;
  }
}

export default function App() {
  const [user, setUser] = useState<User | null>(null);
  const [initializing, setInitializing] = useState(true);
  const [page, setPage] = useState<Page>(() =>
    typeof window !== 'undefined' ? resolvePageFromPathname(window.location.pathname) : 'chat',
  );
  const [mobileMenu, setMobileMenu] = useState(false);
  const [chatGenerating, setChatGenerating] = useState(false);
  const [chatSession, setChatSession] = useState(0);
  const [overview, setOverview] = useState<Overview | null>(null);
  const [chats, setChats] = useState<Chat[]>([]);
  const [chatId, setChatId] = useState<number | null>(null);
  const [sourceRevision, setSourceRevision] = useState(0);
  const [activeSourceId, setActiveSourceId] = useState<string>('');
  const [plainViewActive, setPlainViewActive] = useState(false);
  const [initialPrompt, setInitialPrompt] = useState<string | undefined>();

  const refreshOverview = useCallback(async () => {
    try {
      setOverview(await api.overview());
    } catch {
      /* optional overview for offline mode */
    }
  }, []);

  const refreshChats = useCallback(async () => {
    try {
      setChats(await api.chats());
    } catch {
      /* auth may have expired */
    }
  }, []);

  useEffect(() => {
    if (typeof window === 'undefined') return;
    const onPopState = () => {
      const next = resolvePageFromPathname(window.location.pathname);
      const isAdmin = Boolean(user?.is_admin || user?.is_platform_admin || user?.is_org_admin);
      if (next === 'admin' && user && !isAdmin) {
        window.history.replaceState(null, '', '/chat');
        setPage('chat');
        return;
      }
      setPage(next);
    };
    window.addEventListener('popstate', onPopState);
    return () => window.removeEventListener('popstate', onPopState);
  }, [user]);

  useEffect(() => {
    if (!user) return;
    const isAdmin = Boolean(user.is_admin || user.is_platform_admin || user.is_org_admin);
    if (page === 'admin' && !isAdmin) {
      setPage('chat');
      if (typeof window !== 'undefined') {
        window.history.replaceState(null, '', '/chat');
      }
    }
  }, [user, page]);

  useEffect(() => {
    api
      .me()
      .then(response => setUser(response.user))
      .catch(() => setUser(null))
      .finally(() => setInitializing(false));
  }, []);

  useEffect(() => {
    if (user) {
      void refreshOverview();
      void refreshChats();
    } else {
      setOverview(null);
      setChats([]);
    }
  }, [user, refreshOverview, refreshChats]);

  // Real-time per-user SSE stream for instant datasource revocation & permission updates
  useEffect(() => {
    if (!user || typeof window === 'undefined' || typeof EventSource === 'undefined') return;
    const es = new EventSource('/api/events/stream', { withCredentials: true });
    const onRevoked = (ev: MessageEvent) => {
      try {
        const data = JSON.parse(ev.data || '{}') as {
          resource_name?: string;
          source_ids?: string[];
        };
        const revokedIds = Array.isArray(data.source_ids) ? data.source_ids : [];
        clearSchemaClientCache();
        setActiveSourceId(current => (revokedIds.includes(current) ? '' : current));
        setSourceRevision(r => r + 1);
        void refreshOverview();
        toast.error(
          data.resource_name
            ? `Access to ${data.resource_name} was revoked by an administrator.`
            : 'Access to a data source was revoked by an administrator.',
        );
      } catch {
        clearSchemaClientCache();
        setSourceRevision(r => r + 1);
        void refreshOverview();
      }
    };
    const onPermUpdated = () => {
      clearSchemaClientCache();
      setSourceRevision(r => r + 1);
      void refreshOverview();
    };
    es.addEventListener('resource_revoked', onRevoked as EventListener);
    es.addEventListener('permissions_updated', onPermUpdated as EventListener);
    return () => {
      es.removeEventListener('resource_revoked', onRevoked as EventListener);
      es.removeEventListener('permissions_updated', onPermUpdated as EventListener);
      es.close();
    };
  }, [user, refreshOverview]);

  useEffect(() => {
    const sources = overview?.sources ?? [];
    if (sources.length === 0) {
      if (activeSourceId !== '') setActiveSourceId('');
      return;
    }
    if (!activeSourceId || activeSourceId === 'all' || !sources.some(s => s.id === activeSourceId)) {
      setActiveSourceId(sources[0].id);
    }
  }, [overview?.sources, activeSourceId]);

  const login = (next: User) => {
    setChatGenerating(false);
    setChatSession(x => x + 1);
    setUser(next);
    const requestedPage =
      typeof window !== 'undefined' ? resolvePageFromPathname(window.location.pathname) : 'chat';
    const isAdmin = Boolean(next.is_admin || next.is_platform_admin || next.is_org_admin);
    const landing: Page = requestedPage === 'admin' && !isAdmin ? 'chat' : requestedPage;
    setPage(landing);
    if (typeof window !== 'undefined' && requestedPage === 'admin' && !isAdmin) {
      window.history.replaceState(null, '', '/chat');
    }
    setChatId(null);
    setChats([]);
    setOverview(null);
  };

  const logout = async () => {
    try {
      await api.logout();
    } catch {
      /* local logout is still allowed */
    }
    chatRuntime.resetOnLogout();
    clearSchemaClientCache();
    setChatGenerating(false);
    setUser(null);
    setChatId(null);
    setOverview(null);
    setChats([]);
    setPage('chat');
    if (typeof window !== 'undefined') {
      window.history.replaceState(null, '', '/');
    }
  };

  const newChat = () => {
    // Do not cancel an in-flight background query when starting a fresh view.
    chatRuntime.clearSettledJob();
    setChatId(null);
    setInitialPrompt(undefined);
    setPage('chat');
    if (typeof window !== 'undefined' && window.location.pathname !== '/chat') {
      window.history.pushState(null, '', '/chat');
    }
    setMobileMenu(false);
  };

  const openChat = (id: number) => {
    setChatId(id);
    setInitialPrompt(undefined);
    setPage('chat');
    if (typeof window !== 'undefined' && window.location.pathname !== '/chat') {
      window.history.pushState(null, '', '/chat');
    }
    setMobileMenu(false);
  };

  const renameChat = async (id: number, title: string) => {
    try {
      await api.renameChat(id, title);
      await refreshChats();
    } catch (err) {
      toast.error(sanitizeErrorMessage(err, 'default'));
    }
  };

  const onChatCreated = (id: number) => {
    setChatId(id);
    void refreshOverview();
    void refreshChats();
  };

  const deleteChat = async (id: number) => {
    if (!window.confirm('Delete this conversation and all of its messages?')) return;
    try {
      await api.deleteChat(id);
      if (chatId === id) setChatId(null);
      void refreshChats();
      void refreshOverview();
    } catch (err) {
      toast.error(sanitizeErrorMessage(err, 'default'));
    }
  };

  const onSourceChange = () => {
    setSourceRevision(r => r + 1);
    void refreshOverview();
  };

  const changeModel = async (selection: ModelSelection) => {
    const saved = await api.setModel(selection);
    const confirmed = await api.model().catch(() => saved);
    setOverview(current =>
      current
        ? {
            ...current,
            provider: confirmed.provider,
            model: confirmed.model,
            models: { ...current.models, sql: confirmed },
          }
        : current,
    );
    void refreshOverview();
  };

  const navigate = (next: Page) => {
    const isAdmin = Boolean(user?.is_admin || user?.is_platform_admin || user?.is_org_admin);
    if (next === 'admin' && !isAdmin) {
      setPage('chat');
      if (typeof window !== 'undefined') {
        window.history.replaceState(null, '', '/chat');
      }
      setMobileMenu(false);
      return;
    }
    setPage(next);
    if (typeof window !== 'undefined') {
      const targetPath = pathForPage(next);
      const currentPath = window.location.pathname;
      if (next === 'admin') {
        if (!currentPath.startsWith('/admin')) {
          window.history.pushState(null, '', '/admin');
        }
      } else if (currentPath !== targetPath) {
        window.history.pushState(null, '', targetPath);
      }
    }
    setMobileMenu(false);
    if (next === 'overview') void refreshOverview();
  };

  return (
    <AppErrorBoundary>
      <ThemeProvider>
      <ThemedToaster />
      {initializing ? (
        <div className="flex min-h-screen items-center justify-center gap-2.5 bg-[#F7F9F8] text-[13px] font-medium text-[#687873] dark:bg-[#0B0D0E] dark:text-[#9AA3A0]">
          <LoaderCircle className="animate-spin text-[#0D9B78] dark:text-[#55BFA3]" size={16} strokeWidth={1.5} />
          Opening Atlas AI workspace…
        </div>
      ) : !user ? (
        <Auth onLogin={login} />
      ) : (
        <Layout
          user={user}
          page={page}
          chatGenerating={chatGenerating}
          setPage={navigate}
          chats={chats}
          currentChatId={chatId}
          openChat={openChat}
          renameChat={renameChat}
          newChat={newChat}
          deleteChat={deleteChat}
          logout={logout}
          overview={overview}
          onModelChange={changeModel}
          mobile={mobileMenu}
          setMobile={setMobileMenu}
          activeSourceId={activeSourceId}
          setActiveSourceId={setActiveSourceId}
          hideShell={page === 'schema' && plainViewActive}
        >
          <Suspense
            fallback={
              <div className="flex flex-1 items-center justify-center gap-2 py-12 text-xs text-[#687873] dark:text-[#9AA3A0]">
                <LoaderCircle className="animate-spin text-[#0D9B78] dark:text-[#55BFA3]" size={15} />
                Loading view...
              </div>
            }
          >
            {page === 'overview' && (
              <Home
                data={overview}
                chats={chats}
                setPage={navigate}
                newChat={newChat}
                openChat={openChat}
              />
            )}
          </Suspense>
          {/* Keep the Chat instance and SSE reader alive across navigation. */}
          <div hidden={page !== 'chat'} className={page === 'chat' ? 'flex flex-1 flex-col' : ''}>
            <ChatPage
              key={chatSession}
              chatId={chatId}
              visible={page === 'chat'}
              onGenerationStateChange={setChatGenerating}
              user={user}
              overview={overview}
              activeSourceId={activeSourceId}
              setActiveSourceId={setActiveSourceId}
              onModelChange={changeModel}
              onChatCreated={onChatCreated}
              refreshChats={() => {
                void refreshChats();
                void refreshOverview();
              }}
              initialPrompt={initialPrompt}
              clearPrompt={() => setInitialPrompt(undefined)}
              onNavigateSources={() => navigate('sources')}
            />
          </div>
          <Suspense
            fallback={
              <div className="flex flex-1 items-center justify-center gap-2 py-12 text-xs text-[#687873] dark:text-[#9AA3A0]">
                <LoaderCircle className="animate-spin text-[#0D9B78] dark:text-[#55BFA3]" size={15} />
                Loading view...
              </div>
            }
          >
            {page === 'sources' && (
              <Sources onChanged={onSourceChange} refreshTrigger={sourceRevision} />
            )}
            {page === 'schema' && (
              <Schema
                sourceRevision={sourceRevision}
                overview={overview}
                activeSourceId={activeSourceId}
                onPlainViewChange={setPlainViewActive}
              />
            )}
            {page === 'history' && (
              <History
                chats={chats}
                openChat={openChat}
                deleteChat={deleteChat}
                newChat={newChat}
              />
            )}
            {page === 'settings' && (
              <Settings
                user={user}
                overview={overview}
                onModelChange={changeModel}
                logout={logout}
              />
            )}
            {page === 'email' && <Email />}
            {page === 'admin' && (user.is_admin || user.is_platform_admin || user.is_org_admin) && (
              <AdminPanel />
            )}
          </Suspense>
        </Layout>
      )}
    </ThemeProvider>
    </AppErrorBoundary>
  );
}
