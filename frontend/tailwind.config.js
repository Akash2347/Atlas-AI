/** @type {import('tailwindcss').Config} */
export default {
  darkMode: 'class',
  content: ['./index.html', './src/**/*.{js,ts,jsx,tsx}'],
  theme: {
    extend: {
      colors: {
        primary: {
          DEFAULT: 'var(--color-primary)',
          hover: 'var(--color-primary-hover)',
          light: 'var(--color-primary-light)',
          border: 'var(--color-primary-border)',
          foreground: 'var(--color-on-primary)',
        },
        gold: {
          DEFAULT: 'var(--color-secondary)',
          container: 'var(--color-secondary-container)',
          foreground: 'var(--color-on-secondary-container)',
        },
        surface: {
          DEFAULT: 'var(--color-bg-main)',
          secondary: 'var(--color-bg-secondary)',
          sidebar: 'var(--color-bg-sidebar)',
          tertiary: 'var(--color-bg-tertiary)',
          elevated: 'var(--color-bg-elevated)',
          high: 'var(--color-bg-high)',
        },
        ink: {
          DEFAULT: 'var(--color-text-primary)',
          secondary: 'var(--color-text-secondary)',
          muted: 'var(--color-text-muted)',
        },
        line: {
          DEFAULT: 'var(--color-border)',
          strong: 'var(--color-border-strong)',
        },
        accent: 'var(--color-secondary)',
        muted: 'var(--color-text-secondary)',
        success: {
          DEFAULT: 'var(--color-success)',
          light: 'var(--color-success-light)',
        },
        danger: {
          DEFAULT: 'var(--color-error)',
          light: 'var(--color-error-light)',
        },
        warning: {
          DEFAULT: 'var(--color-warning)',
          light: 'var(--color-warning-light)',
        },
      },
      borderRadius: {
        sm: '6px',
        DEFAULT: '10px',
        md: '12px',
        lg: '16px',
        xl: '20px',
      },
      fontFamily: {
        sans: ['"Instrument Sans"', 'system-ui', '-apple-system', 'BlinkMacSystemFont', '"Segoe UI"', 'sans-serif'],
        display: ['"Afacad Flux"', '"Instrument Sans"', 'system-ui', 'sans-serif'],
        mono: ['"Source Code Pro"', 'ui-monospace', 'SFMono-Regular', 'Menlo', 'monospace'],
      },
      transitionDuration: {
        'toggle-squash': '280ms',
        'tab-pill-glide': '260ms',
        'skeleton-handoff': '220ms',
        'origin-menu-open': '180ms',
        'state-change': '120ms',
      },
      transitionTimingFunction: {
        'toggle-squash': 'cubic-bezier(0.34, 1.56, 0.64, 1)',
        'tab-pill-glide': 'cubic-bezier(0.22, 1, 0.36, 1)',
        'skeleton-handoff': 'cubic-bezier(0.2, 0, 0, 1)',
        'origin-menu-open': 'cubic-bezier(0.16, 1, 0.3, 1)',
        'state-change': 'ease-out',
      },
      boxShadow: {
        xs: '0 1px 2px rgba(20, 33, 61, 0.05)',
        card: '0 1px 3px rgba(20, 33, 61, 0.06), 0 1px 2px rgba(20, 33, 61, 0.03)',
        panel: '0 4px 16px rgba(20, 33, 61, 0.08), 0 1px 3px rgba(20, 33, 61, 0.04)',
        float: '0 12px 32px rgba(20, 33, 61, 0.14), 0 2px 6px rgba(20, 33, 61, 0.06)',
      },
    },
  },
  plugins: [],
};
