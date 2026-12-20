import type { ReactNode, ButtonHTMLAttributes, InputHTMLAttributes } from 'react';
import { LoaderCircle, AlertCircle, CheckCircle2, ChevronRight, Layers } from 'lucide-react';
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
          ? 'inline-flex items-center justify-center gap-2 rounded-full border border-[#F1C5C5] bg-[#FDEEEE] px-3.5 py-1.5 text-[13px] font-medium text-[#C45151] transition-colors duration-150 hover:bg-[#F9DFDF] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[#C45151]/30 dark:border-[#D97777]/35 dark:bg-[#D97777]/12 dark:text-[#D97777] dark:hover:bg-[#D97777]/20'
          : 'icon-button';
  return (
    <button {...props} className={cn(variantClass, className)} disabled={busy || props.disabled}>
      {busy && <LoaderCircle size={15} strokeWidth={1.5} className="animate-spin" />}
      {children}
    </button>
  );
}

export function Input({ label, className, ...props }: InputHTMLAttributes<HTMLInputElement> & { label?: string }) {
  return (
    <label className="block">
      {label && (
        <span className="mb-1.5 block text-xs font-medium text-[#172421] dark:text-[#F1F3F2]">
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
      'border-[#E1E8E5] bg-[#F1F5F3] text-[#687873] dark:border-[#292F30] dark:bg-[#1B1F20] dark:text-[#9AA3A0]',
    good: 'border-[#B7E4D6] bg-[#E6F6EF] text-[#168B61] dark:border-[#55B88A]/30 dark:bg-[#55B88A]/12 dark:text-[#55B88A]',
    warn: 'border-[#EAD5A7] bg-[#FDF6E7] text-[#A97928] dark:border-[#D6A85C]/30 dark:bg-[#D6A85C]/12 dark:text-[#D6A85C]',
    accent:
      'border-[#B7E4D6] bg-[#E6F5F0] text-[#0D9B78] dark:border-[#28453E] dark:bg-[#192B27] dark:text-[#55BFA3]',
    danger:
      'border-[#F1C5C5] bg-[#FDEEEE] text-[#C45151] dark:border-[#D97777]/30 dark:bg-[#D97777]/12 dark:text-[#D97777]',
  };
  return (
    <span
      className={cn(
        'inline-flex items-center gap-1.5 whitespace-nowrap rounded-md border px-2 py-0.5 text-[11px] font-medium tabular-nums',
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
    <div className="mb-6 flex flex-wrap items-end justify-between gap-4 border-b border-[#E1E8E5] pb-5 dark:border-[#292F30]">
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
      <div className="mb-3 flex h-10 w-10 items-center justify-center rounded-lg border border-[#E1E8E5] bg-[#F1F5F3] text-[#687873] dark:border-[#292F30] dark:bg-[#1B1F20] dark:text-[#9AA3A0]">
        {icon ?? <Layers size={18} strokeWidth={1.5} />}
      </div>
      <h3 className="font-display text-sm font-semibold text-[#172421] dark:text-[#F1F3F2]">{title}</h3>
      <p className="mt-1 max-w-sm text-xs leading-5 text-[#687873] dark:text-[#9AA3A0]">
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
      className="flex flex-wrap items-start justify-between gap-3 rounded-lg border border-[#F1C5C5] bg-[#FDEEEE] px-4 py-3 text-xs text-[#A84141] dark:border-[#D97777]/35 dark:bg-[#D97777]/12 dark:text-[#D97777]"
    >
      <div className="flex items-start gap-2.5">
        <AlertCircle size={16} strokeWidth={1.5} className="mt-0.5 shrink-0 text-[#C45151] dark:text-[#D97777]" />
        <span className="leading-5">{message}</span>
      </div>
      {onRetry && (
        <button
          type="button"
          onClick={onRetry}
          className="rounded-md border border-[#F1C5C5] bg-white px-2.5 py-1 text-xs font-medium text-[#C45151] transition-colors hover:bg-[#FDEEEE] dark:border-[#D97777]/40 dark:bg-[#151819] dark:text-[#D97777] dark:hover:bg-[#1B1F20]"
        >
          Retry
        </button>
      )}
    </div>
  );
}

export function Loading({ label = 'Loading…' }: { label?: string }) {
  return (
    <div className="flex items-center gap-2.5 py-12 text-[13px] text-[#687873] dark:text-[#9AA3A0]">
      <LoaderCircle size={16} strokeWidth={1.5} className="animate-spin text-[#0D9B78] dark:text-[#55BFA3]" />
      {label}
    </div>
  );
}

export function MiniSuccess({ children }: { children: ReactNode }) {
  return (
    <span className="inline-flex items-center gap-1.5 text-xs font-medium text-[#168B61] dark:text-[#55B88A]">
      <CheckCircle2 size={14} strokeWidth={1.5} className="text-[#168B61] dark:text-[#55B88A]" />
      {children}
    </span>
  );
}

export function LinkArrow({ children }: { children: ReactNode }) {
  return (
    <span className="inline-flex items-center gap-1 text-xs font-medium text-[#0D9B78] transition-colors hover:text-[#0A8265] dark:text-[#55BFA3] dark:hover:text-[#44AA8F]">
      {children}
      <ChevronRight size={14} strokeWidth={1.5} />
    </span>
  );
}
