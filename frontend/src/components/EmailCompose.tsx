import { useEffect, useState } from 'react';
import { Mail, Paperclip, Send, X } from 'lucide-react';
import { toast } from 'sonner';
import type { EmailAccount } from '../lib/api';
import { api } from '../lib/api';
import { Button, Empty, Input } from './UI';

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
    setSending(true);
    try {
      await api.sendEmail({
        chat_id: chatId,
        message_id: messageId,
        sender_id: sender,
        recipients,
        subject,
        body,
        attach_excel: attach,
      });
      toast.success('Email report sent');
      close();
    } catch (err) {
      toast.error(err instanceof Error ? err.message : 'Unable to send report');
    } finally {
      setSending(false);
    }
  }

  return (
    <div
      className="fixed inset-0 z-[70] flex items-center justify-center bg-slate-900/55 px-4 py-6 backdrop-blur-[2px]"
      onMouseDown={e => {
        if (e.target === e.currentTarget) close();
      }}
    >
      <div
        role="dialog"
        aria-modal="true"
        aria-label="Email report"
        className="card w-full max-w-xl overflow-hidden shadow-float"
      >
        <div className="flex items-center justify-between border-b border-[#E2E8F0] bg-[#F8FAFC] px-6 py-4 dark:border-[#29384F] dark:bg-[#111C31]">
          <div className="flex items-center gap-3">
            <div className="flex h-9 w-9 items-center justify-center rounded-lg border border-[#BFDBFE] bg-[#EFF6FF] text-[#2563EB] dark:border-[#60A5FA]/35 dark:bg-[#60A5FA]/15 dark:text-[#60A5FA]">
              <Mail size={18} />
            </div>
            <div>
              <h2 className="font-display text-base font-bold text-[#111827] dark:text-[#F1F5F9]">
                Share Analysis
              </h2>
              <p className="mt-0.5 text-xs text-[#64748B] dark:text-[#94A3B8]">
                Email query results with an optional Excel workbook attachment
              </p>
            </div>
          </div>
          <button type="button" onClick={close} className="icon-button" aria-label="Close">
            <X size={18} />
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
          <form className="space-y-4 p-6" onSubmit={send}>
            <label className="block">
              <span className="mb-1.5 block text-xs font-semibold text-[#334155] dark:text-[#CBD5E1]">
                From account
              </span>
              <select
                className="field"
                value={sender}
                onChange={e => setSender(Number(e.target.value))}
              >
                {accounts.map(a => (
                  <option key={a.id} value={a.id}>
                    {a.email}
                  </option>
                ))}
              </select>
            </label>

            <Input
              label="To"
              type="text"
              placeholder="recipient@company.com"
              value={recipients}
              required
              onChange={e => setRecipients(e.target.value)}
            />

            <Input
              label="Subject"
              value={subject}
              required
              onChange={e => setSubject(e.target.value)}
            />

            <label className="block">
              <span className="mb-1.5 block text-xs font-semibold text-[#334155] dark:text-[#CBD5E1]">
                Message
              </span>
              <textarea
                className="field min-h-[120px] resize-y"
                value={body}
                onChange={e => setBody(e.target.value)}
              />
            </label>

            <label className="flex cursor-pointer items-center gap-2.5 rounded-xl border border-[#E2E8F0] bg-[#F8FAFC] px-3.5 py-2.5 text-xs font-medium text-[#334155] dark:border-[#29384F] dark:bg-[#111C31] dark:text-[#CBD5E1]">
              <input
                type="checkbox"
                checked={attach}
                onChange={e => setAttach(e.target.checked)}
                className="accent-[#2563EB] dark:accent-[#60A5FA]"
              />
              <Paperclip size={15} className="text-[#2563EB] dark:text-[#60A5FA]" />
              Attach Excel workbook (`.xlsx`)
            </label>

            <div className="flex justify-end gap-2.5 border-t border-[#E2E8F0] pt-4 dark:border-[#29384F]">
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
