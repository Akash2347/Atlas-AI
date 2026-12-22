import { useEffect, useId, useLayoutEffect, useRef, useState, type ButtonHTMLAttributes, type InputHTMLAttributes, type ReactNode } from 'react';
import { LoaderCircle, AlertCircle, ChevronRight, Layers } from 'lucide-react';
import { cn } from '../lib/utils';

export function Button({
  children,
  className,
  variant = 'primary',
  busy = false,
  ...props
}: ButtonHTMLAttributes<HTMLButtonElement> & {
  variant?: 'primary' | 'ghost' | 'subtle' | 'danger';
  busy?: boolean;
}) {
  const variantClass =
    variant === 'primary'
      ? 'btn-primary'
      : variant === 'ghost'
        ? 'btn-ghost'
        : variant === 'danger'
          ? 'inline-flex items-center justify-center gap-2 rounded-full border border-[#F0B4AE] bg-[#FFDAD6] px-3.5 py-1.5 text-[13px] font-semibold text-[#BA1A1A] transition-all duration-state-change hover:bg-[#F7C6C0] active:scale-[0.98] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[#BA1A1A]/30 dark:border-[#7A272E] dark:bg-[#4A1519] dark:text-[#FFB4AB] dark:hover:bg-[#5E1C21]'
          : 'icon-button';
  return (
    <button {...props} className={cn(variantClass, className)} disabled={busy || props.disabled}>
      {busy && <LoaderCircle size={15} strokeWidth={1.5} className="animate-spin" />}
      {children}
    </button>
  );
}

export function FieldError({ id, message }: { id?: string; message?: string | null }) {
  if (!message) return null;
  return (
    <p
      id={id}
      role="alert"
      data-testid="field-error"
      className="mt-1 flex items-center gap-1 text-[11.5px] font-medium text-[#BA1A1A] dark:text-[#FFB4AB]"
    >
      <AlertCircle size={12} strokeWidth={1.8} className="shrink-0" aria-hidden="true" />
      <span>{message}</span>
    </p>
  );
}

export function Input({
  label,
  error,
  className,
  id,
  ...props
}: InputHTMLAttributes<HTMLInputElement> & { label?: string; error?: string | null }) {
  const autoId = useId();
  const inputId = id ?? autoId;
  const errorId = error ? `${inputId}-error` : undefined;
  return (
    <label className="block" htmlFor={inputId}>
      {label && (
        <span className="mb-1.5 block text-xs font-semibold text-[#14213D] dark:text-[#FAF7F2]">
          {label}
        </span>
      )}
      <input
        id={inputId}
        aria-invalid={error ? true : undefined}
        aria-describedby={errorId}
        className={cn(
          'field',
          error &&
            'border-[#BA1A1A] focus:border-[#BA1A1A] focus:ring-[#BA1A1A]/20 dark:border-[#FFB4AB] dark:focus:border-[#FFB4AB] dark:focus:ring-[#FFB4AB]/20',
          className,
        )}
        {...props}
      />
      <FieldError id={errorId} message={error} />
    </label>
  );
}

export function Badge({
  children,
  tone = 'neutral',
  className,
}: {
  children: ReactNode;
  tone?: 'neutral' | 'good' | 'warn' | 'accent' | 'danger';
  className?: string;
}) {
  const colors = {
    neutral:
      'border-[#D4CCBC] bg-[#F6F2EA] text-[#3E4A63] dark:border-[#2C3038] dark:bg-[#24272D] dark:text-[#C5C9D0]',
    good: 'border-[#B7DFC2] bg-[#E6F4EA] text-[#166534] dark:border-[#1F5C44] dark:bg-[#102B22] dark:text-[#4ADE80]',
    warn: 'border-[#E5C98B] bg-[#F7E6C4] text-[#7B5902] dark:border-[#6B5014] dark:bg-[#3B2B08] dark:text-[#EEC067]',
    accent:
      'border-[#B6C6F2] bg-[#D9E2FF] text-[#0D1B36] dark:border-[#454C59] dark:bg-[#262A32] dark:text-[#EDF0FF]',
    danger:
      'border-[#F0B4AE] bg-[#FFDAD6] text-[#BA1A1A] dark:border-[#7A272E] dark:bg-[#4A1519] dark:text-[#FFB4AB]',
  };
  return (
    <span
      className={cn(
        'inline-flex items-center gap-1.5 whitespace-nowrap rounded-sm border px-2 py-0.5 text-[11px] font-semibold tabular-nums',
        colors[tone],
        className,
      )}
    >
      {children}
    </span>
  );
}

