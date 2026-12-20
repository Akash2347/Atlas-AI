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
        'inline-flex items-center rounded-full border border-[#D8E2DD] bg-[#EEF3F1] p-0.5 transition-colors duration-200 ease-in-out dark:border-[#292F30] dark:bg-[#151819]',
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
          'inline-flex h-7 w-7 items-center justify-center rounded-full transition-colors duration-200 ease-in-out focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[#0C8A6B]/40 dark:focus-visible:ring-[#55BFA3]/40',
          theme === 'light'
            ? 'bg-white text-[#0C8A6B] shadow-xs dark:bg-[#1B1F20] dark:text-[#55BFA3]'
            : 'text-[#485A55] hover:text-[#111D1A] dark:text-[#9AA3A0] dark:hover:text-[#F1F3F2]',
        )}
      >
        <Sun
          size={14}
          strokeWidth={1.6}
          className={cn(
            'transition-[transform,opacity] duration-200 ease-in-out motion-reduce:transition-none motion-reduce:transform-none',
            theme === 'light' ? 'scale-100 rotate-0 opacity-100' : 'scale-90 -rotate-45 opacity-75',
          )}
        />
      </button>
      <button
        type="button"
        onClick={() => setTheme('dark')}
        aria-pressed={theme === 'dark'}
        aria-label="Switch to dark mode"
        title="Dark mode"
        className={cn(
          'inline-flex h-7 w-7 items-center justify-center rounded-full transition-colors duration-200 ease-in-out focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[#0C8A6B]/40 dark:focus-visible:ring-[#55BFA3]/40',
          theme === 'dark'
            ? 'bg-white text-[#0C8A6B] shadow-xs dark:bg-[#1B1F20] dark:text-[#55BFA3]'
            : 'text-[#485A55] hover:text-[#111D1A] dark:text-[#9AA3A0] dark:hover:text-[#F1F3F2]',
        )}
      >
        <Moon
          size={14}
          strokeWidth={1.6}
          className={cn(
            'transition-[transform,opacity] duration-200 ease-in-out motion-reduce:transition-none motion-reduce:transform-none',
            theme === 'dark' ? 'scale-100 rotate-0 opacity-100' : 'scale-90 rotate-12 opacity-75',
          )}
        />
      </button>
    </div>
  );
}
