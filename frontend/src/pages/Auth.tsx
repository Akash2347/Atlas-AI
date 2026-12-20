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
    <div className="relative flex min-h-screen items-center justify-center bg-[#F7F9F8] px-4 py-10 transition-colors duration-150 dark:bg-[#0B0D0E]">
      <div className="fixed right-4 top-4 z-20">
        <ThemeToggle />
      </div>

      <div className="grid w-full max-w-[980px] overflow-hidden rounded-2xl border border-[#E1E8E5] bg-white shadow-float dark:border-[#292F30] dark:bg-[#151819] dark:shadow-[0_16px_40px_rgba(0,0,0,0.55)] lg:grid-cols-[1.05fr_1fr]">
        {/* Left Swiss Grid Showcase Panel */}
        <div className="hidden flex-col justify-between border-r border-[#E1E8E5] bg-[#F7F9F8] p-10 dark:border-[#292F30] dark:bg-[#101213] lg:flex">
          <div className="flex items-center gap-3">
            <div className="flex h-10 w-10 items-center justify-center rounded-xl bg-[#0D9B78] text-white shadow-xs dark:bg-[#55BFA3] dark:text-[#0B0D0E]">
              <Layers size={20} strokeWidth={2.4} />
            </div>
            <div>
              <div className="font-display text-lg font-extrabold tracking-tight text-[#172421] dark:text-[#F2F4F5]">
                Atlas AI
              </div>
              <div className="text-xs font-medium text-[#687873] dark:text-[#A3AAAD]">
                Your AI Data Analyst
              </div>
            </div>
          </div>

          <div className="my-10">
            <span className="inline-flex items-center gap-1.5 rounded-full border border-[#B7E4D6] bg-[#E2F5EF] px-3 py-1 text-[11px] font-semibold text-[#0D9B78] dark:border-[#55BFA3]/35 dark:bg-[#55BFA3]/15 dark:text-[#55BFA3]">
              Enterprise Analytics Workspace
            </span>
            <h1 className="mt-4 font-display text-3xl font-extrabold leading-tight tracking-tight text-[#172421] dark:text-[#F2F4F5]">
              Ask questions in plain English. Get verified data answers.
            </h1>
            <p className="mt-3.5 text-sm leading-6 text-[#687873] dark:text-[#A3AAAD]">
              Connect live SQL databases and Excel or CSV workbooks. Atlas inspects your schema,
              generates read-only queries, and presents grounded analyst summaries alongside
              tables, pivots, and charts.
            </p>

            <div className="mt-7 grid gap-3">
              {[
                {
                  Icon: Database,
                  title: 'Multi-Source SQL & Spreadsheets',
                  desc: 'Query PostgreSQL, SQL Server, MySQL, SQLite, Excel, and CSV side by side.',
                },
                {
                  Icon: CheckCircle2,
                  title: 'Grounded Analyst Formatting',
                  desc: 'Semantic numeric classification, Indian lakh/crore compression, and verified SQL.',
                },
                {
                  Icon: BarChart3,
                  title: 'Interactive Tables, Pivots & Charts',
                  desc: 'Explore, sort, pivot, visualize, and export results from a unified workspace.',
                },
              ].map(({ Icon, title, desc }) => (
                <div
                  key={title}
                  className="flex items-start gap-3 rounded-xl border border-[#E1E8E5] bg-white p-3.5 shadow-2xs dark:border-[#292F30] dark:bg-[#151819]"
                >
                  <div className="flex h-8 w-8 shrink-0 items-center justify-center rounded-lg bg-[#E2F5EF] text-[#0D9B78] dark:bg-[#55BFA3]/15 dark:text-[#55BFA3]">
                    <Icon size={16} />
                  </div>
                  <div>
                    <div className="text-xs font-bold text-[#172421] dark:text-[#F2F4F5]">
                      {title}
                    </div>
                    <div className="mt-0.5 text-[11px] leading-4 text-[#687873] dark:text-[#A3AAAD]">
                      {desc}
                    </div>
                  </div>
                </div>
              ))}
            </div>
          </div>

          <div className="flex items-center gap-2 text-xs text-[#687873] dark:text-[#A3AAAD]">
            <ShieldCheck size={15} className="text-[#168B61] dark:text-[#55B88A]" />
            <span>Private session · Credentials and results stay on your server</span>
          </div>
        </div>

        {/* Right Authentication Form */}
        <div className="flex flex-col justify-center p-7 sm:p-11">
          <div className="mb-6 flex items-center gap-2.5 lg:hidden">
            <div className="flex h-9 w-9 items-center justify-center rounded-lg bg-[#0D9B78] text-white dark:bg-[#55BFA3] dark:text-[#0B0D0E]">
              <Layers size={18} />
            </div>
            <div>
              <div className="font-display text-base font-extrabold text-[#172421] dark:text-[#F2F4F5]">
                Atlas AI
              </div>
              <div className="text-[11px] text-[#687873] dark:text-[#A3AAAD]">
                Your AI Data Analyst
              </div>
            </div>
          </div>

          <div className="mb-6">
            <h2 className="font-display text-2xl font-bold tracking-tight text-[#172421] dark:text-[#F2F4F5]">
              {mode === 'login' ? 'Sign in to Atlas AI' : 'Create your workspace account'}
            </h2>
            <p className="mt-1.5 text-sm text-[#687873] dark:text-[#A3AAAD]">
              {mode === 'login'
                ? 'Enter your credentials to access your analytics workspace.'
                : 'Set up a local account to manage data sources and conversations.'}
            </p>
          </div>

          {/* Segmented Mode Switcher */}
          <div className="mb-6 grid grid-cols-2 rounded-xl border border-[#E1E8E5] bg-[#F7F9F8] p-1 dark:border-[#292F30] dark:bg-[#101213]">
            <button
              type="button"
              onClick={() => {
                setMode('login');
                setError('');
              }}
              className={`rounded-lg py-2 text-xs font-semibold transition-all ${
                mode === 'login'
                  ? 'bg-white text-[#172421] shadow-xs dark:bg-[#1B1F20] dark:text-[#F2F4F5]'
                  : 'text-[#687873] hover:text-[#172421] dark:text-[#A3AAAD] dark:hover:text-[#F2F4F5]'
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
              className={`rounded-lg py-2 text-xs font-semibold transition-all ${
                mode === 'signup'
                  ? 'bg-white text-[#172421] shadow-xs dark:bg-[#1B1F20] dark:text-[#F2F4F5]'
                  : 'text-[#687873] hover:text-[#172421] dark:text-[#A3AAAD] dark:hover:text-[#F2F4F5]'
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
                className="absolute bottom-[9px] right-3 text-[#687873] hover:text-[#172421] dark:text-[#A3AAAD] dark:hover:text-[#F2F4F5]"
                onClick={() => setShowPass(!showPass)}
                aria-label={showPass ? 'Hide password' : 'Show password'}
              >
                {showPass ? <EyeOff size={16} /> : <Eye size={16} />}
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
              {mode === 'login' ? 'Sign in to Workspace' : 'Create Account'}
              <ArrowRight size={15} />
            </Button>
          </form>

          <p className="mt-7 flex items-center justify-center gap-1.5 text-center text-xs text-[#687873] dark:text-[#A3AAAD]">
            <LockKeyhole size={13} className="text-[#0D9B78] dark:text-[#55BFA3]" />
            Credentials are stored securely on your local server.
          </p>
        </div>
      </div>
    </div>
  );
}
