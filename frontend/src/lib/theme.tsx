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

export type ThemeWipeOrigin = { x: number; y: number };

type ThemeContextValue = {
  theme: ThemeMode;
  hasExplicitPreference: boolean;
  setTheme: (next: ThemeMode, origin?: ThemeWipeOrigin) => void;
  toggleTheme: (origin?: ThemeWipeOrigin) => void;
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

export function applyDocumentTheme(
  theme: ThemeMode,
  animate = false,
  origin?: ThemeWipeOrigin,
) {
  if (typeof document === 'undefined') return;
  const root = document.documentElement;
  const isChanging = root.classList.contains('dark') !== (theme === 'dark');
  const shouldAnimate = animate && isChanging && !prefersReducedMotion();

  const commitTheme = () => {
    root.classList.toggle('dark', theme === 'dark');
    root.classList.toggle('light', theme === 'light');
    root.style.colorScheme = theme;
    const meta = document.querySelector('meta[name="theme-color"]');
    if (meta) {
      meta.setAttribute('content', theme === 'dark' ? '#0E0F11' : '#FCF9F4');
    }
  };

  // Micro-interaction #1: Circular Dark Mode Wipe via View Transitions API
  const docWithVT = document as Document & {
    startViewTransition?: (cb: () => void) => { finished: Promise<void> };
  };
  if (shouldAnimate && typeof docWithVT.startViewTransition === 'function' && typeof window !== 'undefined') {
    const x = origin?.x ?? window.innerWidth - 48;
    const y = origin?.y ?? 28;
    const maxR = Math.hypot(
      Math.max(x, window.innerWidth - x),
      Math.max(y, window.innerHeight - y),
    );
    root.style.setProperty('--wipe-x', `${Math.round(x)}px`);
    root.style.setProperty('--wipe-y', `${Math.round(y)}px`);
    root.style.setProperty('--wipe-r', `${Math.ceil(maxR)}px`);
    root.classList.add('theme-wiping');
    try {
      const vt = docWithVT.startViewTransition(commitTheme);
      void vt.finished.finally(() => {
        root.classList.remove('theme-wiping');
      });
      return;
    } catch {
      root.classList.remove('theme-wiping');
    }
  }

  if (shouldAnimate) {
    if (themeTransitionTimer !== null && typeof window !== 'undefined') {
      window.clearTimeout(themeTransitionTimer);
      themeTransitionTimer = null;
    }
    root.classList.add('theme-transitioning');
  }

  commitTheme();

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

  const setTheme = useCallback((next: ThemeMode, origin?: ThemeWipeOrigin) => {
    setState({ theme: next, explicit: true });
    applyDocumentTheme(next, true, origin);
    try {
      window.localStorage.setItem(THEME_STORAGE_KEY, next);
    } catch {
      /* ignore storage write error */
    }
  }, []);

  const toggleTheme = useCallback(
    (origin?: ThemeWipeOrigin) => {
      setTheme(state.theme === 'dark' ? 'light' : 'dark', origin);
    },
    [state.theme, setTheme],
  );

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
