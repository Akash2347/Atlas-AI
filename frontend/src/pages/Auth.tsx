import { useState } from 'react';
import {
  ArrowRight,
  BarChart3,
  CheckCircle2,
  Database,
  Eye,
  EyeOff,
  Layers,
  LockKeyhole,
  ShieldCheck,
} from 'lucide-react';
import type { User } from '../lib/api';
import { api } from '../lib/api';
import { sanitizeErrorMessage } from '../lib/errorSanitizer';
import ThemeToggle from '../components/ThemeToggle';
import { Button, ErrorNotice, Input } from '../components/UI';

type Props = { onLogin: (user: User) => void };

export default function Auth({ onLogin }: Props) {
  const [mode, setMode] = useState<'login' | 'signup'>('login');
  const [name, setName] = useState('');
  const [email, setEmail] = useState('');
  const [password, setPassword] = useState('');
  const [confirm, setConfirm] = useState('');
  const [showPass, setShowPass] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');

  async function submit(event: React.FormEvent) {
    event.preventDefault();
    setError('');
    if (mode === 'signup' && password !== confirm) {
      setError('Passwords do not match.');
      return;
    }
    setBusy(true);
    try {
      const response =
        mode === 'login'
          ? await api.login(email, password)
          : await api.signup(name, email, password);
      onLogin(response.user);
    } catch (err) {
      setError(sanitizeErrorMessage(err, 'auth'));
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="relative flex min-h-screen items-center justify-center bg-[#FCF9F4] px-4 py-10 transition-colors duration-150 dark:bg-[#0B132B]">
      <div className="fixed right-4 top-4 z-20">
        <ThemeToggle />
      </div>

      <div className="grid w-full max-w-[460px] overflow-hidden rounded-xl border border-[#D4CCBC] bg-white shadow-panel dark:border-[#293961] dark:bg-[#18264A] dark:shadow-none lg:max-w-[960px] lg:grid-cols-[1.05fr_1fr]">
        {/* Left Swiss Grid Context Panel */}
        <div className="hidden flex-col justify-between border-r border-[#D4CCBC] bg-[#FCF9F4] p-10 dark:border-[#293961] dark:bg-[#0F1833] lg:flex">
          <div className="flex items-center gap-3">
            <div className="flex h-9 w-9 items-center justify-center rounded-lg bg-[#14213D] text-white dark:bg-[#EEC067] dark:text-[#0B132B]">
              <Layers size={18} strokeWidth={2} />
            </div>
            <div>
              <div className="font-display text-base font-semibold tracking-[-0.015em] text-[#14213D] dark:text-[#FAF7F2]">
                Atlas AI
              </div>
              <div className="text-xs text-[#3E4A63] dark:text-[#C7CEDE]">
                Enterprise data analyst
              </div>
            </div>
          </div>

          <div className="my-10">
            <h1 className="font-display text-[28px] font-semibold leading-[1.2] tracking-[-0.025em] text-[#14213D] dark:text-[#FAF7F2]">
              Ask questions in plain English and inspect verified SQL results
            </h1>
            <p className="mt-3 text-[13px] leading-6 text-[#3E4A63] dark:text-[#C7CEDE]">
              Connect live SQL databases and Excel or CSV workbooks. Atlas inspects your schema,
              validates read-only queries, and presents grounded summaries alongside tables,
              pivots, and charts.
            </p>

            <div className="mt-8 space-y-3 border-t border-[#D4CCBC] pt-6 dark:border-[#293961]">
              {[
                {
                  Icon: Database,
                  title: 'Multi-source SQL and spreadsheets',
                  desc: 'Query PostgreSQL, SQL Server, MySQL, SQLite, Excel, and CSV side by side.',
                },
                {
                  Icon: CheckCircle2,
                  title: 'Verified read-only execution',
                  desc: 'Deterministic schema validation and semantic numeric formatting before results render.',
                },
                {
                  Icon: BarChart3,
                  title: 'Tables, pivots, charts, and dashboards',
                  desc: 'Sort, filter, pivot, visualize, and export results from a single workspace.',
                },
              ].map(({ Icon, title, desc }) => (
                <div key={title} className="flex items-start gap-3">
                  <div className="mt-0.5 flex h-7 w-7 shrink-0 items-center justify-center rounded-md border border-[#D4CCBC] bg-white text-[#3E4A63] dark:border-[#293961] dark:bg-[#18264A] dark:text-[#C7CEDE]">
                    <Icon size={15} strokeWidth={1.5} />
                  </div>
                  <div>
                    <div className="text-xs font-semibold text-[#14213D] dark:text-[#FAF7F2]">
                      {title}
                    </div>
                    <div className="mt-0.5 text-xs leading-5 text-[#3E4A63] dark:text-[#C7CEDE]">
                      {desc}
                    </div>
                  </div>
                </div>
              ))}
            </div>
          </div>

          <div className="flex items-center gap-2 text-xs text-[#3E4A63] dark:text-[#C7CEDE]">
            <ShieldCheck size={15} strokeWidth={1.5} className="text-[#168B61] dark:text-[#55B88A]" />
            <span>Private session · Credentials and results stay on your server</span>
          </div>
        </div>

        {/* Right Authentication Form */}
        <div className="flex flex-col justify-center p-7 sm:p-10">
          <div className="mb-6 flex items-center gap-2.5 lg:hidden">
            <div className="flex h-8 w-8 items-center justify-center rounded-lg bg-[#14213D] text-white dark:bg-[#EEC067] dark:text-[#0B132B]">
              <Layers size={16} strokeWidth={2} />
            </div>
            <div>
              <div className="font-display text-sm font-semibold text-[#14213D] dark:text-[#FAF7F2]">
                Atlas AI
              </div>
              <div className="text-[11px] text-[#3E4A63] dark:text-[#C7CEDE]">
                Enterprise data analyst
              </div>
            </div>
          </div>

          <div className="mb-6">
            <h2 className="font-display text-xl font-semibold tracking-[-0.02em] text-[#14213D] dark:text-[#FAF7F2]">
              {mode === 'login' ? 'Sign in to Atlas AI' : 'Create your workspace account'}
            </h2>
            <p className="mt-1.5 text-[13px] text-[#3E4A63] dark:text-[#C7CEDE]">
              {mode === 'login'
                ? 'Enter your credentials to access your analytics workspace.'
                : 'Set up a local account to manage data sources and conversations.'}
            </p>
          </div>

          {/* Segmented Mode Switcher */}
          <div className="mb-6 grid grid-cols-2 rounded-lg border border-[#D4CCBC] bg-[#F6F2EA] p-1 dark:border-[#293961] dark:bg-[#0F1833]">
            <button
              type="button"
              onClick={() => {
                setMode('login');
                setError('');
              }}
              className={`rounded-md py-1.5 text-xs font-medium transition-colors duration-150 ${
                mode === 'login'
                  ? 'bg-white text-[#14213D] shadow-xs dark:bg-[#20315C] dark:text-[#FAF7F2]'
                  : 'text-[#3E4A63] hover:text-[#14213D] dark:text-[#C7CEDE] dark:hover:text-[#FAF7F2]'
              }`}
            >
              Sign in
            </button>
            <button
              type="button"
              onClick={() => {
                setMode('signup');
                setError('');
              }}
              className={`rounded-md py-1.5 text-xs font-medium transition-colors duration-150 ${
                mode === 'signup'
                  ? 'bg-white text-[#14213D] shadow-xs dark:bg-[#20315C] dark:text-[#FAF7F2]'
                  : 'text-[#3E4A63] hover:text-[#14213D] dark:text-[#C7CEDE] dark:hover:text-[#FAF7F2]'
              }`}
            >
              Create account
            </button>
          </div>

          <form className="space-y-4" onSubmit={submit}>
            {mode === 'signup' && (
              <Input
                label="Full name"
                placeholder="Your name"
                value={name}
                onChange={e => setName(e.target.value)}
                required
                minLength={1}
              />
            )}

            <Input
              label="Email address"
              type="email"
              autoComplete="email"
              placeholder="you@company.com"
              value={email}
              onChange={e => setEmail(e.target.value)}
              required
            />

            <div className="relative">
              <Input
                label="Password"
                type={showPass ? 'text' : 'password'}
                autoComplete={mode === 'login' ? 'current-password' : 'new-password'}
                placeholder="Enter password"
                value={password}
                onChange={e => setPassword(e.target.value)}
                minLength={mode === 'signup' ? 8 : undefined}
                required
              />
              <button
                type="button"
                className="absolute bottom-[8px] right-2.5 rounded p-0.5 text-[#3E4A63] transition-colors hover:text-[#14213D] dark:text-[#C7CEDE] dark:hover:text-[#FAF7F2]"
                onClick={() => setShowPass(!showPass)}
                aria-label={showPass ? 'Hide password' : 'Show password'}
              >
                {showPass ? <EyeOff size={15} strokeWidth={1.5} /> : <Eye size={15} strokeWidth={1.5} />}
              </button>
            </div>

            {mode === 'signup' && (
              <Input
                label="Confirm password"
                type="password"
                autoComplete="new-password"
                placeholder="Re-enter password"
                value={confirm}
                onChange={e => setConfirm(e.target.value)}
                required
              />
            )}

            {error && <ErrorNotice message={error} />}

            <Button type="submit" className="mt-2 w-full !py-2.5" busy={busy}>
              {mode === 'login' ? 'Sign in to workspace' : 'Create account'}
              <ArrowRight size={15} strokeWidth={1.5} />
            </Button>
          </form>

          <p className="mt-7 flex items-center justify-center gap-1.5 text-center text-xs text-[#3E4A63] dark:text-[#C7CEDE]">
            <LockKeyhole size={13} strokeWidth={1.5} className="text-[#3E4A63] dark:text-[#C7CEDE]" />
            Credentials are stored securely on your local server
          </p>
        </div>
      </div>
    </div>
  );
}