export function SectionHeading({
  title,
  description,
  action,
  eyebrow,
}: {
  title: string;
  description?: string;
  action?: ReactNode;
  eyebrow?: string;
}) {
  return (
    <div className="mb-6 flex flex-wrap items-end justify-between gap-4 border-b border-[#D4CCBC] pb-5 dark:border-[#2C3038]">
      <div className="min-w-0">
        {eyebrow && <div className="eyebrow mb-1">{eyebrow}</div>}
        <h1 className="page-title">{title}</h1>
        {description && <p className="page-subtitle">{description}</p>}
      </div>
      {action && <div className="flex flex-wrap items-center gap-2">{action}</div>}
    </div>
  );
}

export function Empty({
  title,
  description,
  action,
  icon,
}: {
  title: string;
  description: string;
  action?: ReactNode;
  icon?: ReactNode;
}) {
  return (
    <div className="card flex min-h-[210px] flex-col items-center justify-center px-6 py-10 text-center">
      <div className="mb-3 flex h-10 w-10 items-center justify-center rounded border border-[#D4CCBC] bg-[#F6F2EA] text-[#7B5902] dark:border-[#2C3038] dark:bg-[#181A1E] dark:text-[#EEC067]">
        {icon ?? <Layers size={18} strokeWidth={1.5} />}
      </div>
      <h3 className="font-display text-base font-bold text-[#14213D] dark:text-[#FAF7F2]">{title}</h3>
      <p className="mt-1 max-w-sm text-xs leading-5 text-[#3E4A63] dark:text-[#C5C9D0]">
        {description}
      </p>
      {action && <div className="mt-4">{action}</div>}
    </div>
  );
}

export function ErrorNotice({ message, onRetry }: { message: string; onRetry?: () => void }) {
  return (
    <div
      role="alert"
      className="flex flex-wrap items-start justify-between gap-3 rounded border border-[#F0B4AE] bg-[#FFDAD6] px-4 py-3 text-xs text-[#93000A] dark:border-[#7A272E] dark:bg-[#4A1519] dark:text-[#FFB4AB]"
    >
      <div className="flex items-start gap-2.5">
        <AlertCircle size={16} strokeWidth={1.5} className="mt-0.5 shrink-0 text-[#BA1A1A] dark:text-[#FFB4AB]" />
        <span className="leading-5">{message}</span>
      </div>
      {onRetry && (
        <button
          type="button"
          onClick={onRetry}
          className="rounded-sm border border-[#F0B4AE] bg-white px-2.5 py-1 text-xs font-semibold text-[#BA1A1A] transition-colors hover:bg-[#FFF5F4] dark:border-[#7A272E] dark:bg-[#1C1E22] dark:text-[#FFB4AB] dark:hover:bg-[#24272D]"
        >
          Retry
        </button>
      )}
    </div>
  );
}

export function Loading({ label = 'Loading…' }: { label?: string }) {
  return (
    <div className="flex items-center gap-2.5 py-12 text-[13px] text-[#3E4A63] dark:text-[#C5C9D0]">
      <LoaderCircle size={16} strokeWidth={1.5} className="animate-spin text-[#7B5902] dark:text-[#EEC067]" />
      <span>{label}</span>
    </div>
  );
}

/**
 * Micro-interaction #2: Animated Checkmark Draw
 * Reusable SVG checkmark using stroke-dasharray / stroke-dashoffset animation.
 * Always render only after real backend confirmation.
 */
