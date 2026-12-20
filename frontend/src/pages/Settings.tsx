import { useEffect, useState } from 'react';
import {
  Check,
  CheckCircle2,
  Cpu,
  LogOut,
  Mail,
  Moon,
  ShieldCheck,
  Sun,
  User as UserIcon,
  Zap,
} from 'lucide-react';
import { toast } from 'sonner';
import { api, type ModelSelection, type Overview, type User } from '../lib/api';
import { sanitizeErrorMessage } from '../lib/errorSanitizer';
import { useTheme } from '../lib/theme';
import { initials } from '../lib/utils';
import { Badge, Button, SectionHeading } from '../components/UI';
import Email from './Email';

type Props = {
  user: User;
  overview: Overview | null;
  onModelChange: (selection: ModelSelection) => Promise<void>;
  logout: () => void;
};

export default function Settings({ user, overview, onModelChange, logout }: Props) {
  const { theme, setTheme } = useTheme();
  const [tab, setTab] = useState<'models' | 'email' | 'account'>('models');
  const [busyProvider, setBusyProvider] = useState<string | null>(null);
  const [confirmedSelection, setConfirmedSelection] = useState<ModelSelection | null>(null);
  const [healthByProvider, setHealthByProvider] = useState<
    Record<'amd' | 'gemini', { configured: boolean; reachable: boolean | null } | undefined>
  >({ amd: undefined, gemini: undefined });

  useEffect(() => {
    let active = true;
    void api
      .model()
      .then(sel => {
        if (active) setConfirmedSelection(sel);
      })
      .catch(() => undefined);
    void Promise.allSettled([api.modelHealth('amd'), api.modelHealth('gemini')]).then(results => {
      if (!active) return;
      const next: Record<'amd' | 'gemini', { configured: boolean; reachable: boolean | null } | undefined> = {
        amd: undefined,
        gemini: undefined,
      };
      if (results[0].status === 'fulfilled') {
        next.amd = { configured: results[0].value.configured, reachable: results[0].value.reachable };
      }
      if (results[1].status === 'fulfilled') {
        next.gemini = { configured: results[1].value.configured, reachable: results[1].value.reachable };
      }
      setHealthByProvider(next);
    });
    return () => {
      active = false;
    };
  }, [overview?.provider, overview?.model]);

  const selectedProvider: ModelSelection['provider'] =
    confirmedSelection?.provider ?? overview?.provider ?? 'amd';
  const selectedModel =
    confirmedSelection?.model ?? overview?.model ?? overview?.available_models?.amd ?? 'DeepSeek-V4.1-Flash';

  const providers: Array<{
    provider: ModelSelection['provider'];
    title: string;
    model: string;
    description: string;
    configured: boolean;
    reachable: boolean | null;
  }> = [
    {
      provider: 'amd',
      title: 'AMD Token Lab',
      model: overview?.available_models?.amd || 'DeepSeek-V4.1-Flash',
      description: 'High-throughput SQL generation via AMD Token Lab (DeepSeek-V4.1-Flash).',
      configured: healthByProvider.amd?.configured ?? Boolean(overview?.provider_status?.amd),
      reachable: healthByProvider.amd?.reachable ?? null,
    },
    {
      provider: 'gemini',
      title: 'Google Gemini',
      model: overview?.available_models?.gemini || '',
      description: 'Analytical SQL generation via your configured Google Gemini model.',
      configured: healthByProvider.gemini?.configured ?? Boolean(overview?.provider_status?.gemini),
      reachable: healthByProvider.gemini?.reachable ?? null,
    },
  ];

  async function selectProvider(provider: ModelSelection['provider'], model: string) {
    if (!model) {
      toast.error('This provider model is not configured on the server.');
      return;
    }
    setBusyProvider(provider);
    try {
      await onModelChange({ provider, model });
      const verified = await api.model().catch(() => ({ provider, model }));
      setConfirmedSelection(verified);
      toast.success(
        `Switched SQL provider to ${verified.provider === 'amd' ? 'AMD Token Lab' : 'Google Gemini'} (${verified.model})`,
      );
    } catch (err) {
      toast.error(sanitizeErrorMessage(err, 'ai_provider'));
    } finally {
      setBusyProvider(null);
    }
  }

  return (
    <div className="space-y-6">
      <SectionHeading
        eyebrow="CONFIGURATION"
        title="Settings"
        description="Manage AI model routing, interface appearance, outgoing email report accounts, and your workspace profile."
      />

      {/* Tabs */}
      <div className="flex gap-1 border-b border-[#E1E8E5] dark:border-[#292F30]">
        {[
          { id: 'models' as const, label: 'AI Models & Routing', Icon: Cpu },
          { id: 'email' as const, label: 'Email Reports (SMTP)', Icon: Mail },
          { id: 'account' as const, label: 'Account & Appearance', Icon: UserIcon },
        ].map(({ id, label, Icon }) => (
          <button
            key={id}
            type="button"
            onClick={() => setTab(id)}
            className={`result-tab ${tab === id ? 'active' : ''}`}
          >
            <Icon size={14} />
            {label}
          </button>
        ))}
      </div>

      {tab === 'models' && (
        <div className="space-y-6">
          <div className="card p-5">
            <div className="flex flex-wrap items-center justify-between gap-3 border-b border-[#E1E8E5] pb-4 dark:border-[#292F30]">
              <div>
                <h2 className="font-display text-base font-bold text-[#172421] dark:text-[#F2F4F5]">
                  SQL Generation Provider
                </h2>
                <p className="mt-1 text-xs text-[#687873] dark:text-[#A3AAAD]">
                  Choose which configured model generates verified read-only SQL queries.
                </p>
              </div>
              <Badge tone="accent">
                <Zap size={12} /> Active: {selectedProvider.toUpperCase()} · {selectedModel}
              </Badge>
            </div>

            <div className="mt-4 grid gap-3 md:grid-cols-2">
              {providers.map(item => {
                const isSelected = selectedProvider === item.provider;
                return (
                  <div
                    key={item.provider}
                    className={`rounded-xl border p-4 transition-colors ${
                      isSelected
                        ? 'border-[#0D9B78] bg-[#E2F5EF]/60 dark:border-[#55BFA3] dark:bg-[#55BFA3]/12'
                        : 'border-[#E1E8E5] bg-white hover:border-[#CBD6D1] dark:border-[#292F30] dark:bg-[#101213] dark:hover:border-[#363E40]'
                    }`}
                  >
                    <div className="flex items-start justify-between gap-2">
                      <div>
                        <div className="text-sm font-bold text-[#172421] dark:text-[#F2F4F5]">
                          {item.title}
                        </div>
                        <div className="mt-0.5 font-mono text-[11px] text-[#687873] dark:text-[#A3AAAD]">
                          {item.model || 'Not configured'}
                        </div>
                      </div>
                      <Badge tone={item.configured ? (item.reachable === false ? 'warn' : 'good') : 'neutral'}>
                        {!item.configured
                          ? 'Unconfigured'
                          : item.reachable === true
                            ? 'Connected'
                            : item.reachable === false
                              ? 'Configured · Unreachable'
                              : 'Configured'}
                      </Badge>
                    </div>
                    <p className="mt-2.5 text-xs leading-5 text-[#687873] dark:text-[#C8CFD1]">
                      {item.description}
                    </p>
                    <div className="mt-4 flex items-center justify-end">
                      {isSelected ? (
                        <span className="inline-flex items-center gap-1 text-xs font-semibold text-[#0D9B78] dark:text-[#55BFA3]">
                          <Check size={14} /> Selected
                        </span>
                      ) : (
                        <Button
                          variant="ghost"
                          className="!px-3 !py-1.5 !text-xs"
                          disabled={!item.model}
                          busy={busyProvider === item.provider}
                          onClick={() => void selectProvider(item.provider, item.model)}
                        >
                          Use Provider
                        </Button>
                      )}
                    </div>
                  </div>
                );
              })}
            </div>
          </div>

          <div className="card p-5">
            <div className="flex items-start gap-3">
              <div className="flex h-9 w-9 shrink-0 items-center justify-center rounded-lg bg-[#E6F6EF] text-[#168B61] dark:bg-[#55B88A]/14 dark:text-[#55B88A]">
                <ShieldCheck size={18} />
              </div>
              <div>
                <h3 className="text-sm font-bold text-[#172421] dark:text-[#F2F4F5]">
                  Local Schema & Result Interpretation
                </h3>
                <p className="mt-1 text-xs leading-5 text-[#687873] dark:text-[#A3AAAD]">
                  Schema enrichment and natural-language result interpretation run through your
                  configured local model (
                  <code className="rounded bg-[#F1F5F3] px-1.5 py-0.5 font-mono text-[11px] text-[#172421] dark:bg-[#101213] dark:text-[#F2F4F5]">
                    {overview?.models?.schema || 'Local Model'}
                  </code>
                  ). Every generated SQL statement passes deterministic read-only and schema
                  verification before execution.
                </p>
              </div>
            </div>
          </div>
        </div>
      )}

      {tab === 'email' && <Email embedded />}

      {tab === 'account' && (
        <div className="grid gap-5 lg:grid-cols-2">
          <div className="card p-5">
            <h2 className="font-display text-base font-bold text-[#172421] dark:text-[#F2F4F5]">
              Workspace Profile
            </h2>
            <div className="mt-4 flex items-center gap-3.5">
              <div className="flex h-12 w-12 items-center justify-center rounded-full border border-[#B7E4D6] bg-[#E2F5EF] text-sm font-bold text-[#0D9B78] dark:border-[#55BFA3]/35 dark:bg-[#55BFA3]/15 dark:text-[#55BFA3]">
                {initials(user.name)}
              </div>
              <div>
                <div className="text-sm font-bold text-[#172421] dark:text-[#F2F4F5]">
                  {user.name}
                </div>
                <div className="text-xs text-[#687873] dark:text-[#A3AAAD]">{user.email}</div>
              </div>
            </div>

            {/* Per-User Appearance Preference */}
            <div className="mt-5 border-t border-[#E1E8E5] pt-4 dark:border-[#292F30]">
              <div className="text-xs font-semibold text-[#3B4D48] dark:text-[#C8CFD1]">
                Interface Theme
              </div>
              <p className="mt-0.5 text-[11px] text-[#687873] dark:text-[#A3AAAD]">
                Saved for your account on this device.
              </p>
              <div className="mt-2.5 grid grid-cols-2 gap-2">
                <button
                  type="button"
                  onClick={() => setTheme('light')}
                  aria-pressed={theme === 'light'}
                  className={`flex items-center justify-center gap-2 rounded-lg border px-3 py-2 text-xs font-semibold transition-colors ${
                    theme === 'light'
                      ? 'border-[#0D9B78] bg-[#E2F5EF] text-[#0D9B78] dark:border-[#55BFA3] dark:bg-[#55BFA3]/15 dark:text-[#55BFA3]'
                      : 'border-[#E1E8E5] bg-[#F7F9F8] text-[#687873] hover:text-[#172421] dark:border-[#292F30] dark:bg-[#101213] dark:text-[#A3AAAD] dark:hover:text-[#F2F4F5]'
                  }`}
                >
                  <Sun size={14} />
                  Light Mode
                </button>
                <button
                  type="button"
                  onClick={() => setTheme('dark')}
                  aria-pressed={theme === 'dark'}
                  className={`flex items-center justify-center gap-2 rounded-lg border px-3 py-2 text-xs font-semibold transition-colors ${
                    theme === 'dark'
                      ? 'border-[#0D9B78] bg-[#E2F5EF] text-[#0D9B78] dark:border-[#55BFA3] dark:bg-[#55BFA3]/15 dark:text-[#55BFA3]'
                      : 'border-[#E1E8E5] bg-[#F7F9F8] text-[#687873] hover:text-[#172421] dark:border-[#292F30] dark:bg-[#101213] dark:text-[#A3AAAD] dark:hover:text-[#F2F4F5]'
                  }`}
                >
                  <Moon size={14} />
                  Dark Mode
                </button>
              </div>
            </div>

            <div className="mt-5 flex items-center justify-between border-t border-[#E1E8E5] pt-4 dark:border-[#292F30]">
              <span className="inline-flex items-center gap-1.5 text-xs text-[#168B61] dark:text-[#55B88A]">
                <CheckCircle2 size={14} /> Authenticated private session
              </span>
              <Button variant="danger" onClick={logout} className="!py-1.5 !text-xs">
                <LogOut size={14} /> Sign out
              </Button>
            </div>
          </div>

          <div className="card p-5">
            <h2 className="font-display text-base font-bold text-[#172421] dark:text-[#F2F4F5]">
              Security & Data Governance
            </h2>
            <ul className="mt-3 space-y-2.5 text-xs leading-5 text-[#687873] dark:text-[#C8CFD1]">
              <li className="flex items-start gap-2">
                <CheckCircle2
                  size={14}
                  className="mt-0.5 shrink-0 text-[#168B61] dark:text-[#55B88A]"
                />
                All generated SQL queries are verified as strictly read-only SELECT statements.
              </li>
              <li className="flex items-start gap-2">
                <CheckCircle2
                  size={14}
                  className="mt-0.5 shrink-0 text-[#168B61] dark:text-[#55B88A]"
                />
                Database and SMTP credentials are stored encrypted on your local server.
              </li>
              <li className="flex items-start gap-2">
                <CheckCircle2
                  size={14}
                  className="mt-0.5 shrink-0 text-[#168B61] dark:text-[#55B88A]"
                />
                Raw query results remain unmodified in numeric precision for exports, charts, and
                pivots.
              </li>
            </ul>
          </div>
        </div>
      )}
    </div>
  );
}
