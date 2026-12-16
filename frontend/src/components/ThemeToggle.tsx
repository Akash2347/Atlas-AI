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
        'inline-flex items-center rounded-lg border border-[#E1E8E5] bg-[#F7F9F8] p-0.5 transition-colors duration-150 dark:border-[#292F30] dark:bg-[#101213]',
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
          'inline-flex h-7 w-7 items-center justify-center rounded-md transition-all duration-150 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[#0D9B78]/40 dark:focus-visible:ring-[#55BFA3]/40',
          theme === 'light'
            ? 'bg-white text-[#0D9B78] shadow-xs dark:bg-[#151819] dark:text-[#55BFA3]'
            : 'text-[#687873] hover:text-[#172421] dark:text-[#A3AAAD] dark:hover:text-[#F2F4F5]',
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
          'inline-flex h-7 w-7 items-center justify-center rounded-md transition-all duration-150 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[#0D9B78]/40 dark:focus-visible:ring-[#55BFA3]/40',
          theme === 'dark'
            ? 'bg-white text-[#0D9B78] shadow-xs dark:bg-[#1B1F20] dark:text-[#55BFA3]'
            : 'text-[#687873] hover:text-[#172421] dark:text-[#A3AAAD] dark:hover:text-[#F2F4F5]',
        )}
      >
        <Moon size={14} strokeWidth={2.2} />
      </button>
    </div>
  );
}