export function AnimatedCheckmark({
  size = 18,
  className,
  label,
}: {
  size?: number;
  className?: string;
  label?: string;
}) {
  return (
    <span
      data-testid="animated-checkmark"
      aria-label={label}
      aria-hidden={label ? undefined : true}
      className={cn('atlas-check-wrap inline-flex shrink-0 items-center justify-center text-[#166534] dark:text-[#4ADE80]', className)}
    >
      <svg
        width={size}
        height={size}
        viewBox="0 0 24 24"
        fill="none"
        stroke="currentColor"
        strokeWidth="2.1"
        strokeLinecap="round"
        strokeLinejoin="round"
      >
        <circle className="atlas-check-circle" cx="12" cy="12" r="9.5" />
        <path className="atlas-check-path" d="M8 12.5l2.7 2.7L16.5 9.2" />
      </svg>
    </span>
  );
}

/**
 * Micro-interaction #3: Delete Collapse
 * Smoothly collapses height, opacity, and vertical spacing before removing a deleted element.
 */
export function CollapsibleDeleteItem({
  collapsing,
  children,
  className,
  testId,
}: {
  collapsing: boolean;
  children: ReactNode;
  className?: string;
  testId?: string;
}) {
  return (
    <div
      data-testid={testId}
      data-collapsing={collapsing ? 'true' : 'false'}
      aria-hidden={collapsing ? true : undefined}
      className={cn('delete-collapse', className)}
    >
      <div className="delete-collapse-inner">{children}</div>
    </div>
  );
}

export function SuccessNotice({ message }: { message: string }) {
  return (
    <div
      role="status"
      data-testid="success-notice"
      className="flex items-center gap-2 rounded border border-[#B7DFC2] bg-[#E6F4EA] px-4 py-2.5 text-xs font-medium text-[#166534] dark:border-[#1F5C44] dark:bg-[#102B22] dark:text-[#4ADE80]"
    >
      <AnimatedCheckmark size={16} />
      <span>{message}</span>
    </div>
  );
}

export function LinkArrow({
  children,
  label,
  onClick,
  className,
}: {
  children?: ReactNode;
  label?: string;
  onClick?: () => void;
  className?: string;
}) {
  const inner = (
    <>
      <span>{children ?? label}</span>
      <ChevronRight size={13} strokeWidth={1.75} />
    </>
  );
  const cls = cn(
    'inline-flex items-center gap-1 text-xs font-semibold text-[#7B5902] transition-colors hover:text-[#14213D] dark:text-[#EEC067] dark:hover:text-[#FAF7F2]',
    className,
  );
  if (!onClick) {
    return <span className={cls}>{inner}</span>;
  }
  return (
    <button type="button" onClick={onClick} className={cls}>
      {inner}
    </button>
  );
}

/**
 * Reference Interaction #2: Tab Pill Glide
 * Smoothly glides a navy/cream pill indicator across segmented tabs.
 */
