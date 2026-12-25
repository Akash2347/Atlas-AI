import { useEffect, useRef, useState } from 'react';
import {
  ArrowUp,
  Check,
  ChevronDown,
  CornerDownRight,
  LoaderCircle,
  Square,
  Zap,
} from 'lucide-react';
import { toast } from 'sonner';
import type { ModelSelection, Overview } from '../lib/api';
import { sanitizeErrorMessage } from '../lib/errorSanitizer';
import { cn } from '../lib/utils';
import DatasourcePillSelect from './DatasourcePillSelect';

type Props = {
  loading: boolean;
  hasSources: boolean;
  model: string;
  overview?: Overview | null;
  activeSourceId?: string;
  onSelectSource?: (id: string) => void;
  onModelChange?: (selection: ModelSelection) => Promise<void>;
  initialPrompt?: string;
  clearPrompt: () => void;
  onSend: (question: string) => void;
  onStop: () => void;
  onNavigateSources?: () => void;
  suggestions?: string[];
};

/** Owns the keystroke state so the conversation never re-renders while typing. */
export default function ChatComposer({
  loading,
  hasSources,
  model,
  overview,
  activeSourceId = 'all',
  onSelectSource,
  onModelChange,
  initialPrompt,
  clearPrompt,
  onSend,
  onStop,
  onNavigateSources,
  suggestions = [],
}: Props) {
  const [input, setInput] = useState('');
  const [modelOpen, setModelOpen] = useState(false);
  const [modelBusy, setModelBusy] = useState(false);

  const textRef = useRef<HTMLTextAreaElement>(null);
  const modelMenuRef = useRef<HTMLDivElement>(null);

  const connectedSources = overview?.sources ?? [];
  const activeSource =
    connectedSources.find(s => s.id === activeSourceId) ??
    connectedSources[0] ??
    null;
  const selectedProvider: ModelSelection['provider'] = overview?.provider ?? 'amd';
  const selectedModel =
    overview?.model ?? model ?? overview?.available_models?.amd ?? 'DeepSeek-V4.1-Flash';
  const modelLabel =
    selectedProvider === 'amd'
      ? selectedModel || 'AMD Token Lab'
      : selectedModel || 'Google Gemini';

  const modelOptions: Array<{
    provider: ModelSelection['provider'];
    model: string;
    providerLabel: string;
    label: string;
    note: string;
  }> = [
    {
      provider: 'amd',
      model: overview?.available_models?.amd ?? 'DeepSeek-V4.1-Flash',
      providerLabel: 'AMD Token Lab',
      label: overview?.available_models?.amd || 'DeepSeek-V4.1-Flash',
      note: overview?.provider_status?.amd ? 'Configured' : 'Missing API key or model',
    },
    {
      provider: 'gemini',
      model: overview?.available_models?.gemini ?? '',
      providerLabel: 'Google Gemini',
      label: overview?.available_models?.gemini || 'Model not configured',
      note: overview?.provider_status?.gemini ? 'Configured' : 'Missing API key or model',
    },
  ];

  const adjustHeight = (el: HTMLTextAreaElement | null) => {
    if (!el) return;
    el.style.height = 'auto';
    el.style.height = `${Math.min(el.scrollHeight, 160)}px`;
  };

  useEffect(() => {
    if (!initialPrompt) return;
    setInput(initialPrompt);
    clearPrompt();
    requestAnimationFrame(() => {
      adjustHeight(textRef.current);
      textRef.current?.focus();
    });
  }, [initialPrompt, clearPrompt]);

  useEffect(() => {
    const onOutsideClick = (event: MouseEvent) => {
      const target = event.target as Node;
      if (!modelMenuRef.current?.contains(target)) setModelOpen(false);
    };
    const onEscape = (event: KeyboardEvent) => {
      if (event.key === 'Escape') {
        setModelOpen(false);
      }
    };
    document.addEventListener('mousedown', onOutsideClick);
    document.addEventListener('keydown', onEscape);
    return () => {
      document.removeEventListener('mousedown', onOutsideClick);
      document.removeEventListener('keydown', onEscape);
    };
  }, []);

  async function chooseModel(selection: ModelSelection) {
    if (
      !onModelChange ||
      (selection.provider === selectedProvider && selection.model === selectedModel) ||
      modelBusy ||
      !selection.model
    ) {
      setModelOpen(false);
      return;
    }
    setModelBusy(true);
    try {
      await onModelChange(selection);
      setModelOpen(false);
    } catch (err) {
      toast.error(sanitizeErrorMessage(err, 'ai_provider'));
    } finally {
      setModelBusy(false);
    }
  }

  function submit() {
    if (loading || !hasSources) return;
    const question = input.trim();
    if (!question) return;
    setInput('');
    if (textRef.current) textRef.current.style.height = 'auto';
    onSend(question);
  }

  return (
    <div className="space-y-1.5">
      {/* Suggested Follow-up Question Chips */}
      {hasSources && !loading && suggestions.length > 0 && (
        <div
          role="region"
          aria-label="Suggested follow-up questions"
          className="flex items-center gap-1.5 overflow-x-auto pb-0.5 scroll-smooth [scrollbar-width:thin]"
        >
          <span className="inline-flex shrink-0 items-center gap-1 text-[11px] font-semibold text-[#3E4A63] dark:text-[#C5C9D0]">
            <CornerDownRight size={12} strokeWidth={1.6} className="text-[#7B5902] dark:text-[#EEC067]" />
            Follow-ups
          </span>
          {suggestions.slice(0, 4).map(suggestion => (
            <button
              key={suggestion}
              type="button"
              onClick={() => onSend(suggestion)}
              title={suggestion}
              className="max-w-[340px] shrink-0 truncate rounded-full border border-[#D4CCBC] bg-white px-2.5 py-0.5 text-[11.5px] font-semibold text-[#14213D] shadow-2xs transition-colors duration-state-change hover:border-[#7B5902] hover:bg-[#F7E6C4] hover:text-[#412D00] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[#7B5902]/35 dark:border-[#2C3038] dark:bg-[#1C1E22] dark:text-[#FAF7F2] dark:shadow-none dark:hover:border-[#EEC067]/70 dark:hover:bg-[#3B2B08] dark:hover:text-[#FFDEA4] sm:max-w-[440px]"
            >
              {suggestion}
            </button>
          ))}
        </div>
      )}

      {/* Unified Compact Rounded Composer Container */}
      <div className="rounded-lg border border-[#D4CCBC] bg-white px-3 pt-2 pb-1.5 shadow-panel transition-colors duration-state-change focus-within:border-[#7B5902] focus-within:ring-2 focus-within:ring-[#7B5902]/15 dark:border-[#2C3038] dark:bg-[#181A1E] dark:shadow-none dark:focus-within:border-[#EEC067] dark:focus-within:ring-[#EEC067]/20">
        {/* Top Input Area */}
        <textarea
          ref={textRef}
          rows={1}
          value={input}
          disabled={loading || !hasSources}
          placeholder={
            hasSources
              ? 'Ask a question about your connected databases or spreadsheets'
              : 'Connect a database or upload an Excel or CSV file to begin'
          }
          onChange={event => {
            setInput(event.target.value);
            adjustHeight(event.target);
          }}
          onKeyDown={event => {
            if (event.key === 'Enter' && !event.shiftKey && !event.nativeEvent.isComposing) {
              event.preventDefault();
              submit();
            }
          }}
          className="min-h-[30px] max-h-36 w-full resize-none bg-transparent px-1 py-1 text-[13.5px] leading-5 text-[#14213D] placeholder:text-[#6E778C] focus:outline-none disabled:cursor-not-allowed disabled:opacity-60 dark:text-[#FAF7F2] dark:placeholder:text-[#8B919E]"
        />

        {/* Subtle Divider + Compact Bottom Toolbar */}
        <div className="mt-1 flex flex-wrap items-center justify-between gap-2 border-t border-[#D4CCBC] pt-1.5 dark:border-[#2C3038]">
          {/* Left: Sources & AI Provider/Model Selectors */}
          <div className="flex min-w-0 flex-wrap items-center gap-1.5">
            {/* Sources Selector */}
            <DatasourcePillSelect
              sources={connectedSources}
              value={activeSource?.id ?? ''}
              onChange={id => onSelectSource?.(id)}
              ariaLabel="Active data source"
              title="Select active data source"
              emptyLabel="No sources"
              placement="top-left"
              size="sm"
              onOpenChange={open => {
                if (open) setModelOpen(false);
              }}
              onNavigateSources={onNavigateSources}
            />

            {/* AI Provider / Model Selector */}
            <div className="relative" ref={modelMenuRef}>
              <button
                type="button"
                aria-haspopup="listbox"
                aria-expanded={modelOpen}
                disabled={modelBusy}
                onClick={() => {
                  setModelOpen(v => !v);
                }}
                title="Select SQL generation provider"
                className={cn(
                  'inline-flex h-7 max-w-[220px] items-center gap-2 rounded-full border bg-[#191A1D] px-3 text-xs font-medium text-[#F5F2EB] transition-all duration-200 ease-out focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[#525866]/50 disabled:opacity-50',
                  modelOpen
                    ? 'border-[#4D525E] bg-[#202226] shadow-[0_4px_14px_rgba(0,0,0,0.24)]'
                    : 'border-[#2F3238] hover:border-[#454A54] hover:bg-[#202226]',
                )}
              >
                {modelBusy ? (
                  <LoaderCircle size={13} strokeWidth={1.65} className="shrink-0 animate-spin text-[#D8B45C]" />
                ) : (
                  <Zap size={13} strokeWidth={1.7} className="shrink-0 text-[#D8B45C]" />
                )}
                <span className="truncate font-mono text-[11px]">{modelLabel}</span>
                <ChevronDown
                  size={12}
                  strokeWidth={1.7}
                  className={cn(
                    'shrink-0 text-[#9DA3AE] transition-transform duration-200 ease-out',
                    modelOpen && 'rotate-180 text-[#E6E8EC]',
                  )}
                />
              </button>

              <div
                role="listbox"
                aria-label="Select AI model"
                data-open={modelOpen ? 'true' : 'false'}
                style={{ transformOrigin: 'bottom left' }}
                className="origin-menu absolute bottom-[calc(100%+8px)] left-0 z-50 flex w-64 flex-col gap-1.5 bg-transparent p-0"
              >
                {modelOptions.map(option => {
                  const isSelected = selectedProvider === option.provider;
                  return (
                    <button
                      key={`${option.provider}:${option.model}`}
                      type="button"
                      role="option"
                      aria-selected={isSelected}
                      onClick={() =>
                        void chooseModel({ provider: option.provider, model: option.model })
                      }
                      className={cn(
                        'flex w-full items-center gap-2.5 rounded-full border px-3.5 py-2 text-left transition-all duration-200 ease-out will-change-transform focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[#525866]/50',
                        'hover:-translate-y-[2.5px] hover:border-[#4D525E] hover:bg-[#23252A] hover:shadow-[0_6px_16px_rgba(0,0,0,0.3)]',
                        isSelected
                          ? 'border-[#4D525E] bg-[#23252A] text-[#FAF6ED] shadow-[0_4px_12px_rgba(0,0,0,0.25)]'
                          : 'border-[#2E3137] bg-[#191A1D] text-[#E6E2D8] shadow-[0_3px_10px_rgba(0,0,0,0.2)]',
                      )}
                    >
                      <Zap
                        size={13}
                        strokeWidth={1.7}
                        className={cn(
                          'shrink-0',
                          isSelected ? 'text-[#E3BE66]' : 'text-[#A8A39A]',
                        )}
                      />
                      <span className="min-w-0 flex-1">
                        <span className="block truncate text-xs font-medium">
                          {option.providerLabel}
                        </span>
                        <span className="block truncate font-mono text-[10px] text-[#9B978F]">
                          {option.label} · {option.note}
                        </span>
                      </span>
                      {isSelected && (
                        <Check size={13} strokeWidth={1.9} className="shrink-0 text-[#E3BE66]" />
                      )}
                    </button>
                  );
                })}
              </div>
            </div>
          </div>

          {/* Right: Circular Send / Stop Button */}
          <div className="ml-auto flex shrink-0 items-center gap-2.5">
            <button
              type="button"
              disabled={!loading && (!input.trim() || !hasSources)}
              onClick={loading ? onStop : submit}
              aria-label={loading ? 'Stop response' : 'Send question'}
              title={loading ? 'Stop response' : 'Send question'}
              className={`flex h-7 w-7 shrink-0 items-center justify-center rounded-full transition-all duration-state-change active:scale-95 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[#7B5902]/45 disabled:cursor-not-allowed disabled:opacity-40 dark:focus-visible:ring-[#EEC067]/50 ${
                loading
                  ? 'bg-[#BA1A1A] text-white hover:bg-[#93000A] dark:bg-[#FFB4AB] dark:text-[#690005]'
                  : 'bg-[#14213D] text-[#FAF7F2] hover:bg-[#1E3159] dark:bg-[#FAF7F2] dark:text-[#0E0F11] dark:hover:bg-[#EDE7DC]'
              }`}
            >
              {loading ? <Square size={11} fill="currentColor" /> : <ArrowUp size={15} strokeWidth={2.2} />}
            </button>
          </div>
        </div>
      </div>
    </div>
  );
}
