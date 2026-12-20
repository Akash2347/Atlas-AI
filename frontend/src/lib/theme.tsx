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
  resetToSystemTheme: () => void;
};

/** Single canonical storage key shared across login, registration, and all authenticated pages. */
export const THEME_STORAGE_KEY = 'atlas.theme.preference';

function getSystemTheme(): ThemeMode {
  if (typeof window === 'undefined' || typeof window.matchMedia !== 'function') {
    return 'light';
  }
  return window.matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light';
}

function readStoredPreference(): ThemeMode | null {
  try {
    const raw = window.localStorage.getItem(THEME_STORAGE_KEY);
    if (raw === 'light' || raw === 'dark') return raw;
  } catch {
    /* localStorage unavailable */
  }
  return null;
}

let themeTransitionTimer: number | null = null;

function prefersReducedMotion(): boolean {
  if (typeof window === 'undefined' || typeof window.matchMedia !== 'function') {
    return false;
  }
  return window.matchMedia('(prefers-reduced-motion: reduce)').matches;
}

export function applyDocumentTheme(theme: ThemeMode, animate = false) {
  if (typeof document === 'undefined') return;
  const root = document.documentElement;
  const isChanging = root.classList.contains('dark') !== (theme === 'dark');
  const shouldAnimate = animate && isChanging && !prefersReducedMotion();

  if (shouldAnimate) {
    if (themeTransitionTimer !== null && typeof window !== 'undefined') {
      window.clearTimeout(themeTransitionTimer);
      themeTransitionTimer = null;
    }
    root.classList.add('theme-transitioning');
  }

  root.classList.toggle('dark', theme === 'dark');
  root.style.colorScheme = theme;
  const meta = document.querySelector('meta[name="theme-color"]');
  if (meta) {
    meta.setAttribute('content', theme === 'dark' ? '#0B0D0E' : '#F4F7F6');
  }

  if (shouldAnimate && typeof window !== 'undefined') {
    themeTransitionTimer = window.setTimeout(() => {
      root.classList.remove('theme-transitioning');
      themeTransitionTimer = null;
    }, 260);
  }
}

/**
 * Resolves the initial theme from the single unified preference key, falling back
 * automatically to the browser/OS `prefers-color-scheme` when no manual override exists.
 */
export function resolveInitialTheme(): {
  theme: ThemeMode;
  explicit: boolean;
} {
  if (typeof window === 'undefined') {
    return { theme: 'light', explicit: false };
  }
  const saved = readStoredPreference();
  if (saved) {
    return { theme: saved, explicit: true };
  }
  return { theme: getSystemTheme(), explicit: false };
}

/** Retained as a no-op for backward compatibility; theme is unified across auth transitions. */
export function clearSessionThemeHint() {
  /* Intentionally empty: user's chosen theme persists across sign-in and sign-out. */
}

const defaultContext: ThemeContextValue = {
  theme: 'light',
  hasExplicitPreference: false,
  setTheme: () => {},
  toggleTheme: () => {},
  resetToSystemTheme: () => {},
};

const ThemeContext = createContext<ThemeContextValue>(defaultContext);

export function ThemeProvider({
  children,
}: {
  /** @deprecated Theme is unified across login and authenticated views. */
  userId?: number | null;
  /** @deprecated Theme is resolved immediately without waiting for auth. */
  initializing?: boolean;
  children: ReactNode;
}) {
  const [state, setState] = useState<{ theme: ThemeMode; explicit: boolean }>(() =>
    resolveInitialTheme(),
  );

  // Keep <html> class and color-scheme synchronized with React state (no animation on initial mount)
  useEffect(() => {
    applyDocumentTheme(state.theme, false);
  }, [state.theme]);

  // Follow browser/OS prefers-color-scheme live whenever no manual override is saved
  useEffect(() => {
    if (
      state.explicit ||
      typeof window === 'undefined' ||
      typeof window.matchMedia !== 'function'
    ) {
      return;
    }
    const media = window.matchMedia('(prefers-color-scheme: dark)');
    const onChange = (event: MediaQueryListEvent) => {
      setState({ theme: event.matches ? 'dark' : 'light', explicit: false });
    };
    media.addEventListener('change', onChange);
    return () => media.removeEventListener('change', onChange);
  }, [state.explicit]);

  // Sync theme across multiple open tabs of Atlas AI
  useEffect(() => {
    if (typeof window === 'undefined') return;
    const onStorage = (event: StorageEvent) => {
      if (event.key !== THEME_STORAGE_KEY) return;
      if (event.newValue === 'light' || event.newValue === 'dark') {
        setState({ theme: event.newValue, explicit: true });
      } else {
        setState({ theme: getSystemTheme(), explicit: false });
      }
    };
    window.addEventListener('storage', onStorage);
    return () => window.removeEventListener('storage', onStorage);
  }, []);

  const setTheme = useCallback((next: ThemeMode) => {
    setState({ theme: next, explicit: true });
    applyDocumentTheme(next, true);
    try {
      window.localStorage.setItem(THEME_STORAGE_KEY, next);
    } catch {
      /* ignore storage write error */
    }
  }, []);

  const toggleTheme = useCallback(() => {
    setTheme(state.theme === 'dark' ? 'light' : 'dark');
  }, [state.theme, setTheme]);

  const resetToSystemTheme = useCallback(() => {
    try {
      window.localStorage.removeItem(THEME_STORAGE_KEY);
    } catch {
      /* ignore storage error */
    }
    const system = getSystemTheme();
    setState({ theme: system, explicit: false });
    applyDocumentTheme(system, true);
  }, []);

  const value = useMemo<ThemeContextValue>(
    () => ({
      theme: state.theme,
      hasExplicitPreference: state.explicit,
      setTheme,
      toggleTheme,
      resetToSystemTheme,
    }),
    [state.theme, state.explicit, setTheme, toggleTheme, resetToSystemTheme],
  );

  return <ThemeContext.Provider value={value}>{children}</ThemeContext.Provider>;
}

export function useTheme(): ThemeContextValue {
  return useContext(ThemeContext);
}