export function SegmentedTabs<T extends string>({
  items,
  value,
  onChange,
  ariaLabel,
  testId,
  itemTestIdPrefix,
  className,
}: {
  items: ReadonlyArray<{ id: T; label: string; icon?: ReactNode; disabled?: boolean }>;
  value: T;
  onChange: (next: T) => void;
  ariaLabel: string;
  testId?: string;
  itemTestIdPrefix?: string;
  className?: string;
}) {
  const containerRef = useRef<HTMLDivElement>(null);
  const btnRefs = useRef<Record<string, HTMLButtonElement | null>>({});
  const [pill, setPill] = useState<{ left: number; width: number; ready: boolean }>({
    left: 0,
    width: 0,
    ready: false,
  });

  const syncPill = () => {
    const btn = btnRefs.current[value];
    if (!btn) return;
    setPill({ left: btn.offsetLeft, width: btn.offsetWidth, ready: true });
  };

  useLayoutEffect(() => {
    syncPill();
  }, [value, items.length]);

  useEffect(() => {
    if (typeof window === 'undefined') return;
    window.addEventListener('resize', syncPill);
    return () => window.removeEventListener('resize', syncPill);
  }, [value]);

  return (
    <div
      ref={containerRef}
      role="tablist"
      aria-label={ariaLabel}
      data-testid={testId}
      className={cn(
        'relative inline-flex items-center gap-0.5 rounded border border-[#D4CCBC] bg-[#F6F2EA] p-1 dark:border-[#2C3038] dark:bg-[#181A1E]',
        className,
      )}
    >
      {pill.ready && pill.width > 0 && (
        <span
          aria-hidden="true"
          className="pointer-events-none absolute bottom-1 top-1 rounded-sm bg-[#14213D] shadow-xs transition-[transform,width] duration-tab-pill-glide ease-tab-pill-glide dark:bg-[#FAF7F2]"
          style={{ width: pill.width, transform: `translateX(${pill.left - 4}px)` }}
        />
      )}
      {items.map(item => {
        const active = item.id === value;
        return (
          <button
            key={item.id}
            ref={el => {
              btnRefs.current[item.id] = el;
            }}
            type="button"
            role="tab"
            disabled={item.disabled}
            aria-selected={active}
            data-testid={itemTestIdPrefix ? `${itemTestIdPrefix}-${item.id}` : undefined}
            onClick={() => onChange(item.id)}
            className={cn(
              'relative z-10 inline-flex items-center gap-1.5 rounded-sm px-2.5 py-1 text-xs font-semibold transition-colors duration-state-change focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[#7B5902]/40 dark:focus-visible:ring-[#EEC067]/45',
              active
                ? pill.ready
                  ? 'text-[#FAF7F2] dark:text-[#0E0F11]'
                  : 'bg-[#14213D] text-[#FAF7F2] dark:bg-[#FAF7F2] dark:text-[#0E0F11]'
                : 'text-[#3E4A63] hover:text-[#14213D] dark:text-[#C5C9D0] dark:hover:text-[#FAF7F2]',
            )}
          >
            {item.icon}
            <span>{item.label}</span>
          </button>
        );
      })}
    </div>
  );
}

/**
 * Reference Interaction #3: Realistic Skeleton Handoff for Dashboards
 */
export function DashboardSkeleton() {
  return (
    <div
      data-testid="dashboard-skeleton"
      aria-busy="true"
      aria-label="Loading dashboard content"
      className="space-y-4 rounded-md border border-[#D4CCBC] bg-[#F6F2EA]/80 p-4 transition-opacity duration-skeleton-handoff ease-skeleton-handoff dark:border-[#2C3038] dark:bg-[#141619]/90"
    >
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="space-y-2">
          <div className="skeleton-shimmer h-5 w-52 rounded-sm" />
          <div className="skeleton-shimmer h-3 w-72 rounded-sm" />
        </div>
        <div className="flex items-center gap-2">
          <div className="skeleton-shimmer h-8 w-24 rounded-full" />
          <div className="skeleton-shimmer h-8 w-20 rounded-full" />
        </div>
      </div>
      <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 xl:grid-cols-4">
        {[0, 1, 2, 3].map(i => (
          <div key={i} className="rounded-md border border-[#D4CCBC] bg-white p-4 dark:border-[#2C3038] dark:bg-[#1C1E22]">
            <div className="skeleton-shimmer h-3 w-24 rounded-sm" />
            <div className="skeleton-shimmer mt-3 h-7 w-32 rounded-sm" />
            <div className="skeleton-shimmer mt-2 h-3 w-20 rounded-sm" />
          </div>
        ))}
      </div>
      <div className="grid grid-cols-12 gap-3.5">
        <div className="col-span-12 rounded-md border border-[#D4CCBC] bg-white p-4 lg:col-span-6 dark:border-[#2C3038] dark:bg-[#1C1E22]">
          <div className="skeleton-shimmer h-4 w-40 rounded-sm" />
          <div className="skeleton-shimmer mt-4 h-[220px] w-full rounded" />
        </div>
        <div className="col-span-12 rounded-md border border-[#D4CCBC] bg-white p-4 lg:col-span-6 dark:border-[#2C3038] dark:bg-[#1C1E22]">
          <div className="skeleton-shimmer h-4 w-44 rounded-sm" />
          <div className="skeleton-shimmer mt-4 h-[220px] w-full rounded" />
        </div>
      </div>
    </div>
  );
}
