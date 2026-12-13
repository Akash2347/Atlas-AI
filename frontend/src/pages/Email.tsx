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
            <h2 className="font-display text-base font-bold text-[#111827] dark:text-[#F1F5F9]">
              Email Report Accounts (SMTP)
            </h2>
            <p className="mt-0.5 text-xs text-[#64748B] dark:text-[#94A3B8]">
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
              <h3 className="font-display text-base font-bold text-[#111827] dark:text-[#F1F5F9]">
                Saved Sender Accounts
              </h3>
              <p className="mt-0.5 text-xs text-[#64748B] dark:text-[#94A3B8]">
                Choose your default sender address for outgoing analytical reports.
              </p>
            </div>
            <div className="flex h-9 w-9 items-center justify-center rounded-lg border border-[#BFDBFE] bg-[#EFF6FF] text-[#2563EB] dark:border-[#60A5FA]/35 dark:bg-[#60A5FA]/15 dark:text-[#60A5FA]">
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
                  className="flex flex-wrap items-center gap-3 rounded-xl border border-[#E2E8F0] bg-[#F8FAFC] p-3.5 dark:border-[#29384F] dark:bg-[#111C31]"
                >
                  <div className="flex h-9 w-9 shrink-0 items-center justify-center rounded-lg border border-[#E2E8F0] bg-white text-[#2563EB] dark:border-[#29384F] dark:bg-[#172338] dark:text-[#60A5FA]">
                    <Mail size={16} />
                  </div>
                  <div className="min-w-0 flex-1">
                    <p className="truncate text-xs font-bold text-[#111827] dark:text-[#F1F5F9]">
                      {a.email}
                    </p>
                    <p className="mt-0.5 truncate font-mono text-[11px] text-[#64748B] dark:text-[#94A3B8]">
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
                      className="rounded-lg border border-[#CBD5E1] bg-white px-2.5 py-1 text-xs font-medium text-[#334155] transition-colors hover:bg-[#EFF6FF] hover:text-[#2563EB] dark:border-[#384B66] dark:bg-[#172338] dark:text-[#CBD5E1] dark:hover:bg-[#60A5FA]/15 dark:hover:text-[#60A5FA]"
                    >
                      Make default
                    </button>
                  )}
                  <button
                    type="button"
                    onClick={() => void remove(a.id)}
                    className="icon-button text-[#94A3B8] hover:bg-[#FEF2F2] hover:text-[#DC2626] dark:hover:bg-[#F87171]/15 dark:hover:text-[#F87171]"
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
            <div className="flex h-10 w-10 items-center justify-center rounded-xl border border-[#BFDBFE] bg-[#EFF6FF] text-[#2563EB] dark:border-[#60A5FA]/35 dark:bg-[#60A5FA]/15 dark:text-[#60A5FA]">
              <Send size={18} />
            </div>
            <h3 className="mt-3.5 font-display text-base font-bold text-[#111827] dark:text-[#F1F5F9]">
              Share Results in Seconds
            </h3>
            <p className="mt-2 text-xs leading-5 text-[#64748B] dark:text-[#94A3B8]">
              Click the mail icon inside any query result header to generate a clean report email
              and attach an Excel workbook with one click.
            </p>
            <div className="mt-4 space-y-2 text-xs font-medium text-[#334155] dark:text-[#CBD5E1]">
              <div className="flex items-center gap-2">
                <Check size={14} className="text-[#10B981] dark:text-[#34D399]" /> AI-drafted
                subject and summary
              </div>
              <div className="flex items-center gap-2">
                <Check size={14} className="text-[#10B981] dark:text-[#34D399]" /> Formatted HTML
                result table
              </div>
              <div className="flex items-center gap-2">
                <Check size={14} className="text-[#10B981] dark:text-[#34D399]" /> Optional `.xlsx`
                workbook attachment
              </div>
            </div>
          </div>

          <div className="flex items-start gap-3 rounded-xl border border-[#A7F3D0] bg-[#ECFDF5]/60 p-4 dark:border-[#34D399]/35 dark:bg-[#34D399]/12">
            <ShieldCheck size={18} className="mt-0.5 shrink-0 text-[#059669] dark:text-[#34D399]" />
            <div>
              <div className="text-xs font-bold text-[#065F46] dark:text-[#6EE7B7]">
                Encrypted at Rest
              </div>
              <p className="mt-1 text-xs leading-5 text-[#047857] dark:text-[#A7F3D0]">
                Email drafting runs locally. Saved SMTP app passwords are encrypted on your local
                server and never sent to external models.
              </p>
            </div>
          </div>
        </aside>
      </div>

      {formOpen && (
        <div
          className="fixed inset-0 z-[70] flex items-center justify-center bg-slate-900/55 px-4 backdrop-blur-[2px]"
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
            <div className="flex items-center justify-between border-b border-[#E2E8F0] bg-[#F8FAFC] px-6 py-4 dark:border-[#29384F] dark:bg-[#111C31]">
              <div>
                <h2 className="font-display text-lg font-bold text-[#111827] dark:text-[#F1F5F9]">
                  Connect Email Account
                </h2>
                <p className="mt-0.5 text-xs text-[#64748B] dark:text-[#94A3B8]">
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
              <div className="flex items-center gap-2 rounded-lg border border-[#E2E8F0] bg-[#F8FAFC] p-3 text-xs text-[#64748B] dark:border-[#29384F] dark:bg-[#111C31] dark:text-[#94A3B8]">
                <LockKeyhole size={14} className="shrink-0 text-[#2563EB] dark:text-[#60A5FA]" />
                Encrypted on your local application server.
              </div>
              <div className="flex justify-end gap-2.5 border-t border-[#E2E8F0] pt-4 dark:border-[#29384F]">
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
