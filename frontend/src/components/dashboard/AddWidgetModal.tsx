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
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/55 p-4">
      <div className="w-full max-w-md rounded-xl border border-[#E1E8E5] bg-white p-5 shadow-float dark:border-[#292F30] dark:bg-[#151819] dark:shadow-[0_16px_40px_rgba(0,0,0,0.6)]">
        <div className="flex items-center justify-between">
          <h3 className="font-display text-sm font-semibold text-[#172421] dark:text-[#F1F3F2]">Add dashboard widget</h3>
          <button type="button" onClick={onClose} className="icon-button !h-7 !w-7">
            <X size={15} strokeWidth={1.5} />
          </button>
        </div>

        <form onSubmit={e => void handleSubmit(e)} className="mt-4 space-y-3 text-xs">
          <div>
            <label className="mb-1 block font-semibold text-[#3B4D48] dark:text-[#C8CFD1]">
              What should this widget show?
            </label>
            <textarea
              rows={3}
              required
              value={question}
              onChange={e => setQuestion(e.target.value)}
              placeholder="e.g., Monthly trend of total volume over the last 12 months"
              className="w-full rounded-lg border border-[#CBD6D1] bg-white p-2.5 text-xs text-[#172421] focus:border-[#0D9B78] focus:outline-none dark:border-[#363E40] dark:bg-[#0B0D0E] dark:text-[#F2F4F5]"
            />
          </div>

          <div className="grid grid-cols-2 gap-2.5">
            <div>
              <label className="mb-1 block font-semibold text-[#3B4D48] dark:text-[#C8CFD1]">Widget type</label>
              <select
                value={widgetType}
                onChange={e => setWidgetType(e.target.value as typeof widgetType)}
                className="w-full rounded-lg border border-[#CBD6D1] bg-white px-2.5 py-1.5 text-xs dark:border-[#363E40] dark:bg-[#0B0D0E] dark:text-[#F2F4F5]"
              >
                <option value="auto">Auto-detect</option>
                <option value="kpi">KPI Card</option>
                <option value="chart">Chart</option>
                <option value="table">Summary Table</option>
              </select>
            </div>
            <div>
              <label className="mb-1 block font-semibold text-[#3B4D48] dark:text-[#C8CFD1]">Preferred chart</label>
              <select
                value={chartType}
                disabled={widgetType !== 'chart'}
                onChange={e => setChartType(e.target.value)}
                className="w-full rounded-lg border border-[#CBD6D1] bg-white px-2.5 py-1.5 text-xs disabled:opacity-40 dark:border-[#363E40] dark:bg-[#0B0D0E] dark:text-[#F2F4F5]"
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
              className="rounded-lg border border-[#E1E8E5] px-3 py-1.5 font-medium text-[#687873] hover:bg-[#F7F9F8] dark:border-[#292F30] dark:text-[#C8CFD1]"
            >
              Cancel
            </button>
            <button
              type="submit"
              disabled={busy || !question.trim()}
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
