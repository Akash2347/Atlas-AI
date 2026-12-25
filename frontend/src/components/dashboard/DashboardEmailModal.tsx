import { useEffect, useMemo, useState } from 'react';
import { FileText, LoaderCircle, Mail, Send, X } from 'lucide-react';
import { toast } from 'sonner';
import { api, type DashboardFilter, type EmailAccount } from '../../lib/api';
import { sanitizeErrorMessage } from '../../lib/errorSanitizer';
import {
  useFormValidation,
  validateEmailList,
  validateRequired,
} from '../../lib/validation';
import { Button, Empty, Input } from '../UI';
import MinimalPillSelect from '../MinimalPillSelect';

type Props = {
  dashboardId: string;
  dashboardTitle: string;
  displayCurrency: string;
  isConverted: boolean;
  filters: DashboardFilter[];
  initialAccounts?: EmailAccount[] | null;
  onClose: () => void;
};

function countActiveFilters(filters: DashboardFilter[]): number {
  let count = 0;
  for (const f of filters) {
    const v = f.value;
    if (v === null || v === undefined || v === '') continue;
    if (Array.isArray(v) && v.length === 0) continue;
    if (typeof v === 'object' && !Array.isArray(v) && !v.from && !v.to) continue;
    count++;
  }
  return count;
}

