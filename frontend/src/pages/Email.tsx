import { useEffect, useMemo, useState } from 'react';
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
import { sanitizeErrorMessage } from '../lib/errorSanitizer';
import {
  useFormValidation,
  validateEmail,
  validateHost,
  validatePassword,
  validatePort,
} from '../lib/validation';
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

  const validators = useMemo(
    () => ({
      email: (v: string) => validateEmail(v),
      password: (v: string) => validatePassword(v, { label: 'App password' }),
      host: (v: string) => validateHost(v, { allowEmpty: true, label: 'SMTP host' }),
      port: (v: string) => validatePort(v, { min: 1, max: 65535, allowEmpty: true, label: 'SMTP port' }),
    }),
    [],
  );
  const validation = useFormValidation(validators);
  const formValues = { email, password, host, port };

  function closeFormModal() {
    validation.resetValidation();
    setFormOpen(false);
  }

  async function load() {
    try {
      setAccounts(await api.emailAccounts());
    } catch (err) {
      toast.error(sanitizeErrorMessage(err, 'email'));
    } finally {
      setBusy(false);
    }
  }

  useEffect(() => {
    void load();
  }, []);

  async function add(e: React.FormEvent) {
    e.preventDefault();
    if (!validation.validateAll(formValues)) return;
    setSaving(true);
    try {
      await api.addEmail({
        email: email.trim(),
        password,
        smtp_host: host.trim(),
        ...(port.trim() ? { smtp_port: Number(port) } : {}),
      });
      toast.success('Email account saved');
      setFormOpen(false);
      setEmail('');
      setPassword('');
      setHost('');
      setPort('');
      validation.resetValidation();
      await load();
    } catch (err) {
      toast.error(sanitizeErrorMessage(err, 'email'));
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
      toast.error(sanitizeErrorMessage(err, 'email'));
    }
  }

  async function setDefault(id: number) {
    try {
      await api.defaultEmail(id);
      await load();
      toast.success('Default sender updated');
    } catch (err) {
      toast.error(sanitizeErrorMessage(err, 'email'));
    }
  }

  return (
    <div className="space-y-6">
      {!embedded ? (
        <SectionHeading
          title="Email reports"
          description="Connect an SMTP account to email formatted data tables and Excel attachments directly from query results."
          action={
            <Button onClick={() => setFormOpen(true)}>
              <Plus size={15} strokeWidth={2} /> Add email account
            </Button>
          }
        />
      ) : (
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div>
            <h2 className="font-display text-[15px] font-semibold text-[#14213D] dark:text-[#FAF7F2]">
              Email report accounts (SMTP)
            </h2>
            <p className="mt-0.5 text-xs text-[#3E4A63] dark:text-[#C5C9D0]">
              Configure outgoing SMTP sender accounts for sharing query tables and Excel workbooks.
            </p>
          </div>
          <Button onClick={() => setFormOpen(true)}>
            <Plus size={15} strokeWidth={2} /> Add email account
          </Button>
        </div>
      )}

      <div className="grid gap-5 lg:grid-cols-[1.25fr_0.75fr]">
        <section className="card p-5">
          <div className="mb-4 flex items-start justify-between gap-3 border-b border-[#D4CCBC] pb-3.5 dark:border-[#2C3038]">
            <div>
              <h3 className="font-display text-sm font-semibold text-[#14213D] dark:text-[#FAF7F2]">
                Saved sender accounts
              </h3>
              <p className="mt-0.5 text-xs text-[#3E4A63] dark:text-[#C5C9D0]">
                Choose your default sender address for outgoing analytical reports.
              </p>
            </div>
            <Mail size={16} strokeWidth={1.5} className="mt-0.5 shrink-0 text-[#3E4A63] dark:text-[#C5C9D0]" />
          </div>

          {busy ? (
            <Loading label="Loading email accounts…" />
          ) : accounts.length ? (
            <div className="space-y-2.5">
              {accounts.map(a => (
                <div
                  key={a.id}
                  className="flex flex-wrap items-center gap-3 rounded-lg border border-[#D4CCBC] bg-[#FCF9F4] p-3.5 dark:border-[#2C3038] dark:bg-[#141619]"
                >
                  <div className="flex h-8 w-8 shrink-0 items-center justify-center rounded-lg border border-[#D4CCBC] bg-white text-[#3E4A63] dark:border-[#2C3038] dark:bg-[#1C1E22] dark:text-[#C5C9D0]">
                    <Mail size={15} strokeWidth={1.5} />
                  </div>
                  <div className="min-w-0 flex-1">
                    <p className="truncate text-xs font-medium text-[#14213D] dark:text-[#FAF7F2]">
                      {a.email}
                    </p>
                    <p className="mt-0.5 truncate font-mono text-[11px] text-[#3E4A63] dark:text-[#C5C9D0]">
                      {a.smtp_host}:{a.smtp_port}
                    </p>
                  </div>
                  {a.is_default ? (
                    <Badge tone="good">
                      <CheckCircle2 size={11} strokeWidth={1.5} /> Default
                    </Badge>
                  ) : (
                    <button
                      type="button"
                      onClick={() => void setDefault(a.id)}
                      className="rounded-lg border border-[#B8AF9D] bg-white px-2.5 py-1 text-xs font-medium text-[#14213D] transition-colors hover:border-[#14213D] hover:text-[#14213D] dark:border-[#2C3038] dark:bg-[#1C1E22] dark:text-[#FAF7F2] dark:hover:border-[#EEC067] dark:hover:text-[#EEC067]"
                    >
                      Make default
                    </button>
                  )}
                  <button
                    type="button"
                    onClick={() => void remove(a.id)}
                    className="icon-button hover:bg-[#FDEEEE] hover:text-[#C45151] dark:hover:bg-[#D97777]/14 dark:hover:text-[#D97777]"
                    aria-label="Remove account"
                  >
                    <Trash2 size={15} strokeWidth={1.5} />
                  </button>
                </div>
              ))}
            </div>
          ) : (
            <Empty
              title="No email accounts configured"
              description="Connect an SMTP sender account to email query results and Excel attachments."
              icon={<Mail size={18} strokeWidth={1.5} />}
              action={
                <Button onClick={() => setFormOpen(true)}>
                  <Plus size={14} strokeWidth={2} /> Add account
                </Button>
              }
            />
          )}
        </section>

        <aside className="space-y-4">
          <div className="card p-5">
            <div className="flex items-center gap-2 text-[#14213D] dark:text-[#FAF7F2]">
              <Send size={16} strokeWidth={1.5} className="text-[#3E4A63] dark:text-[#C5C9D0]" />
              <h3 className="font-display text-sm font-semibold">Report delivery</h3>
            </div>
            <p className="mt-2 text-xs leading-5 text-[#3E4A63] dark:text-[#C5C9D0]">
              Click the mail icon inside any query result header to generate a report email and
              attach an Excel workbook.
            </p>
            <div className="mt-4 space-y-2 text-xs text-[#14213D] dark:text-[#FAF7F2]">
              <div className="flex items-center gap-2">
                <Check size={14} strokeWidth={1.5} className="text-[#168B61] dark:text-[#55B88A]" />
                <span>Drafted subject and summary</span>
              </div>
              <div className="flex items-center gap-2">
                <Check size={14} strokeWidth={1.5} className="text-[#168B61] dark:text-[#55B88A]" />
                <span>Formatted HTML result table</span>
              </div>
              <div className="flex items-center gap-2">
                <Check size={14} strokeWidth={1.5} className="text-[#168B61] dark:text-[#55B88A]" />
                <span>Optional .xlsx workbook attachment</span>
              </div>
            </div>
          </div>

          <div className="card flex items-start gap-3 p-4">
            <ShieldCheck size={16} strokeWidth={1.5} className="mt-0.5 shrink-0 text-[#168B61] dark:text-[#55B88A]" />
            <div>
              <div className="text-xs font-semibold text-[#14213D] dark:text-[#FAF7F2]">
                Encrypted at rest
              </div>
              <p className="mt-1 text-xs leading-5 text-[#3E4A63] dark:text-[#C5C9D0]">
                Email drafting runs locally. Saved SMTP app passwords are encrypted on your server
                and never sent to external models.
              </p>
            </div>
          </div>
        </aside>
      </div>

      {formOpen && (
        <div
          className="fixed inset-0 z-[70] flex items-center justify-center bg-black/55 px-4"
          onMouseDown={e => {
            if (e.target === e.currentTarget) closeFormModal();
          }}
        >
          <div
            role="dialog"
            aria-modal="true"
            aria-label="Add email account"
            className="card w-full max-w-lg overflow-hidden shadow-float dark:shadow-[0_16px_40px_rgba(0,0,0,0.6)]"
          >
            <div className="flex items-center justify-between border-b border-[#D4CCBC] bg-[#FCF9F4] px-6 py-4 dark:border-[#2C3038] dark:bg-[#141619]">
              <div>
                <h2 className="font-display text-base font-semibold text-[#14213D] dark:text-[#FAF7F2]">
                  Connect email account
                </h2>
                <p className="mt-0.5 text-xs text-[#3E4A63] dark:text-[#C5C9D0]">
                  Use an SMTP app password rather than your primary account password.
                </p>
              </div>
              <button
                type="button"
                className="icon-button"
                onClick={closeFormModal}
                aria-label="Close"
              >
                <X size={16} strokeWidth={1.5} />
              </button>
            </div>

            <form className="space-y-4 p-6" onSubmit={add} noValidate>
              <Input
                label="Email address"
                type="email"
                required
                placeholder="you@company.com"
                value={email}
                error={validation.errors.email}
                onChange={e => {
                  const next = e.target.value;
                  setEmail(next);
                  validation.onChangeField('email', { ...formValues, email: next });
                }}
                onBlur={() => validation.onBlurField('email', formValues)}
              />
              <Input
                label="App password"
                type="password"
                required
                placeholder="App-specific SMTP password"
                value={password}
                error={validation.errors.password}
                onChange={e => {
                  const next = e.target.value;
                  setPassword(next);
                  validation.onChangeField('password', { ...formValues, password: next });
                }}
                onBlur={() => validation.onBlurField('password', formValues)}
              />
              <div className="grid grid-cols-[1fr_120px] gap-3">
                <Input
                  label="SMTP host (optional)"
                  placeholder="Auto-detect"
                  value={host}
                  error={validation.errors.host}
                  onChange={e => {
                    const next = e.target.value;
                    setHost(next);
                    validation.onChangeField('host', { ...formValues, host: next });
                  }}
                  onBlur={() => validation.onBlurField('host', formValues)}
                />
                <Input
                  label="SMTP port"
                  type="number"
                  placeholder="587"
                  value={port}
                  error={validation.errors.port}
                  onChange={e => {
                    const next = e.target.value;
                    setPort(next);
                    validation.onChangeField('port', { ...formValues, port: next });
                  }}
                  onBlur={() => validation.onBlurField('port', formValues)}
                />
              </div>
              <div className="flex items-center gap-2 rounded-lg border border-[#D4CCBC] bg-[#FCF9F4] p-3 text-xs text-[#3E4A63] dark:border-[#2C3038] dark:bg-[#141619] dark:text-[#C5C9D0]">
                <LockKeyhole size={14} strokeWidth={1.5} className="shrink-0 text-[#3E4A63] dark:text-[#C5C9D0]" />
                Encrypted on your local application server
              </div>
              <div className="flex justify-end gap-2 border-t border-[#D4CCBC] pt-4 dark:border-[#2C3038]">
                <Button variant="ghost" type="button" onClick={closeFormModal}>
                  Cancel
                </Button>
                <Button busy={saving} type="submit">
                  Save account
                </Button>
              </div>
            </form>
          </div>
        </div>
      )}
    </div>
  );
}
