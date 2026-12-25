import { useEffect, useMemo, useState } from 'react';
import { Mail, Paperclip, Send, X } from 'lucide-react';
import { toast } from 'sonner';
import type { EmailAccount } from '../lib/api';
import { api } from '../lib/api';
import { sanitizeErrorMessage } from '../lib/errorSanitizer';
import {
  useFormValidation,
  validateEmailList,
  validateRequired,
} from '../lib/validation';
import { Button, Empty, FieldError, Input } from './UI';
import MinimalPillSelect from './MinimalPillSelect';

export default function EmailCompose({
  chatId,
  messageId,
  accounts,
  close,
}: {
  chatId: number;
  messageId: number;
  accounts: EmailAccount[];
  close: () => void;
}) {
  const [sender, setSender] = useState(
    accounts.find(x => x.is_default)?.id ?? accounts[0]?.id ?? 0,
  );
  const [recipients, setRecipients] = useState('');
  const [subject, setSubject] = useState('');
  const [body, setBody] = useState('');
  const [attach, setAttach] = useState(true);
  const [drafting, setDrafting] = useState(false);
  const [sending, setSending] = useState(false);

  const validators = useMemo(
    () => ({
      recipients: (v: string) => validateEmailList(v, 'Recipient email'),
      subject: (v: string) => validateRequired(v, 'Subject'),
      body: (v: string) => validateRequired(v, 'Message'),
    }),
    [],
  );
  const validation = useFormValidation(validators);
  const formValues = { recipients, subject, body };

  useEffect(() => {
    let mounted = true;
    setDrafting(true);
    api
      .draft(chatId, messageId)
      .then(draft => {
        if (mounted) {
          setSubject(draft.subject);
          setBody(draft.body);
        }
      })
      .catch(() => {
        if (mounted) toast.error('Unable to prepare a draft; enter one manually.');
      })
      .finally(() => {
        if (mounted) setDrafting(false);
      });
    return () => {
      mounted = false;
    };
  }, [chatId, messageId]);

  async function send(e: React.FormEvent) {
    e.preventDefault();
    if (!validation.validateAll(formValues)) return;
    setSending(true);
    try {
      await api.sendEmail({
        chat_id: chatId,
        message_id: messageId,
        sender_id: sender,
        recipients: recipients.trim(),
        subject: subject.trim(),
        body,
        attach_excel: attach,
      });
      toast.success('Email report sent');
      close();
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
        if (e.target === e.currentTarget) close();
      }}
    >
      <div
        role="dialog"
        aria-modal="true"
        aria-label="Email report"
        className="card w-full max-w-xl overflow-hidden shadow-float dark:shadow-[0_16px_40px_rgba(0,0,0,0.6)]"
      >
        <div className="flex items-center justify-between border-b border-[#D4CCBC] bg-[#FCF9F4] px-6 py-4 dark:border-[#2C3038] dark:bg-[#141619]">
          <div className="flex items-center gap-3">
            <div className="flex h-8 w-8 items-center justify-center rounded-lg border border-[#D4CCBC] bg-white text-[#3E4A63] dark:border-[#2C3038] dark:bg-[#1C1E22] dark:text-[#C5C9D0]">
              <Mail size={16} strokeWidth={1.5} />
            </div>
            <div>
              <h2 className="font-display text-[15px] font-semibold text-[#14213D] dark:text-[#FAF7F2]">
                Share analysis
              </h2>
              <p className="mt-0.5 text-xs text-[#3E4A63] dark:text-[#C5C9D0]">
                Email query results with an optional Excel workbook attachment
              </p>
            </div>
          </div>
          <button type="button" onClick={close} className="icon-button" aria-label="Close">
            <X size={16} strokeWidth={1.5} />
          </button>
        </div>

        {accounts.length === 0 ? (
          <div className="p-6">
            <Empty
              title="No email account connected"
              description="Add an SMTP sender account in Settings → Email Reports before sending results."
            />
            <Button variant="ghost" className="mt-5 w-full" onClick={close}>
              Close
            </Button>
          </div>
        ) : (
          <form className="space-y-4 p-6" onSubmit={send} noValidate>
            <div className="block">
              <span className="mb-1.5 block text-xs font-semibold text-[#3B4D48] dark:text-[#C5C9D0]">
                From account
              </span>
              <MinimalPillSelect
                ariaLabel="From account"
                fullWidth
                size="md"
                alignText="left"
                value={String(sender)}
                onChange={val => setSender(Number(val))}
                options={accounts.map(a => ({
                  value: String(a.id),
                  label: a.email,
                }))}
              />
            </div>

            <Input
              label="To"
              type="text"
              placeholder="recipient@company.com"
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
                Message
              </span>
              <textarea
                aria-invalid={validation.errors.body ? true : undefined}
                aria-describedby={validation.errors.body ? 'email-body-error' : undefined}
                className={`field min-h-[120px] resize-y ${
                  validation.errors.body
                    ? 'border-[#BA1A1A] focus:border-[#BA1A1A] focus:ring-[#BA1A1A]/20 dark:border-[#FFB4AB] dark:focus:border-[#FFB4AB]'
                    : ''
                }`}
                value={body}
                onChange={e => {
                  const next = e.target.value;
                  setBody(next);
                  validation.onChangeField('body', { ...formValues, body: next });
                }}
                onBlur={() => validation.onBlurField('body', formValues)}
              />
              <FieldError id="email-body-error" message={validation.errors.body} />
            </label>

            <label className="flex cursor-pointer items-center gap-2.5 rounded-xl border border-[#D4CCBC] bg-[#FCF9F4] px-3.5 py-2.5 text-xs font-medium text-[#3B4D48] dark:border-[#2C3038] dark:bg-[#141619] dark:text-[#C5C9D0]">
              <input
                type="checkbox"
                checked={attach}
                onChange={e => setAttach(e.target.checked)}
                className="accent-[#14213D] dark:accent-[#EEC067]"
              />
              <Paperclip size={15} className="text-[#14213D] dark:text-[#EEC067]" />
              Attach Excel workbook (`.xlsx`)
            </label>

            <div className="flex justify-end gap-2.5 border-t border-[#D4CCBC] pt-4 dark:border-[#2C3038]">
              <Button type="button" variant="ghost" onClick={close}>
                Cancel
              </Button>
              <Button busy={sending || drafting} type="submit">
                {drafting ? (
                  'Preparing draft…'
                ) : (
                  <>
                    <Send size={14} /> Send Report
                  </>
                )}
              </Button>
            </div>
          </form>
        )}
      </div>
    </div>
  );
}
