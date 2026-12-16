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
          ? 'inline-flex items-center justify-center gap-2 rounded-lg border border-[#F1C5C5] bg-[#FDEEEE] px-3.5 py-2 text-sm font-medium text-[#C45151] transition-colors hover:bg-[#F9DFDF] dark:border-[#D97777]/35 dark:bg-[#D97777]/12 dark:text-[#D97777] dark:hover:bg-[#D97777]/20'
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
        <span className="mb-1.5 block text-xs font-semibold text-[#3B4D48] dark:text-[#C8CFD1]">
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
      'border-[#E1E8E5] bg-[#F7F9F8] text-[#687873] dark:border-[#292F30] dark:bg-[#101213] dark:text-[#C8CFD1]',
    good: 'border-[#B7E4D6] bg-[#E6F6EF] text-[#168B61] dark:border-[#55B88A]/35 dark:bg-[#55B88A]/14 dark:text-[#55B88A]',
    warn: 'border-[#EAD5A7] bg-[#FDF6E7] text-[#A97928] dark:border-[#D6A85C]/35 dark:bg-[#D6A85C]/14 dark:text-[#D6A85C]',
    accent:
      'border-[#B7E4D6] bg-[#E2F5EF] text-[#0D9B78] dark:border-[#55BFA3]/35 dark:bg-[#55BFA3]/15 dark:text-[#55BFA3]',
    danger:
      'border-[#F1C5C5] bg-[#FDEEEE] text-[#C45151] dark:border-[#D97777]/35 dark:bg-[#D97777]/14 dark:text-[#D97777]',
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
    <div className="mb-6 flex flex-wrap items-end justify-between gap-4 border-b border-[#E1E8E5] pb-5 dark:border-[#292F30]">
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
      <div className="mb-4 flex h-12 w-12 items-center justify-center rounded-xl border border-[#B7E4D6] bg-[#E2F5EF] text-[#0D9B78] dark:border-[#55BFA3]/35 dark:bg-[#55BFA3]/15 dark:text-[#55BFA3]">
        {icon ?? <Sparkles size={22} />}
      </div>
      <h3 className="font-display text-base font-bold text-[#172421] dark:text-[#F2F4F5]">{title}</h3>
      <p className="mt-1.5 max-w-sm text-xs leading-5 text-[#687873] dark:text-[#A3AAAD]">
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
      className="flex flex-wrap items-start justify-between gap-3 rounded-xl border border-[#F1C5C5] bg-[#FDEEEE] px-4 py-3 text-xs text-[#A84141] dark:border-[#D97777]/35 dark:bg-[#D97777]/12 dark:text-[#D97777]"
    >
      <div className="flex items-start gap-2.5">
        <AlertCircle size={16} className="mt-0.5 shrink-0 text-[#C45151] dark:text-[#D97777]" />
        <span className="leading-5">{message}</span>
      </div>
      {onRetry && (
        <button
          type="button"
          onClick={onRetry}
          className="rounded-md border border-[#F1C5C5] bg-white px-2.5 py-1 text-xs font-semibold text-[#C45151] hover:bg-[#FDEEEE] dark:border-[#D97777]/40 dark:bg-[#151819] dark:text-[#D97777] dark:hover:bg-[#1B1F20]"
        >
          Retry
        </button>
      )}
    </div>
  );
}

export function Loading({ label = 'Loading…' }: { label?: string }) {
  return (
    <div className="flex items-center gap-2.5 py-12 text-sm text-[#687873] dark:text-[#A3AAAD]">
      <LoaderCircle size={18} className="animate-spin text-[#0D9B78] dark:text-[#55BFA3]" />
      {label}
    </div>
  );
}

export function MiniSuccess({ children }: { children: ReactNode }) {
  return (
    <span className="inline-flex items-center gap-1.5 text-xs font-medium text-[#168B61] dark:text-[#55B88A]">
      <CheckCircle2 size={14} className="text-[#168B61] dark:text-[#55B88A]" />
      {children}
    </span>
  );
}

export function LinkArrow({ children }: { children: ReactNode }) {
  return (
    <span className="inline-flex items-center gap-1 font-semibold text-[#0D9B78] hover:text-[#0A8265] dark:text-[#55BFA3] dark:hover:text-[#55BFA3]">
      {children}
      <ChevronRight size={14} />
    </span>
  );
}
