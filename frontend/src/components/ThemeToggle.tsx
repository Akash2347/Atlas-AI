import { Moon, Sun } from 'lucide-react';
import { useTheme } from '../lib/theme';
import { cn } from '../lib/utils';

export default function ThemeToggle({ className }: { className?: string }) {
  const { theme, setTheme } = useTheme();

  return (
    <div
      role="group"
      aria-label="Interface theme"
      className={cn(
        'inline-flex items-center rounded-lg border border-[#E2E8F0] bg-[#F8FAFC] p-0.5 transition-colors duration-150 dark:border-[#29384F] dark:bg-[#111C31]',
        className,
      )}
    >
      <button
        type="button"
        onClick={() => setTheme('light')}
        aria-pressed={theme === 'light'}
        aria-label="Switch to light mode"
        title="Light mode"
        className={cn(
          'inline-flex h-7 w-7 items-center justify-center rounded-md transition-all duration-150 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[#2563EB]/40 dark:focus-visible:ring-[#60A5FA]/40',
          theme === 'light'
            ? 'bg-white text-[#2563EB] shadow-xs dark:bg-[#172338] dark:text-[#60A5FA]'
            : 'text-[#64748B] hover:text-[#111827] dark:text-[#94A3B8] dark:hover:text-[#F1F5F9]',
        )}
      >
        <Sun size={14} strokeWidth={2.2} />
      </button>
      <button
        type="button"
        onClick={() => setTheme('dark')}
        aria-pressed={theme === 'dark'}
        aria-label="Switch to dark mode"
        title="Dark mode"
        className={cn(
          'inline-flex h-7 w-7 items-center justify-center rounded-md transition-all duration-150 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[#2563EB]/40 dark:focus-visible:ring-[#60A5FA]/40',
          theme === 'dark'
            ? 'bg-white text-[#2563EB] shadow-xs dark:bg-[#1E2D47] dark:text-[#60A5FA]'
            : 'text-[#64748B] hover:text-[#111827] dark:text-[#94A3B8] dark:hover:text-[#F1F5F9]',
        )}
      >
        <Moon size={14} strokeWidth={2.2} />
      </button>
    </div>
  );
}
