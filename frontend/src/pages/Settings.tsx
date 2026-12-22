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
        title="Settings"
        description="Manage SQL generation providers, outgoing email report accounts, interface appearance, and workspace profile."
      />

      {/* Tabs */}
      <div className="flex gap-1 border-b border-[#D4CCBC] dark:border-[#2C3038]">
        {[
          { id: 'models' as const, label: 'AI models and routing', Icon: Cpu },
          { id: 'email' as const, label: 'Email reports (SMTP)', Icon: Mail },
          { id: 'account' as const, label: 'Account and appearance', Icon: UserIcon },
        ].map(({ id, label, Icon }) => (
          <button
            key={id}
            type="button"
            onClick={() => setTab(id)}
            className={`result-tab ${tab === id ? 'active' : ''}`}
          >
            <Icon size={15} strokeWidth={1.5} />
            {label}
          </button>
        ))}
      </div>

      {tab === 'models' && (
        <div className="space-y-5">
          <div className="card p-5">
            <div className="flex flex-wrap items-center justify-between gap-3 border-b border-[#D4CCBC] pb-4 dark:border-[#2C3038]">
              <div>
                <h2 className="font-display text-[15px] font-semibold text-[#14213D] dark:text-[#FAF7F2]">
                  SQL generation provider
                </h2>
                <p className="mt-1 text-xs text-[#3E4A63] dark:text-[#C5C9D0]">
                  Choose which configured provider generates verified read-only SQL queries.
                </p>
              </div>
              <Badge tone="accent">
                <Zap size={12} strokeWidth={1.5} /> Active: {selectedProvider === 'amd' ? 'AMD Token Lab' : 'Google Gemini'} · {selectedModel}
              </Badge>
            </div>

            <div className="mt-4 grid gap-3 md:grid-cols-2">
              {providers.map(item => {
                const isSelected = selectedProvider === item.provider;
                return (
                  <div
                    key={item.provider}
                    className={`rounded-lg border p-4 transition-colors duration-150 ${
                      isSelected
                        ? 'border-[#14213D] bg-[#D9E2FF]/60 dark:border-[#EEC067] dark:bg-[#262A32]/60'
                        : 'border-[#D4CCBC] bg-[#FCF9F4] hover:border-[#B8AF9D] dark:border-[#2C3038] dark:bg-[#141619] dark:hover:border-[#3C424D]'
                    }`}
                  >
                    <div className="flex items-start justify-between gap-2">
                      <div>
                        <div className="text-sm font-semibold text-[#14213D] dark:text-[#FAF7F2]">
                          {item.title}
                        </div>
                        <div className="mt-0.5 font-mono text-[11px] text-[#3E4A63] dark:text-[#C5C9D0]">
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
                    <p className="mt-2.5 text-xs leading-5 text-[#3E4A63] dark:text-[#C5C9D0]">
                      {item.description}
                    </p>
                    <div className="mt-4 flex items-center justify-end">
                      {isSelected ? (
                        <span className="inline-flex items-center gap-1 text-xs font-medium text-[#14213D] dark:text-[#EEC067]">
                          <Check size={14} strokeWidth={2} /> Active provider
                        </span>
                      ) : (
                        <Button
                          variant="ghost"
                          className="!px-3 !py-1.5 !text-xs"
                          disabled={!item.model}
                          busy={busyProvider === item.provider}
                          onClick={() => void selectProvider(item.provider, item.model)}
                        >
                          Use provider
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
              <div className="flex h-8 w-8 shrink-0 items-center justify-center rounded-lg border border-[#D4CCBC] bg-[#FCF9F4] text-[#168B61] dark:border-[#2C3038] dark:bg-[#141619] dark:text-[#55B88A]">
                <ShieldCheck size={16} strokeWidth={1.5} />
              </div>
              <div>
                <h3 className="text-sm font-semibold text-[#14213D] dark:text-[#FAF7F2]">
                  Local schema and result interpretation
                </h3>
                <p className="mt-1 text-xs leading-5 text-[#3E4A63] dark:text-[#C5C9D0]">
                  Schema enrichment and natural-language result interpretation run through your
                  configured local model (
                  <code className="rounded border border-[#D4CCBC] bg-[#F6F2EA] px-1.5 py-0.5 font-mono text-[11px] text-[#14213D] dark:border-[#2C3038] dark:bg-[#141619] dark:text-[#FAF7F2]">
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
            <h2 className="font-display text-[15px] font-semibold text-[#14213D] dark:text-[#FAF7F2]">
              Workspace profile
            </h2>
            <div className="mt-4 flex items-center gap-3.5">
              <div className="flex h-11 w-11 items-center justify-center rounded-lg border border-[#D4CCBC] bg-[#F6F2EA] text-sm font-semibold text-[#14213D] dark:border-[#2C3038] dark:bg-[#24272D] dark:text-[#FAF7F2]">
                {initials(user.name)}
              </div>
              <div>
                <div className="text-sm font-semibold text-[#14213D] dark:text-[#FAF7F2]">
                  {user.name}
                </div>
                <div className="text-xs text-[#3E4A63] dark:text-[#C5C9D0]">{user.email}</div>
              </div>
            </div>

            {/* Per-User Appearance Preference */}
            <div className="mt-5 border-t border-[#D4CCBC] pt-4 dark:border-[#2C3038]">
              <div className="text-xs font-medium text-[#14213D] dark:text-[#FAF7F2]">
                Interface theme
              </div>
              <p className="mt-0.5 text-xs text-[#3E4A63] dark:text-[#C5C9D0]">
                Follows your browser preference by default, or saves your selection across the app.
              </p>
              <div className="mt-3 grid grid-cols-2 gap-2">
                <button
                  type="button"
                  onClick={() => setTheme('light')}
                  aria-pressed={theme === 'light'}
                  className={`flex items-center justify-center gap-2 rounded-lg border px-3 py-2 text-xs font-medium transition-colors duration-150 ${
                    theme === 'light'
                      ? 'border-[#14213D] bg-[#D9E2FF] text-[#14213D] dark:border-[#EEC067] dark:bg-[#262A32] dark:text-[#EEC067]'
                      : 'border-[#D4CCBC] bg-[#FCF9F4] text-[#3E4A63] hover:text-[#14213D] dark:border-[#2C3038] dark:bg-[#141619] dark:text-[#C5C9D0] dark:hover:text-[#FAF7F2]'
                  }`}
                >
                  <Sun size={14} strokeWidth={1.5} />
                  Light mode
                </button>
                <button
                  type="button"
                  onClick={() => setTheme('dark')}
                  aria-pressed={theme === 'dark'}
                  className={`flex items-center justify-center gap-2 rounded-lg border px-3 py-2 text-xs font-medium transition-colors duration-150 ${
                    theme === 'dark'
                      ? 'border-[#14213D] bg-[#D9E2FF] text-[#14213D] dark:border-[#EEC067] dark:bg-[#262A32] dark:text-[#EEC067]'
                      : 'border-[#D4CCBC] bg-[#FCF9F4] text-[#3E4A63] hover:text-[#14213D] dark:border-[#2C3038] dark:bg-[#141619] dark:text-[#C5C9D0] dark:hover:text-[#FAF7F2]'
                  }`}
                >
                  <Moon size={14} strokeWidth={1.5} />
                  Dark mode
                </button>
              </div>
            </div>

            <div className="mt-5 flex items-center justify-between border-t border-[#D4CCBC] pt-4 dark:border-[#2C3038]">
              <span className="inline-flex items-center gap-1.5 text-xs text-[#168B61] dark:text-[#55B88A]">
                <CheckCircle2 size={14} strokeWidth={1.5} /> Authenticated private session
              </span>
              <Button variant="danger" onClick={logout} className="!py-1.5 !text-xs">
                <LogOut size={14} strokeWidth={1.5} /> Sign out
              </Button>
            </div>
          </div>

          <div className="card p-5">
            <h2 className="font-display text-[15px] font-semibold text-[#14213D] dark:text-[#FAF7F2]">
              Security and data governance
            </h2>
            <ul className="mt-3 space-y-2.5 text-xs leading-5 text-[#3E4A63] dark:text-[#C5C9D0]">
              <li className="flex items-start gap-2">
                <CheckCircle2
                  size={14}
                  strokeWidth={1.5}
                  className="mt-0.5 shrink-0 text-[#168B61] dark:text-[#55B88A]"
                />
                All generated SQL queries are verified as strictly read-only SELECT statements.
              </li>
              <li className="flex items-start gap-2">
                <CheckCircle2
                  size={14}
                  strokeWidth={1.5}
                  className="mt-0.5 shrink-0 text-[#168B61] dark:text-[#55B88A]"
                />
                Database and SMTP credentials are stored encrypted on your local server.
              </li>
              <li className="flex items-start gap-2">
                <CheckCircle2
                  size={14}
                  strokeWidth={1.5}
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
