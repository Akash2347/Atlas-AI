import { useMemo, useState } from 'react';
import { LoaderCircle, Plus, X } from 'lucide-react';
import { CHART_REGISTRY } from '../../lib/chartContract';
import { useFormValidation, validateMinLength, validateRequired } from '../../lib/validation';
import { FieldError } from '../UI';

type Props = {
  busy: boolean;
  onClose: () => void;
  onSubmit: (payload: { question: string; widget_type?: 'kpi' | 'chart' | 'table'; preferred_chart_type?: string }) => Promise<void>;
};

export default function AddWidgetModal({ busy, onClose, onSubmit }: Props) {
  const [question, setQuestion] = useState('');
  const [widgetType, setWidgetType] = useState<'auto' | 'kpi' | 'chart' | 'table'>('auto');
  const [chartType, setChartType] = useState<string>('');

  const validators = useMemo(
    () => ({
      question: (v: string) =>
        validateRequired(v, 'Widget question') ?? validateMinLength(v, 3, 'Widget question'),
    }),
    [],
  );
  const validation = useFormValidation(validators);

  async function handleSubmit(e: React.FormEvent) {
    e.preventDefault();
    if (busy || !validation.validateAll({ question })) return;
    await onSubmit({
      question: question.trim(),
      widget_type: widgetType === 'auto' ? undefined : widgetType,
      preferred_chart_type: widgetType === 'chart' && chartType ? chartType : undefined,
    });
  }

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/55 p-4">
      <div className="w-full max-w-md rounded-xl border border-[#D4CCBC] bg-white p-5 shadow-float dark:border-[#2C3038] dark:bg-[#1C1E22] dark:shadow-[0_16px_40px_rgba(0,0,0,0.6)]">
        <div className="flex items-center justify-between">
          <h3 className="font-display text-sm font-semibold text-[#14213D] dark:text-[#FAF7F2]">Add dashboard widget</h3>
          <button type="button" onClick={onClose} className="icon-button !h-7 !w-7">
            <X size={15} strokeWidth={1.5} />
          </button>
        </div>

        <form onSubmit={e => void handleSubmit(e)} noValidate className="mt-4 space-y-3 text-xs">
          <div>
            <label htmlFor="add-widget-question" className="mb-1 block font-semibold text-[#3B4D48] dark:text-[#C5C9D0]">
              What should this widget show?
            </label>
            <textarea
              id="add-widget-question"
              rows={3}
              required
              value={question}
              aria-invalid={validation.errors.question ? true : undefined}
              aria-describedby={validation.errors.question ? 'add-widget-question-error' : undefined}
              onChange={e => {
                const next = e.target.value;
                setQuestion(next);
                validation.onChangeField('question', { question: next });
              }}
              onBlur={() => validation.onBlurField('question', { question })}
              placeholder="e.g., Monthly trend of total volume over the last 12 months"
              className={`w-full rounded-lg border bg-white p-2.5 text-xs text-[#14213D] focus:outline-none dark:bg-[#0E0F11] dark:text-[#FAF7F2] ${
                validation.errors.question
                  ? 'border-[#BA1A1A] focus:border-[#BA1A1A] dark:border-[#FFB4AB] dark:focus:border-[#FFB4AB]'
                  : 'border-[#B8AF9D] focus:border-[#14213D] dark:border-[#3C424D]'
              }`}
            />
            <FieldError id="add-widget-question-error" message={validation.errors.question} />
          </div>

          <div className="grid grid-cols-2 gap-2.5">
            <div>
              <label className="mb-1 block font-semibold text-[#3B4D48] dark:text-[#C5C9D0]">Widget type</label>
              <select
                value={widgetType}
                onChange={e => setWidgetType(e.target.value as typeof widgetType)}
                className="w-full rounded-lg border border-[#B8AF9D] bg-white px-2.5 py-1.5 text-xs dark:border-[#3C424D] dark:bg-[#0E0F11] dark:text-[#FAF7F2]"
              >
                <option value="auto">Auto-detect</option>
                <option value="kpi">KPI Card</option>
                <option value="chart">Chart</option>
                <option value="table">Summary Table</option>
              </select>
            </div>
            <div>
              <label className="mb-1 block font-semibold text-[#3B4D48] dark:text-[#C5C9D0]">Preferred chart</label>
              <select
                value={chartType}
                disabled={widgetType !== 'chart'}
                onChange={e => setChartType(e.target.value)}
                className="w-full rounded-lg border border-[#B8AF9D] bg-white px-2.5 py-1.5 text-xs disabled:opacity-40 dark:border-[#3C424D] dark:bg-[#0E0F11] dark:text-[#FAF7F2]"
              >
                <option value="">Automatic</option>
                {CHART_REGISTRY.map(c => (
                  <option key={c.type} value={c.type}>
                    {c.label}
                  </option>
                ))}
              </select>
            </div>
          </div>

          <div className="flex justify-end gap-2 pt-2">
            <button
              type="button"
              onClick={onClose}
              className="rounded-lg border border-[#D4CCBC] px-3 py-1.5 font-medium text-[#3E4A63] hover:bg-[#FCF9F4] dark:border-[#2C3038] dark:text-[#C5C9D0]"
            >
              Cancel
            </button>
            <button
              type="submit"
              disabled={busy}
              className="btn-primary !py-1.5 !text-xs"
            >
              {busy ? <LoaderCircle size={13} strokeWidth={1.5} className="animate-spin" /> : <Plus size={13} strokeWidth={1.5} />}
              {busy ? 'Generating...' : 'Add widget'}
            </button>
          </div>
        </form>
      </div>
    </div>
  );
}
