import { useEffect, useRef, useState, type ReactNode } from 'react';
import { Check, ChevronDown } from 'lucide-react';
import { cn } from '../lib/utils';

export type PillSelectOption = {
  value: string;
  label: string;
  sublabel?: string;
  disabled?: boolean;
  icon?: ReactNode;
};

type MinimalPillSelectProps = {
  options: PillSelectOption[];
  value: string;
  onChange: (value: string) => void;
  id?: string;
  testId?: string;
  ariaLabel?: string;
  title?: string;
  placeholder?: string;
  disabled?: boolean;
  leftIcon?: ReactNode;
  placement?: 'bottom-left' | 'bottom-right' | 'top-left' | 'top-right';
  size?: 'xs' | 'sm' | 'md';
  fullWidth?: boolean;
  alignText?: 'left' | 'center';
  menuClassName?: string;
  className?: string;
};

export default function MinimalPillSelect({
  options,
  value,
  onChange,
  id,
  testId,
  ariaLabel,
  title,
  placeholder = 'Select…',
  disabled = false,
  leftIcon,
  placement = 'bottom-left',
  size = 'md',
  fullWidth = false,
  alignText = 'center',
  menuClassName,
  className,
}: MinimalPillSelectProps) {
  const [open, setOpen] = useState(false);
  const containerRef = useRef<HTMLDivElement>(null);

  const selectedOption = options.find(opt => opt.value === value) ?? null;

  useEffect(() => {
    if (!open) return;
    const handleOutside = (event: MouseEvent) => {
      if (!containerRef.current?.contains(event.target as Node)) {
        setOpen(false);
      }
    };
    const handleKey = (event: KeyboardEvent) => {
      if (event.key === 'Escape') {
        setOpen(false);
      }
    };
    document.addEventListener('mousedown', handleOutside);
    document.addEventListener('keydown', handleKey);
    return () => {
      document.removeEventListener('mousedown', handleOutside);
      document.removeEventListener('keydown', handleKey);
    };
  }, [open]);

  const handleKeyDown = (event: React.KeyboardEvent<HTMLButtonElement>) => {
    if (disabled || options.length === 0) return;
    const enabled = options.filter(o => !o.disabled);
    if (enabled.length === 0) return;
    if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
      event.preventDefault();
      if (!open) {
        setOpen(true);
        return;
      }
      const idx = enabled.findIndex(o => o.value === value);
      const delta = event.key === 'ArrowDown' ? 1 : -1;
      const next = enabled[(idx + delta + enabled.length) % enabled.length];
      if (next) onChange(next.value);
    }
  };

  const menuPositionClass =
    placement === 'top-left'
      ? 'bottom-[calc(100%+8px)] left-0'
      : placement === 'top-right'
        ? 'bottom-[calc(100%+8px)] right-0'
        : placement === 'bottom-right'
          ? 'top-[calc(100%+8px)] right-0'
          : 'top-[calc(100%+8px)] left-0';

  const transformOrigin =
    placement === 'top-left'
      ? 'bottom left'
      : placement === 'top-right'
        ? 'bottom right'
        : placement === 'bottom-right'
          ? 'top right'
          : 'top left';

  const sizeClasses =
    size === 'xs'
      ? 'h-7 px-2.5 text-[11px] gap-1.5'
      : size === 'sm'
        ? 'h-8 px-3 text-xs gap-1.5'
        : 'h-9 px-3.5 text-xs gap-2';

  return (
    <div
      ref={containerRef}
      className={cn(
        'relative inline-flex max-w-full',
        fullWidth && 'w-full',
        className,
      )}
    >
      <button
        id={id}
        type="button"
        data-testid={testId}
        disabled={disabled}
        aria-haspopup="listbox"
        aria-expanded={open}
        aria-label={ariaLabel}
        title={title ?? selectedOption?.label ?? ariaLabel}
        onClick={() => !disabled && setOpen(v => !v)}
        onKeyDown={handleKeyDown}
        className={cn(
          'inline-flex max-w-full items-center rounded-full border bg-[#191A1D] font-medium text-[#F5F2EB] transition-all duration-200 ease-out focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[#525866]/50 disabled:cursor-not-allowed disabled:opacity-50',
          sizeClasses,
          fullWidth && 'w-full',
          open
            ? 'border-[#4D525E] bg-[#202226] shadow-[0_4px_14px_rgba(0,0,0,0.24)]'
            : 'border-[#2F3238] hover:border-[#454A54] hover:bg-[#202226]',
        )}
      >
        {leftIcon && (
          <span className="shrink-0 text-[#D8B45C]">{leftIcon}</span>
        )}
        <span
          className={cn(
            'min-w-0 flex-1 truncate',
            alignText === 'center' ? 'text-center' : 'text-left',
            !selectedOption && 'text-[#9B978F]',
          )}
        >
          {selectedOption ? selectedOption.label : placeholder}
        </span>
        <ChevronDown
          size={size === 'xs' ? 11 : 13}
          strokeWidth={1.7}
          className={cn(
            'shrink-0 text-[#9DA3AE] transition-transform duration-200 ease-out',
            open && 'rotate-180 text-[#E6E8EC]',
          )}
        />
      </button>

      <div
        role="listbox"
        aria-label={ariaLabel}
        data-open={open ? 'true' : 'false'}
        style={{ transformOrigin }}
        className={cn(
          'origin-menu absolute z-50 flex max-h-64 min-w-[170px] flex-col gap-1.5 overflow-y-auto bg-transparent p-1 -m-1',
          fullWidth && 'w-[calc(100%+0.5rem)]',
          menuPositionClass,
          menuClassName,
        )}
      >
        {options.map(opt => {
          const isSelected = opt.value === value;
          return (
            <button
              key={opt.value}
              type="button"
              role="option"
              aria-selected={isSelected}
              disabled={opt.disabled}
              onClick={() => {
                if (opt.disabled) return;
                onChange(opt.value);
                setOpen(false);
              }}
              className={cn(
                'flex w-full shrink-0 items-center gap-2 rounded-full border px-3.5 py-1.5 text-left text-xs transition-all duration-200 ease-out will-change-transform focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[#525866]/50 disabled:cursor-not-allowed disabled:opacity-45',
                !opt.disabled &&
                  'hover:-translate-y-[2.5px] hover:border-[#4D525E] hover:bg-[#23252A] hover:shadow-[0_6px_16px_rgba(0,0,0,0.3)]',
                isSelected
                  ? 'border-[#4D525E] bg-[#23252A] text-[#FAF6ED] shadow-[0_4px_12px_rgba(0,0,0,0.25)]'
                  : 'border-[#2E3137] bg-[#191A1D] text-[#E6E2D8] shadow-[0_3px_10px_rgba(0,0,0,0.2)]',
              )}
            >
              {opt.icon && (
                <span
                  className={cn(
                    'shrink-0',
                    isSelected ? 'text-[#E3BE66]' : 'text-[#A8A39A]',
                  )}
                >
                  {opt.icon}
                </span>
              )}
              <span className="min-w-0 flex-1 truncate font-medium">
                {opt.label}
                {opt.sublabel && (
                  <span className="ml-1.5 font-normal text-[#9B978F]">
                    {opt.sublabel}
                  </span>
                )}
              </span>
              {isSelected && (
                <Check size={13} strokeWidth={1.9} className="shrink-0 text-[#E3BE66]" />
              )}
            </button>
          );
        })}
      </div>
    </div>
  );
}
