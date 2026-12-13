import type { ReactNode, ButtonHTMLAttributes, InputHTMLAttributes } from 'react';
import { LoaderCircle, AlertCircle, CheckCircle2, ChevronRight, Sparkles } from 'lucide-react';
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
          ? 'inline-flex items-center justify-center gap-2 rounded-lg border border-red-200 bg-red-50 px-3.5 py-2 text-sm font-medium text-red-600 transition-colors hover:bg-red-100 dark:border-[#F87171]/35 dark:bg-[#F87171]/12 dark:text-[#F87171] dark:hover:bg-[#F87171]/20'
          : 'icon-button';
  return (
    <button {...props} className={cn(variantClass, className)} disabled={busy || props.disabled}>
      {busy && <LoaderCircle size={15} className="animate-spin" />}
      {children}
    </button>
  );
}

export function Input({ label, className, ...props }: InputHTMLAttributes<HTMLInputElement> & { label?: string }) {
  return (
    <label className="block">
      {label && (
        <span className="mb-1.5 block text-xs font-semibold text-[#334155] dark:text-[#CBD5E1]">
          {label}
        </span>
      )}
      <input className={cn('field', className)} {...props} />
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
      'border-[#E2E8F0] bg-[#F8FAFC] text-[#475569] dark:border-[#29384F] dark:bg-[#111C31] dark:text-[#CBD5E1]',
    good: 'border-emerald-200 bg-[#ECFDF5] text-[#059669] dark:border-[#34D399]/35 dark:bg-[#34D399]/14 dark:text-[#34D399]',
    warn: 'border-amber-200 bg-[#FFFBEB] text-[#D97706] dark:border-[#FBBF24]/35 dark:bg-[#FBBF24]/14 dark:text-[#FBBF24]',
    accent:
      'border-[#BFDBFE] bg-[#EFF6FF] text-[#2563EB] dark:border-[#60A5FA]/35 dark:bg-[#60A5FA]/15 dark:text-[#60A5FA]',
    danger:
      'border-red-200 bg-[#FEF2F2] text-[#DC2626] dark:border-[#F87171]/35 dark:bg-[#F87171]/14 dark:text-[#F87171]',
  };
  return (
    <span
      className={cn(
        'inline-flex items-center gap-1.5 whitespace-nowrap rounded-full border px-2.5 py-0.5 text-[11px] font-semibold',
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
    <div className="mb-6 flex flex-wrap items-end justify-between gap-4 border-b border-[#E2E8F0] pb-5 dark:border-[#29384F]">
      <div>
        {eyebrow && <div className="eyebrow mb-1.5">{eyebrow}</div>}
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
    <div className="card flex min-h-[230px] flex-col items-center justify-center px-6 py-10 text-center">
      <div className="mb-4 flex h-12 w-12 items-center justify-center rounded-xl border border-[#BFDBFE] bg-[#EFF6FF] text-[#2563EB] dark:border-[#60A5FA]/35 dark:bg-[#60A5FA]/15 dark:text-[#60A5FA]">
        {icon ?? <Sparkles size={22} />}
      </div>
      <h3 className="font-display text-base font-bold text-[#111827] dark:text-[#F1F5F9]">{title}</h3>
      <p className="mt-1.5 max-w-sm text-xs leading-5 text-[#64748B] dark:text-[#94A3B8]">
        {description}
      </p>
      {action && <div className="mt-5">{action}</div>}
    </div>
  );
}

export function ErrorNotice({ message, onRetry }: { message: string; onRetry?: () => void }) {
  return (
    <div
      role="alert"
      className="flex flex-wrap items-start justify-between gap-3 rounded-xl border border-red-200 bg-[#FEF2F2] px-4 py-3 text-xs text-[#B91C1C] dark:border-[#F87171]/35 dark:bg-[#F87171]/12 dark:text-[#FCA5A5]"
    >
      <div className="flex items-start gap-2.5">
        <AlertCircle size={16} className="mt-0.5 shrink-0 text-[#EF4444] dark:text-[#F87171]" />
        <span className="leading-5">{message}</span>
      </div>
      {onRetry && (
        <button
          type="button"
          onClick={onRetry}
          className="rounded-md border border-red-200 bg-white px-2.5 py-1 text-xs font-semibold text-[#DC2626] hover:bg-red-50 dark:border-[#F87171]/40 dark:bg-[#172338] dark:text-[#F87171] dark:hover:bg-[#1E2D47]"
        >
          Retry
        </button>
      )}
    </div>
  );
}

export function Loading({ label = 'Loading…' }: { label?: string }) {
  return (
    <div className="flex items-center gap-2.5 py-12 text-sm text-[#64748B] dark:text-[#94A3B8]">
      <LoaderCircle size={18} className="animate-spin text-[#2563EB] dark:text-[#60A5FA]" />
      {label}
    </div>
  );
}

export function MiniSuccess({ children }: { children: ReactNode }) {
  return (
    <span className="inline-flex items-center gap-1.5 text-xs font-medium text-[#059669] dark:text-[#34D399]">
      <CheckCircle2 size={14} className="text-[#10B981] dark:text-[#34D399]" />
      {children}
    </span>
  );
}

export function LinkArrow({ children }: { children: ReactNode }) {
  return (
    <span className="inline-flex items-center gap-1 font-semibold text-[#2563EB] hover:text-[#1D4ED8] dark:text-[#60A5FA] dark:hover:text-[#93C5FD]">
      {children}
      <ChevronRight size={14} />
    </span>
  );
}
