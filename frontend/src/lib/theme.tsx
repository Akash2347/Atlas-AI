import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useState,
  type ReactNode,
} from 'react';

export type ThemeMode = 'light' | 'dark';

type ThemeContextValue = {
  theme: ThemeMode;
  hasExplicitPreference: boolean;
  setTheme: (next: ThemeMode) => void;
  toggleTheme: () => void;
};

const USER_THEME_PREFIX = 'atlas.theme.user.';
const ACTIVE_SESSION_KEY = 'atlas.theme.active_session';
const GUEST_THEME_KEY = 'atlas.theme.guest';

function getSystemTheme(): ThemeMode {
  if (typeof window === 'undefined' || typeof window.matchMedia !== 'function') {
    return 'light';
  }
  return window.matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light';
}

function readStoredTheme(key: string): ThemeMode | null {
  try {
    const raw = window.localStorage.getItem(key);
    if (raw === 'light' || raw === 'dark') return raw;
  } catch {
    /* localStorage unavailable */
  }
  return null;
}

function readActiveSessionHint(): { userId: number | null; theme: ThemeMode } | null {
  try {
    const raw = window.localStorage.getItem(ACTIVE_SESSION_KEY);
    if (!raw) return null;
    const parsed = JSON.parse(raw) as { userId?: unknown; theme?: unknown };
    if (parsed && (parsed.theme === 'light' || parsed.theme === 'dark')) {
      return {
        userId: typeof parsed.userId === 'number' ? parsed.userId : null,
        theme: parsed.theme,
      };
    }
  } catch {
    /* ignore malformed session hint */
  }
  return null;
}

function writeActiveSessionHint(userId: number | null, theme: ThemeMode | null) {
  try {
    if (userId === null || theme === null) {
      window.localStorage.removeItem(ACTIVE_SESSION_KEY);
    } else {
      window.localStorage.setItem(ACTIVE_SESSION_KEY, JSON.stringify({ userId, theme }));
    }
  } catch {
    /* ignore storage quota/privacy errors */
  }
}

export function applyDocumentTheme(theme: ThemeMode) {
  if (typeof document === 'undefined') return;
  const root = document.documentElement;
  root.classList.toggle('dark', theme === 'dark');
  root.style.colorScheme = theme;
  const meta = document.querySelector('meta[name="theme-color"]');
  if (meta) {
    meta.setAttribute('content', theme === 'dark' ? '#0F172A' : '#FFFFFF');
  }
}

export function clearSessionThemeHint() {
  if (typeof window === 'undefined') return;
  writeActiveSessionHint(null, null);
}

export function resolveInitialTheme(userId: number | null | undefined): {
  theme: ThemeMode;
  explicit: boolean;
} {
  if (typeof window === 'undefined') {
    return { theme: 'light', explicit: false };
  }
  if (typeof userId === 'number') {
    const userPref = readStoredTheme(`${USER_THEME_PREFIX}${userId}`);
    if (userPref) return { theme: userPref, explicit: true };
    return { theme: getSystemTheme(), explicit: false };
  }
  // While auth session is initializing (undefined), honor active session hint to prevent flash
  if (userId === undefined) {
    const hint = readActiveSessionHint();
    if (hint) return { theme: hint.theme, explicit: true };
  }
  const guestPref = readStoredTheme(GUEST_THEME_KEY);
  if (guestPref) return { theme: guestPref, explicit: true };
  return { theme: getSystemTheme(), explicit: false };
}

const defaultContext: ThemeContextValue = {
  theme: 'light',
  hasExplicitPreference: false,
  setTheme: () => {},
  toggleTheme: () => {},
};

const ThemeContext = createContext<ThemeContextValue>(defaultContext);

export function ThemeProvider({
  userId,
  initializing = false,
  children,
}: {
  userId: number | null;
  initializing?: boolean;
  children: ReactNode;
}) {
  const effectiveScope = initializing ? undefined : userId;
  const [state, setState] = useState<{ theme: ThemeMode; explicit: boolean }>(() =>
    resolveInitialTheme(effectiveScope),
  );

  // Sync when authenticated user changes (multi-user isolation) or initialization finishes
  useEffect(() => {
    if (initializing) return;
    const resolved = resolveInitialTheme(userId);
    setState(resolved);
    applyDocumentTheme(resolved.theme);
    if (typeof userId === 'number') {
      writeActiveSessionHint(userId, resolved.explicit ? resolved.theme : null);
    } else {
      writeActiveSessionHint(null, null);
    }
  }, [userId, initializing]);

  // Apply theme to <html> whenever it changes
  useEffect(() => {
    applyDocumentTheme(state.theme);
  }, [state.theme]);

  // Track OS prefers-color-scheme changes when the current user has not set an explicit preference
  useEffect(() => {
    if (state.explicit || typeof window === 'undefined' || typeof window.matchMedia !== 'function') {
      return;
    }
    const media = window.matchMedia('(prefers-color-scheme: dark)');
    const onChange = (event: MediaQueryListEvent) => {
      setState({ theme: event.matches ? 'dark' : 'light', explicit: false });
    };
    media.addEventListener('change', onChange);
    return () => media.removeEventListener('change', onChange);
  }, [state.explicit]);

  const setTheme = useCallback(
    (next: ThemeMode) => {
      setState({ theme: next, explicit: true });
      applyDocumentTheme(next);
      try {
        if (typeof userId === 'number') {
          window.localStorage.setItem(`${USER_THEME_PREFIX}${userId}`, next);
          writeActiveSessionHint(userId, next);
        } else {
          window.localStorage.setItem(GUEST_THEME_KEY, next);
        }
      } catch {
        /* ignore storage write error */
      }
    },
    [userId],
  );

  const toggleTheme = useCallback(() => {
    setTheme(state.theme === 'dark' ? 'light' : 'dark');
  }, [state.theme, setTheme]);

  const value = useMemo<ThemeContextValue>(
    () => ({
      theme: state.theme,
      hasExplicitPreference: state.explicit,
      setTheme,
      toggleTheme,
    }),
    [state.theme, state.explicit, setTheme, toggleTheme],
  );

  return <ThemeContext.Provider value={value}>{children}</ThemeContext.Provider>;
}

export function useTheme(): ThemeContextValue {
  return useContext(ThemeContext);
}
