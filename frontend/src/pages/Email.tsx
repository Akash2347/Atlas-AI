import { useEffect, useState } from 'react';
import {
  Check,
  CheckCircle2,
  LockKeyhole,
  Mail,
  Plus,
  Send,
  ShieldCheck,
  Trash2,
  X,
} from 'lucide-react';
import { toast } from 'sonner';
import type { EmailAccount } from '../lib/api';
import { api } from '../lib/api';
import { Badge, Button, Empty, Input, Loading, SectionHeading } from '../components/UI';

export default function Email({ embedded = false }: { embedded?: boolean } = {}) {
  const [accounts, setAccounts] = useState<EmailAccount[]>([]);
  const [busy, setBusy] = useState(true);
  const [formOpen, setFormOpen] = useState(false);
  const [saving, setSaving] = useState(false);
  const [email, setEmail] = useState('');
  const [password, setPassword] = useState('');
  const [host, setHost] = useState('');
  const [port, setPort] = useState('');

  async function load() {
    try {
      setAccounts(await api.emailAccounts());
    } catch (err) {
      toast.error(err instanceof Error ? err.message : 'Unable to load accounts');
    } finally {
      setBusy(false);
    }
  }

  useEffect(() => {
    void load();
  }, []);

  async function add(e: React.FormEvent) {
    e.preventDefault();
    setSaving(true);
    try {
      await api.addEmail({
        email,
        password,
        smtp_host: host,
        ...(port ? { smtp_port: Number(port) } : {}),
      });
      toast.success('Email account saved');
      setFormOpen(false);
      setEmail('');
      setPassword('');
      setHost('');
      setPort('');
      await load();
    } catch (err) {
      toast.error(err instanceof Error ? err.message : 'Could not save account');
    } finally {
      setSaving(false);
    }
  }

  async function remove(id: number) {
    if (!window.confirm('Remove this email account?')) return;
    try {
      await api.deleteEmail(id);
      await load();
      toast.success('Email account removed');
    } catch (err) {
      toast.error(err instanceof Error ? err.message : 'Unable to remove account');
    }
  }

  async function setDefault(id: number) {
    try {
      await api.defaultEmail(id);
      await load();
      toast.success('Default sender updated');
    } catch (err) {
      toast.error(err instanceof Error ? err.message : 'Unable to update sender');
    }
  }

  return (
    <div className="space-y-6">
      {!embedded ? (
        <SectionHeading
          eyebrow="REPORTING"
          title="Email Reports"
          description="Connect an SMTP account to email formatted data tables and Excel attachments directly from query results."
          action={
            <Button onClick={() => setFormOpen(true)}>
              <Plus size={15} /> Add Email Account
            </Button>
          }
        />
      ) : (
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div>
            <h2 className="font-display text-base font-bold text-[#172421] dark:text-[#F2F4F5]">
              Email Report Accounts (SMTP)
            </h2>
            <p className="mt-0.5 text-xs text-[#687873] dark:text-[#A3AAAD]">
              Configure outgoing SMTP sender accounts for sharing query tables and Excel workbooks.
            </p>
          </div>
          <Button onClick={() => setFormOpen(true)}>
            <Plus size={15} /> Add Email Account
          </Button>
        </div>
      )}

      <div className="grid gap-5 lg:grid-cols-[1.2fr_0.8fr]">
        <section className="card p-6">
          <div className="mb-5 flex items-start justify-between gap-3">
            <div>
              <h3 className="font-display text-base font-bold text-[#172421] dark:text-[#F2F4F5]">
                Saved Sender Accounts
              </h3>
              <p className="mt-0.5 text-xs text-[#687873] dark:text-[#A3AAAD]">
                Choose your default sender address for outgoing analytical reports.
              </p>
            </div>
            <div className="flex h-9 w-9 items-center justify-center rounded-lg border border-[#B7E4D6] bg-[#E2F5EF] text-[#0D9B78] dark:border-[#55BFA3]/35 dark:bg-[#55BFA3]/15 dark:text-[#55BFA3]">
              <Mail size={17} />
            </div>
          </div>

          {busy ? (
            <Loading label="Loading email accounts…" />
          ) : accounts.length ? (
            <div className="space-y-2.5">
              {accounts.map(a => (
                <div
                  key={a.id}
                  className="flex flex-wrap items-center gap-3 rounded-xl border border-[#E1E8E5] bg-[#F7F9F8] p-3.5 dark:border-[#292F30] dark:bg-[#101213]"
                >
                  <div className="flex h-9 w-9 shrink-0 items-center justify-center rounded-lg border border-[#E1E8E5] bg-white text-[#0D9B78] dark:border-[#292F30] dark:bg-[#151819] dark:text-[#55BFA3]">
                    <Mail size={16} />
                  </div>
                  <div className="min-w-0 flex-1">
                    <p className="truncate text-xs font-bold text-[#172421] dark:text-[#F2F4F5]">
                      {a.email}
                    </p>
                    <p className="mt-0.5 truncate font-mono text-[11px] text-[#687873] dark:text-[#A3AAAD]">
                      {a.smtp_host}:{a.smtp_port}
                    </p>
                  </div>
                  {a.is_default ? (
                    <Badge tone="good">
                      <CheckCircle2 size={12} /> Default
                    </Badge>
                  ) : (
                    <button
                      type="button"
                      onClick={() => void setDefault(a.id)}
                      className="rounded-lg border border-[#CBD6D1] bg-white px-2.5 py-1 text-xs font-medium text-[#3B4D48] transition-colors hover:bg-[#E2F5EF] hover:text-[#0D9B78] dark:border-[#363E40] dark:bg-[#151819] dark:text-[#C8CFD1] dark:hover:bg-[#55BFA3]/15 dark:hover:text-[#55BFA3]"
                    >
                      Make default
                    </button>
                  )}
                  <button
                    type="button"
                    onClick={() => void remove(a.id)}
                    className="icon-button text-[#899791] hover:bg-[#FDEEEE] hover:text-[#C45151] dark:hover:bg-[#D97777]/15 dark:hover:text-[#D97777]"
                    aria-label="Remove account"
                  >
                    <Trash2 size={15} />
                  </button>
                </div>
              ))}
            </div>
          ) : (
            <Empty
              title="No email accounts configured"
              description="Connect an SMTP sender account to email query results and Excel attachments."
              action={
                <Button onClick={() => setFormOpen(true)}>
                  <Plus size={14} /> Add Account
                </Button>
              }
            />
          )}
        </section>

        <aside className="space-y-4">
          <div className="card p-6">
            <div className="flex h-10 w-10 items-center justify-center rounded-xl border border-[#B7E4D6] bg-[#E2F5EF] text-[#0D9B78] dark:border-[#55BFA3]/35 dark:bg-[#55BFA3]/15 dark:text-[#55BFA3]">
              <Send size={18} />
            </div>
            <h3 className="mt-3.5 font-display text-base font-bold text-[#172421] dark:text-[#F2F4F5]">
              Share Results in Seconds
            </h3>
            <p className="mt-2 text-xs leading-5 text-[#687873] dark:text-[#A3AAAD]">
              Click the mail icon inside any query result header to generate a clean report email
              and attach an Excel workbook with one click.
            </p>
            <div className="mt-4 space-y-2 text-xs font-medium text-[#3B4D48] dark:text-[#C8CFD1]">
              <div className="flex items-center gap-2">
                <Check size={14} className="text-[#168B61] dark:text-[#55B88A]" /> AI-drafted
                subject and summary
              </div>
              <div className="flex items-center gap-2">
                <Check size={14} className="text-[#168B61] dark:text-[#55B88A]" /> Formatted HTML
                result table
              </div>
              <div className="flex items-center gap-2">
                <Check size={14} className="text-[#168B61] dark:text-[#55B88A]" /> Optional `.xlsx`
                workbook attachment
              </div>
            </div>
          </div>

          <div className="flex items-start gap-3 rounded-xl border border-[#B7E4D6] bg-[#E6F6EF]/60 p-4 dark:border-[#55B88A]/35 dark:bg-[#55B88A]/12">
            <ShieldCheck size={18} className="mt-0.5 shrink-0 text-[#168B61] dark:text-[#55B88A]" />
            <div>
              <div className="text-xs font-bold text-[#127250] dark:text-[#55B88A]">
                Encrypted at Rest
              </div>
              <p className="mt-1 text-xs leading-5 text-[#127250] dark:text-[#B7E4D6]">
                Email drafting runs locally. Saved SMTP app passwords are encrypted on your local
                server and never sent to external models.
              </p>
            </div>
          </div>
        </aside>
      </div>

      {formOpen && (
        <div
          className="fixed inset-0 z-[70] flex items-center justify-center bg-black/55 px-4 backdrop-blur-[2px]"
          onMouseDown={e => {
            if (e.target === e.currentTarget) setFormOpen(false);
          }}
        >
          <div
            role="dialog"
            aria-modal="true"
            aria-label="Add email account"
            className="card w-full max-w-lg overflow-hidden shadow-float"
          >
            <div className="flex items-center justify-between border-b border-[#E1E8E5] bg-[#F7F9F8] px-6 py-4 dark:border-[#292F30] dark:bg-[#101213]">
              <div>
                <h2 className="font-display text-lg font-bold text-[#172421] dark:text-[#F2F4F5]">
                  Connect Email Account
                </h2>
                <p className="mt-0.5 text-xs text-[#687873] dark:text-[#A3AAAD]">
                  Use an SMTP app password rather than your primary account password.
                </p>
              </div>
              <button
                type="button"
                className="icon-button"
                onClick={() => setFormOpen(false)}
                aria-label="Close"
              >
                <X size={18} />
              </button>
            </div>

            <form className="space-y-4 p-6" onSubmit={add}>
              <Input
                label="Email address"
                type="email"
                required
                placeholder="you@company.com"
                value={email}
                onChange={e => setEmail(e.target.value)}
              />
              <Input
                label="App password"
                type="password"
                required
                placeholder="App-specific SMTP password"
                value={password}
                onChange={e => setPassword(e.target.value)}
              />
              <div className="grid grid-cols-[1fr_120px] gap-3">
                <Input
                  label="SMTP host (optional)"
                  placeholder="Auto-detect"
                  value={host}
                  onChange={e => setHost(e.target.value)}
                />
                <Input
                  label="SMTP port"
                  type="number"
                  placeholder="587"
                  value={port}
                  onChange={e => setPort(e.target.value)}
                />
              </div>
              <div className="flex items-center gap-2 rounded-lg border border-[#E1E8E5] bg-[#F7F9F8] p-3 text-xs text-[#687873] dark:border-[#292F30] dark:bg-[#101213] dark:text-[#A3AAAD]">
                <LockKeyhole size={14} className="shrink-0 text-[#0D9B78] dark:text-[#55BFA3]" />
                Encrypted on your local application server.
              </div>
              <div className="flex justify-end gap-2.5 border-t border-[#E1E8E5] pt-4 dark:border-[#292F30]">
                <Button variant="ghost" type="button" onClick={() => setFormOpen(false)}>
                  Cancel
                </Button>
                <Button busy={saving} type="submit">
                  Save Account
                </Button>
              </div>
            </form>
          </div>
        </div>
      )}
    </div>
  );
}
