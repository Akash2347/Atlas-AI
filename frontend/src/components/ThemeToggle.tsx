import { Moon, Sun } from 'lucide-react';
import { useTheme } from '../lib/theme';
import { cn } from '../lib/utils';

/**
 * Reference Interaction #1: Toggle Squash + Dark Mode Circular Wipe
 * Tactile squash-and-release theme switch (280ms spring easing) that launches
 * a circular theme wipe outward from the toggle button's exact coordinates.
 */
export default function ThemeToggle({ className }: { className?: string }) {
  const { theme, toggleTheme } = useTheme();
  const isDark = theme === 'dark';

  function handleToggle(event: React.MouseEvent<HTMLButtonElement>) {
    const rect = event.currentTarget.getBoundingClientRect();
    toggleTheme({
      x: rect.left + rect.width / 2,
      y: rect.top + rect.height / 2,
    });
  }

  return (
    <button
      type="button"
      role="switch"
      aria-checked={isDark}
      aria-label={isDark ? 'Switch to light mode' : 'Switch to dark mode'}
      title={isDark ? 'Switch to light mode' : 'Switch to dark mode'}
      data-testid="theme-toggle-squash"
      onClick={handleToggle}
      className={cn(
        'group relative inline-flex h-7 w-12 shrink-0 items-center rounded-full border border-[#D4CCBC] bg-[#EFE9DD] p-0.5 transition-colors duration-toggle-squash ease-toggle-squash hover:border-[#B8AF9D] active:scale-95 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[#7B5902]/45 dark:border-[#2C3038] dark:bg-[#24272D] dark:hover:border-[#3C424D] dark:focus-visible:ring-[#EEC067]/50',
        className,
      )}
    >
      <span
        className={cn(
          'flex h-5 w-5 items-center justify-center rounded-full bg-[#14213D] text-[#FAF7F2] shadow-xs transition-transform duration-toggle-squash ease-toggle-squash group-active:scale-x-125 group-active:scale-y-75 motion-reduce:transition-none motion-reduce:transform-none dark:bg-[#EEC067] dark:text-[#0E0F11]',
          isDark ? 'translate-x-5' : 'translate-x-0',
        )}
      >
        {isDark ? (
          <Moon size={12} strokeWidth={2} aria-hidden="true" />
        ) : (
          <Sun size={12} strokeWidth={2} aria-hidden="true" />
        )}
      </span>
    </button>
  );
}
