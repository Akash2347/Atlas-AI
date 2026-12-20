import { Component, type ReactNode, useCallback, useEffect, useState } from 'react';
import { LoaderCircle } from 'lucide-react';
import { Toaster, toast } from 'sonner';
import type { Chat, ModelSelection, Overview, User } from './lib/api';
import { api } from './lib/api';
import { DEFAULT_ERROR_MESSAGE, sanitizeErrorMessage } from './lib/errorSanitizer';
import { clearSessionThemeHint, ThemeProvider, useTheme } from './lib/theme';
import type { Page } from './components/Layout';
import Layout from './components/Layout';
import Auth from './pages/Auth';
import Home from './pages/Overview';
import ChatPage from './pages/Chat';
import Sources from './pages/Sources';
import Schema from './pages/Schema';
import Email from './pages/Email';
import History from './pages/History';
import Settings from './pages/Settings';

function ThemedToaster() {
  const { theme } = useTheme();
  return <Toaster richColors position="top-right" theme={theme} closeButton />;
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
          <div className="max-w-md rounded-2xl border border-[#E1E8E5] bg-white p-6 shadow-card dark:border-[#292F30] dark:bg-[#151819]">
            <h1 className="font-display text-lg font-bold text-[#172421] dark:text-[#F2F4F5]">
              Something went wrong
            </h1>
            <p className="mt-2 text-sm text-[#687873] dark:text-[#A3AAAD]">
              {DEFAULT_ERROR_MESSAGE}
            </p>
            <button
              type="button"
              onClick={() => window.location.reload()}
              className="mt-4 inline-flex items-center justify-center rounded-lg bg-[#0D9B78] px-4 py-2 text-xs font-semibold text-white hover:bg-[#0A8265]"
            >
              Reload Atlas AI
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
  const [page, setPage] = useState<Page>('chat');
  const [mobileMenu, setMobileMenu] = useState(false);
  const [chatGenerating, setChatGenerating] = useState(false);
  const [chatSession, setChatSession] = useState(0);
  const [overview, setOverview] = useState<Overview | null>(null);
  const [chats, setChats] = useState<Chat[]>([]);
  const [chatId, setChatId] = useState<number | null>(null);
  const [sourceRevision, setSourceRevision] = useState(0);
  const [activeSourceId, setActiveSourceId] = useState<string>('all');
  const [schemaSidebarOpen, setSchemaSidebarOpen] = useState<boolean>(true);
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

  const login = (next: User) => {
    setChatGenerating(false);
    setChatSession(x => x + 1);
    setUser(next);
    setPage('chat');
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
    clearSessionThemeHint();
    setChatGenerating(false);
    setUser(null);
    setChatId(null);
    setOverview(null);
    setChats([]);
    setPage('chat');
  };

  const newChat = () => {
    setChatSession(x => x + 1);
    setChatGenerating(false);
    setChatId(null);
    setInitialPrompt(undefined);
    setPage('chat');
    setMobileMenu(false);
  };

  const openChat = (id: number) => {
    setChatId(id);
    setInitialPrompt(undefined);
    setPage('chat');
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
    setPage(next);
    setMobileMenu(false);
    if (next === 'overview') void refreshOverview();
  };

  const launchPrompt = (prompt: string) => {
    setInitialPrompt(prompt);
    setPage('chat');
  };

  return (
    <AppErrorBoundary>
      <ThemeProvider userId={user?.id ?? null} initializing={initializing}>
      <ThemedToaster />
      {initializing ? (
        <div className="flex min-h-screen items-center justify-center gap-2.5 bg-[#F7F9F8] text-sm font-medium text-[#687873] dark:bg-[#0B0D0E] dark:text-[#A3AAAD]">
          <LoaderCircle className="animate-spin text-[#0D9B78] dark:text-[#55BFA3]" size={18} />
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
          sourceRevision={sourceRevision}
          schemaSidebarOpen={schemaSidebarOpen}
          setSchemaSidebarOpen={setSchemaSidebarOpen}
          onQuickPrompt={launchPrompt}
          hideShell={page === 'schema' && plainViewActive}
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
          {/* Keep the Chat instance and SSE reader alive across navigation. */}
          <div hidden={page !== 'chat'} className={page === 'chat' ? 'flex flex-1 flex-col' : ''}>
            <ChatPage
              key={chatSession}
              chatId={chatId}
              visible={page === 'chat'}
              onGenerationStateChange={setChatGenerating}
              user={user}
              overview={overview}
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
          {page === 'sources' && (
            <Sources onChanged={onSourceChange} refreshTrigger={sourceRevision} />
          )}
          {page === 'schema' && <Schema onPlainViewChange={setPlainViewActive} />}
          {page === 'history' && (
            <History
              chats={chats}
              openChat={openChat}
              deleteChat={deleteChat}
              newChat={newChat}
              onReask={prompt => {
                setChatSession(x => x + 1);
                setChatId(null);
                setInitialPrompt(prompt);
                setPage('chat');
              }}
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
        </Layout>
      )}
    </ThemeProvider>
    </AppErrorBoundary>
  );
}