export default function DashboardEmailModal({
  dashboardId,
  dashboardTitle,
  displayCurrency,
  isConverted,
  filters,
  initialAccounts = null,
  onClose,
}: Props) {
  const [accounts, setAccounts] = useState<EmailAccount[]>(initialAccounts ?? []);
  const [loadingAccounts, setLoadingAccounts] = useState(initialAccounts === null);
  const [senderId, setSenderId] = useState<number>(
    initialAccounts?.find(a => a.is_default)?.id ?? initialAccounts?.[0]?.id ?? 0,
  );
  const [recipients, setRecipients] = useState('');
  const [subject, setSubject] = useState(
    `Atlas Dashboard: ${dashboardTitle}${displayCurrency ? ` (${displayCurrency})` : ''}`,
  );
  const [body, setBody] = useState('');
  const [sending, setSending] = useState(false);

  const activeFilterCount = useMemo(() => countActiveFilters(filters), [filters]);
  const pdfSlug = useMemo(() => {
    const clean = dashboardTitle.replace(/[^a-zA-Z0-9_-]+/g, '_').replace(/^_+|_+$/g, '').slice(0, 36) || 'dashboard';
    return `atlas-${clean}-${(displayCurrency || 'INR').toLowerCase()}.pdf`;
  }, [dashboardTitle, displayCurrency]);

  const validators = useMemo(
    () => ({
      recipients: (v: string) => validateEmailList(v, 'Recipient email'),
      subject: (v: string) => validateRequired(v, 'Subject'),
    }),
    [],
  );
  const validation = useFormValidation(validators);
  const formValues = { recipients, subject };

  useEffect(() => {
    if (initialAccounts !== null) return;
    let active = true;
    setLoadingAccounts(true);
    api
      .emailAccounts()
      .then(list => {
        if (!active) return;
        setAccounts(list);
        const def = list.find(a => a.is_default)?.id ?? list[0]?.id ?? 0;
        setSenderId(def);
      })
      .catch(err => {
        if (active) {
          setAccounts([]);
          toast.error(sanitizeErrorMessage(err, 'email'));
        }
      })
      .finally(() => {
        if (active) setLoadingAccounts(false);
      });
    return () => {
      active = false;
    };
  }, [initialAccounts]);

  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape' && !sending) onClose();
    };
    document.addEventListener('keydown', onKeyDown);
    return () => document.removeEventListener('keydown', onKeyDown);
  }, [onClose, sending]);

  async function handleSubmit(e: React.FormEvent) {
    e.preventDefault();
    if (sending) return;
    if (!validation.validateAll(formValues)) return;
    setSending(true);
    try {
      await api.emailDashboard(dashboardId, {
        sender_id: senderId,
        recipients: recipients.trim(),
        subject: subject.trim(),
        body: body.trim(),
        converted: isConverted,
        currency: displayCurrency,
        filters,
      });
      toast.success('Dashboard emailed as PDF');
      onClose();
    } catch (err) {
      toast.error(sanitizeErrorMessage(err, 'email'));
    } finally {
      setSending(false);
    }
  }

  return (
    <div
      className="fixed inset-0 z-[70] flex items-center justify-center bg-black/55 px-4 py-6 backdrop-blur-[2px]"
      onMouseDown={e => {
        if (e.target === e.currentTarget && !sending) onClose();
      }}
    >
      <div
        role="dialog"
        aria-modal="true"
        aria-label="Email dashboard"
        data-testid="dashboard-email-modal"
        className="card w-full max-w-xl overflow-hidden shadow-float dark:shadow-[0_16px_40px_rgba(0,0,0,0.6)]"
      >
        {/* Header */}
        <div className="flex items-center justify-between border-b border-[#D4CCBC] bg-[#FCF9F4] px-6 py-4 dark:border-[#2C3038] dark:bg-[#141619]">
          <div className="flex items-center gap-3">
            <div className="flex h-8 w-8 items-center justify-center rounded-lg border border-[#D4CCBC] bg-white text-[#14213D] dark:border-[#2C3038] dark:bg-[#1C1E22] dark:text-[#EEC067]">
              <Mail size={16} strokeWidth={1.6} />
            </div>
            <div>
              <h2 className="font-display text-[15px] font-semibold text-[#14213D] dark:text-[#FAF7F2]">
                Email dashboard
              </h2>
              <p className="mt-0.5 text-xs text-[#3E4A63] dark:text-[#C5C9D0]">
                Send the complete dashboard as a formatted PDF report
              </p>
            </div>
          </div>
          <button
            type="button"
            disabled={sending}
            onClick={onClose}
            className="icon-button"
            aria-label="Close"
          >
            <X size={16} strokeWidth={1.5} />
          </button>
        </div>

        {/* Body */}
        {loadingAccounts ? (
          <div className="flex items-center justify-center gap-2 py-12 text-xs text-[#3E4A63] dark:text-[#C5C9D0]">
            <LoaderCircle size={15} className="animate-spin text-[#14213D] dark:text-[#EEC067]" />
            <span>Loading email accounts...</span>
          </div>
        ) : accounts.length === 0 ? (
          <div className="p-6" data-testid="dashboard-email-no-smtp">
            <Empty
              title="No email account configured"
              description="Add an SMTP sender account in Email Settings before sending dashboards."
            />
            <Button variant="ghost" className="mt-5 w-full" onClick={onClose}>
              Close
            </Button>
          </div>
        ) : (
          <form className="space-y-4 p-6" onSubmit={handleSubmit} noValidate>
            <div className="block">
              <span className="mb-1.5 block text-xs font-semibold text-[#3B4D48] dark:text-[#C5C9D0]">
                From account
              </span>
              <MinimalPillSelect
                ariaLabel="From account"
                fullWidth
                size="md"
                alignText="left"
                value={String(senderId)}
                onChange={val => setSenderId(Number(val))}
                options={accounts.map(a => ({
                  value: String(a.id),
                  label: a.email,
                }))}
              />
            </div>

            <Input
              label="To"
              type="text"
              placeholder="recipient@company.com, teammate@company.com"
              value={recipients}
              error={validation.errors.recipients}
              required
              onChange={e => {
                const next = e.target.value;
                setRecipients(next);
                validation.onChangeField('recipients', { ...formValues, recipients: next });
              }}
              onBlur={() => validation.onBlurField('recipients', formValues)}
            />

            <Input
              label="Subject"
              value={subject}
              error={validation.errors.subject}
              required
              onChange={e => {
                const next = e.target.value;
                setSubject(next);
                validation.onChangeField('subject', { ...formValues, subject: next });
              }}
              onBlur={() => validation.onBlurField('subject', formValues)}
            />

            <label className="block">
              <span className="mb-1.5 block text-xs font-semibold text-[#3B4D48] dark:text-[#C5C9D0]">
                Message <span className="font-normal text-[#6E778C] dark:text-[#8B919E]">(optional)</span>
              </span>
              <textarea
                placeholder="Add a brief note to accompany the attached PDF report..."
                className="field min-h-[88px] resize-y"
                value={body}
                onChange={e => setBody(e.target.value)}
              />
            </label>

            {/* PDF Attachment Summary Pill */}
            <div className="flex items-center justify-between gap-3 rounded-xl border border-[#D4CCBC] bg-[#FCF9F4] px-3.5 py-2.5 text-xs dark:border-[#2C3038] dark:bg-[#141619]">
              <div className="flex min-w-0 items-center gap-2.5">
                <FileText size={15} className="shrink-0 text-[#7B5902] dark:text-[#EEC067]" />
                <div className="min-w-0">
                  <div className="truncate font-semibold text-[#14213D] dark:text-[#FAF7F2]">
                    {pdfSlug}
                  </div>
                  <div className="text-[11px] text-[#3E4A63] dark:text-[#C5C9D0]">
                    PDF report · {displayCurrency}
                    {activeFilterCount > 0
                      ? ` · ${activeFilterCount} active filter${activeFilterCount === 1 ? '' : 's'}`
                      : ' · All data'}
                  </div>
                </div>
              </div>
              <span className="shrink-0 rounded-sm border border-[#B6C6F2] bg-[#D9E2FF] px-2 py-0.5 font-mono text-[10px] font-semibold uppercase text-[#0D1B36] dark:border-[#454C59] dark:bg-[#262A32] dark:text-[#EDF0FF]">
                PDF
              </span>
            </div>

            <div className="flex justify-end gap-2.5 border-t border-[#D4CCBC] pt-4 dark:border-[#2C3038]">
              <Button type="button" variant="ghost" disabled={sending} onClick={onClose}>
                Cancel
              </Button>
              <Button busy={sending} type="submit" data-testid="dashboard-email-submit">
                <Send size={14} strokeWidth={1.6} />
                {sending ? 'Sending...' : 'Send dashboard'}
              </Button>
            </div>
          </form>
        )}
      </div>
    </div>
  );
}
