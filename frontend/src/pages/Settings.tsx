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
  const [openAIModels, setOpenAIModels] = useState<string[]>([]);

  const selectedProvider = overview?.provider ?? 'nvidia';
  const selectedModel = overview?.model ?? 'z-ai/glm-5.3';

  useEffect(() => {
    if (!overview?.provider_status?.openai) return;
    void api
      .modelHealth('openai')
      .then(res => setOpenAIModels(res.models ?? []))
      .catch(() => setOpenAIModels([]));
  }, [overview?.provider_status?.openai]);

  const providers: Array<{
    provider: ModelSelection['provider'];
    title: string;
    model: string;
    description: string;
    configured: boolean;
  }> = [
    {
      provider: 'nvidia',
      title: 'NVIDIA NIM (GLM-5.3)',
      model: overview?.available_models?.nvidia || 'z-ai/glm-5.3',
      description: 'High-accuracy SQL generation via configured NVIDIA NIM endpoint.',
      configured: Boolean(overview?.provider_status?.nvidia),
    },
    {
      provider: 'gemini',
      title: 'Google Gemini',
      model: overview?.available_models?.gemini || 'gemini-3.6-flash',
      description: 'Fast analytical SQL generation with automatic fallback chain.',
      configured: Boolean(overview?.provider_status?.gemini),
    },
    {
      provider: 'amd',
      title: 'AMD Token Lab',
      model: overview?.available_models?.amd || '',
      description: 'OpenAI-compatible AMD Token Lab inference gateway.',
      configured: Boolean(overview?.provider_status?.amd),
    },
    {
      provider: 'openai',
      title: 'OpenAI',
      model: openAIModels[0] || overview?.available_models?.openai || '',
      description: 'Structured SQL generation with OpenAI models.',
      configured: Boolean(overview?.provider_status?.openai),
    },
  ];

  async function selectProvider(provider: ModelSelection['provider'], model: string) {
    if (!model) {
      toast.error('Configure this provider model in your server .env file first.');
      return;
    }
    setBusyProvider(provider);
    try {
      await onModelChange({ provider, model });
      toast.success(`Switched SQL model to ${provider.toUpperCase()} (${model})`);
    } catch (err) {
      toast.error(err instanceof Error ? err.message : 'Unable to switch model');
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
      <div className="flex gap-1 border-b border-[#E2E8F0] dark:border-[#29384F]">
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
            <div className="flex flex-wrap items-center justify-between gap-3 border-b border-[#E2E8F0] pb-4 dark:border-[#29384F]">
              <div>
                <h2 className="font-display text-base font-bold text-[#111827] dark:text-[#F1F5F9]">
                  SQL Generation Provider
                </h2>
                <p className="mt-1 text-xs text-[#64748B] dark:text-[#94A3B8]">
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
                        ? 'border-[#2563EB] bg-[#EFF6FF]/60 dark:border-[#60A5FA] dark:bg-[#60A5FA]/12'
                        : 'border-[#E2E8F0] bg-white hover:border-[#CBD5E1] dark:border-[#29384F] dark:bg-[#111C31] dark:hover:border-[#384B66]'
                    }`}
                  >
                    <div className="flex items-start justify-between gap-2">
                      <div>
                        <div className="text-sm font-bold text-[#111827] dark:text-[#F1F5F9]">
                          {item.title}
                        </div>
                        <div className="mt-0.5 font-mono text-[11px] text-[#64748B] dark:text-[#94A3B8]">
                          {item.model || 'Not configured'}
                        </div>
                      </div>
                      <Badge tone={item.configured ? 'good' : 'neutral'}>
                        {item.configured ? 'Configured' : 'Unconfigured'}
                      </Badge>
                    </div>
                    <p className="mt-2.5 text-xs leading-5 text-[#475569] dark:text-[#CBD5E1]">
                      {item.description}
                    </p>
                    <div className="mt-4 flex items-center justify-end">
                      {isSelected ? (
                        <span className="inline-flex items-center gap-1 text-xs font-semibold text-[#2563EB] dark:text-[#60A5FA]">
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
              <div className="flex h-9 w-9 shrink-0 items-center justify-center rounded-lg bg-[#ECFDF5] text-[#10B981] dark:bg-[#34D399]/14 dark:text-[#34D399]">
                <ShieldCheck size={18} />
              </div>
              <div>
                <h3 className="text-sm font-bold text-[#111827] dark:text-[#F1F5F9]">
                  Local Schema & Result Interpretation
                </h3>
                <p className="mt-1 text-xs leading-5 text-[#64748B] dark:text-[#94A3B8]">
                  Schema enrichment and natural-language result interpretation run through your
                  configured local model (
                  <code className="rounded bg-[#F1F5F9] px-1.5 py-0.5 font-mono text-[11px] text-[#111827] dark:bg-[#111C31] dark:text-[#F1F5F9]">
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
            <h2 className="font-display text-base font-bold text-[#111827] dark:text-[#F1F5F9]">
              Workspace Profile
            </h2>
            <div className="mt-4 flex items-center gap-3.5">
              <div className="flex h-12 w-12 items-center justify-center rounded-full border border-[#BFDBFE] bg-[#EFF6FF] text-sm font-bold text-[#2563EB] dark:border-[#60A5FA]/35 dark:bg-[#60A5FA]/15 dark:text-[#60A5FA]">
                {initials(user.name)}
              </div>
              <div>
                <div className="text-sm font-bold text-[#111827] dark:text-[#F1F5F9]">
                  {user.name}
                </div>
                <div className="text-xs text-[#64748B] dark:text-[#94A3B8]">{user.email}</div>
              </div>
            </div>

            {/* Per-User Appearance Preference */}
            <div className="mt-5 border-t border-[#E2E8F0] pt-4 dark:border-[#29384F]">
              <div className="text-xs font-semibold text-[#334155] dark:text-[#CBD5E1]">
                Interface Theme
              </div>
              <p className="mt-0.5 text-[11px] text-[#64748B] dark:text-[#94A3B8]">
                Saved for your account on this device.
              </p>
              <div className="mt-2.5 grid grid-cols-2 gap-2">
                <button
                  type="button"
                  onClick={() => setTheme('light')}
                  aria-pressed={theme === 'light'}
                  className={`flex items-center justify-center gap-2 rounded-lg border px-3 py-2 text-xs font-semibold transition-colors ${
                    theme === 'light'
                      ? 'border-[#2563EB] bg-[#EFF6FF] text-[#2563EB] dark:border-[#60A5FA] dark:bg-[#60A5FA]/15 dark:text-[#60A5FA]'
                      : 'border-[#E2E8F0] bg-[#F8FAFC] text-[#475569] hover:text-[#111827] dark:border-[#29384F] dark:bg-[#111C31] dark:text-[#94A3B8] dark:hover:text-[#F1F5F9]'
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
                      ? 'border-[#2563EB] bg-[#EFF6FF] text-[#2563EB] dark:border-[#60A5FA] dark:bg-[#60A5FA]/15 dark:text-[#60A5FA]'
                      : 'border-[#E2E8F0] bg-[#F8FAFC] text-[#475569] hover:text-[#111827] dark:border-[#29384F] dark:bg-[#111C31] dark:text-[#94A3B8] dark:hover:text-[#F1F5F9]'
                  }`}
                >
                  <Moon size={14} />
                  Dark Mode
                </button>
              </div>
            </div>

            <div className="mt-5 flex items-center justify-between border-t border-[#E2E8F0] pt-4 dark:border-[#29384F]">
              <span className="inline-flex items-center gap-1.5 text-xs text-[#059669] dark:text-[#34D399]">
                <CheckCircle2 size={14} /> Authenticated private session
              </span>
              <Button variant="danger" onClick={logout} className="!py-1.5 !text-xs">
                <LogOut size={14} /> Sign out
              </Button>
            </div>
          </div>

          <div className="card p-5">
            <h2 className="font-display text-base font-bold text-[#111827] dark:text-[#F1F5F9]">
              Security & Data Governance
            </h2>
            <ul className="mt-3 space-y-2.5 text-xs leading-5 text-[#475569] dark:text-[#CBD5E1]">
              <li className="flex items-start gap-2">
                <CheckCircle2
                  size={14}
                  className="mt-0.5 shrink-0 text-[#10B981] dark:text-[#34D399]"
                />
                All generated SQL queries are verified as strictly read-only SELECT statements.
              </li>
              <li className="flex items-start gap-2">
                <CheckCircle2
                  size={14}
                  className="mt-0.5 shrink-0 text-[#10B981] dark:text-[#34D399]"
                />
                Database and SMTP credentials are stored encrypted on your local server.
              </li>
              <li className="flex items-start gap-2">
                <CheckCircle2
                  size={14}
                  className="mt-0.5 shrink-0 text-[#10B981] dark:text-[#34D399]"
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
