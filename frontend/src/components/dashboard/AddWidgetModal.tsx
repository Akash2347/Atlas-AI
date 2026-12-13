import { useState } from 'react';
import { LoaderCircle, Plus, X } from 'lucide-react';
import { CHART_REGISTRY } from '../../lib/chartContract';

type Props = {
  busy: boolean;
  onClose: () => void;
  onSubmit: (payload: { question: string; widget_type?: 'kpi' | 'chart' | 'table'; preferred_chart_type?: string }) => Promise<void>;
};

export default function AddWidgetModal({ busy, onClose, onSubmit }: Props) {
  const [question, setQuestion] = useState('');
  const [widgetType, setWidgetType] = useState<'auto' | 'kpi' | 'chart' | 'table'>('auto');
  const [chartType, setChartType] = useState<string>('');

  async function handleSubmit(e: React.FormEvent) {
    e.preventDefault();
    if (!question.trim() || busy) return;
    await onSubmit({
      question: question.trim(),
      widget_type: widgetType === 'auto' ? undefined : widgetType,
      preferred_chart_type: widgetType === 'chart' && chartType ? chartType : undefined,
    });
  }

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-slate-950/50 p-4 backdrop-blur-xs">
      <div className="w-full max-w-md rounded-2xl border border-[#E2E8F0] bg-white p-5 shadow-xl dark:border-[#29384F] dark:bg-[#172338]">
        <div className="flex items-center justify-between">
          <h3 className="text-sm font-bold text-[#111827] dark:text-[#F1F5F9]">Add Dashboard Widget</h3>
          <button type="button" onClick={onClose} className="rounded p-1 text-[#64748B] hover:bg-[#F1F5F9] dark:hover:bg-[#1E2D47]">
            <X size={15} />
          </button>
        </div>

        <form onSubmit={e => void handleSubmit(e)} className="mt-4 space-y-3 text-xs">
          <div>
            <label className="mb-1 block font-semibold text-[#334155] dark:text-[#CBD5E1]">
              What should this widget show?
            </label>
            <textarea
              rows={3}
              required
              value={question}
              onChange={e => setQuestion(e.target.value)}
              placeholder="e.g., Monthly trend of total volume over the last 12 months"
              className="w-full rounded-lg border border-[#CBD5E1] bg-white p-2.5 text-xs text-[#111827] focus:border-[#2563EB] focus:outline-none dark:border-[#384B66] dark:bg-[#0F172A] dark:text-[#F1F5F9]"
            />
          </div>

          <div className="grid grid-cols-2 gap-2.5">
            <div>
              <label className="mb-1 block font-semibold text-[#334155] dark:text-[#CBD5E1]">Widget type</label>
              <select
                value={widgetType}
                onChange={e => setWidgetType(e.target.value as typeof widgetType)}
                className="w-full rounded-lg border border-[#CBD5E1] bg-white px-2.5 py-1.5 text-xs dark:border-[#384B66] dark:bg-[#0F172A] dark:text-[#F1F5F9]"
              >
                <option value="auto">Auto-detect</option>
                <option value="kpi">KPI Card</option>
                <option value="chart">Chart</option>
                <option value="table">Summary Table</option>
              </select>
            </div>
            <div>
              <label className="mb-1 block font-semibold text-[#334155] dark:text-[#CBD5E1]">Preferred chart</label>
              <select
                value={chartType}
                disabled={widgetType !== 'chart'}
                onChange={e => setChartType(e.target.value)}
                className="w-full rounded-lg border border-[#CBD5E1] bg-white px-2.5 py-1.5 text-xs disabled:opacity-40 dark:border-[#384B66] dark:bg-[#0F172A] dark:text-[#F1F5F9]"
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
              className="rounded-lg border border-[#E2E8F0] px-3 py-1.5 font-medium text-[#64748B] hover:bg-[#F8FAFC] dark:border-[#29384F] dark:text-[#CBD5E1]"
            >
              Cancel
            </button>
            <button
              type="submit"
              disabled={busy || !question.trim()}
              className="inline-flex items-center gap-1.5 rounded-lg bg-[#2563EB] px-3.5 py-1.5 font-semibold text-white hover:bg-[#1D4ED8] disabled:opacity-50"
            >
              {busy ? <LoaderCircle size={13} className="animate-spin" /> : <Plus size={13} />}
              {busy ? 'Generating...' : 'Add Widget'}
            </button>
          </div>
        </form>
      </div>
    </div>
  );
}
