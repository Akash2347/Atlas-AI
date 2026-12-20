import { useEffect, useState } from 'react';
import { Mail, Paperclip, Send, X } from 'lucide-react';
import { toast } from 'sonner';
import type { EmailAccount } from '../lib/api';
import { api } from '../lib/api';
import { sanitizeErrorMessage } from '../lib/errorSanitizer';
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
        <div className="flex items-center justify-between border-b border-[#E1E8E5] bg-[#F7F9F8] px-6 py-4 dark:border-[#292F30] dark:bg-[#101213]">
          <div className="flex items-center gap-3">
            <div className="flex h-8 w-8 items-center justify-center rounded-lg border border-[#E1E8E5] bg-white text-[#687873] dark:border-[#292F30] dark:bg-[#151819] dark:text-[#9AA3A0]">
              <Mail size={16} strokeWidth={1.5} />
            </div>
            <div>
              <h2 className="font-display text-[15px] font-semibold text-[#172421] dark:text-[#F1F3F2]">
                Share analysis
              </h2>
              <p className="mt-0.5 text-xs text-[#687873] dark:text-[#9AA3A0]">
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
          <form className="space-y-4 p-6" onSubmit={send}>
            <label className="block">
              <span className="mb-1.5 block text-xs font-semibold text-[#3B4D48] dark:text-[#C8CFD1]">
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
              <span className="mb-1.5 block text-xs font-semibold text-[#3B4D48] dark:text-[#C8CFD1]">
                Message
              </span>
              <textarea
                className="field min-h-[120px] resize-y"
                value={body}
                onChange={e => setBody(e.target.value)}
              />
            </label>

            <label className="flex cursor-pointer items-center gap-2.5 rounded-xl border border-[#E1E8E5] bg-[#F7F9F8] px-3.5 py-2.5 text-xs font-medium text-[#3B4D48] dark:border-[#292F30] dark:bg-[#101213] dark:text-[#C8CFD1]">
              <input
                type="checkbox"
                checked={attach}
                onChange={e => setAttach(e.target.checked)}
                className="accent-[#0D9B78] dark:accent-[#55BFA3]"
              />
              <Paperclip size={15} className="text-[#0D9B78] dark:text-[#55BFA3]" />
              Attach Excel workbook (`.xlsx`)
            </label>

            <div className="flex justify-end gap-2.5 border-t border-[#E1E8E5] pt-4 dark:border-[#292F30]">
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
