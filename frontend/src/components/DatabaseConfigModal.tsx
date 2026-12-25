import { useEffect, useMemo, useRef, useState } from 'react';
import {
  AlertTriangle,
  ArrowLeft,
  BookOpen,
  CheckCircle2,
  CloudUpload,
  Eye,
  FileText,
  History,
  LoaderCircle,
  PlugZap,
  RefreshCw,
  Settings2,
  ShieldAlert,
  Trash2,
  Upload,
  X,
} from 'lucide-react';
import { toast } from 'sonner';
import type {
  Database as DatabaseData,
  DatabaseType,
  KnowledgeDocument,
  KnowledgeDocumentDetail,
  KnowledgeOverview,
} from '../lib/api';
import { api } from '../lib/api';
import { sanitizeErrorMessage } from '../lib/errorSanitizer';
import { AnimatedCheckmark, Badge, Button, CollapsibleDeleteItem, Input, Loading } from './UI';
import MinimalPillSelect from './MinimalPillSelect';
import { useDeleteCollapse } from '../lib/useDeleteCollapse';
import {
  useFormValidation,
  validateHost,
  validatePort,
  validateRequired,
} from '../lib/validation';

type Props = {
  db: DatabaseData;
  dbTypes: DatabaseType[];
  initialTab?: 'connection' | 'knowledge';
  onClose: () => void;
  onSaved: () => void;
};

const MAX_DOC_BYTES = 20 * 1024 * 1024;
const ALLOWED_EXT_RE = /\.(pdf|docx)$/i;

function statusTone(status: string): 'good' | 'warn' | 'danger' | 'neutral' {
  if (status === 'ready' || status === 'MATCHED' || status === 'Verified' || status === 'active' || status === 'stored') return 'good';
  if (
    status === 'partially_matched' ||
    status === 'PARTIALLY_MATCHED' ||
    status === 'pending_confirmation' ||
    status === 'Needs review' ||
    status === 'stale' ||
    status === 'removed'
  ) {
    return 'warn';
  }
  if (status === 'rejected' || status === 'failed' || status === 'MISMATCHED' || status === 'UNVERIFIABLE' || status === 'Conflict') {
    return 'danger';
  }
  return 'neutral';
}

function formatDocStatus(status: string): string {
  const map: Record<string, string> = {
    uploading: 'Uploading',
    validating: 'Validating',
    processing: 'Processing',
    ready: 'Ready',
    partially_matched: 'Partially matched',
    rejected: 'Rejected',
    failed: 'Failed',
    MATCHED: 'Matched',
    PARTIALLY_MATCHED: 'Partially matched',
    MISMATCHED: 'Mismatched',
    UNVERIFIABLE: 'Unverifiable',
  };
  return map[status] || status;
}

function formatKnowledgeStatus(doc: KnowledgeDocument): string {
  if (doc.knowledge_status === 'active') {
    return doc.knowledge_version ? `Active · v${doc.knowledge_version}` : 'Active';
  }
  if (doc.knowledge_status === 'pending_confirmation') return 'Awaiting confirmation';
  if (doc.knowledge_status === 'stale') return 'Revalidation required';
  if (doc.knowledge_status === 'deleted') return 'Deleted';
  return 'Inactive';
}

export default function DatabaseConfigModal({
  db,
  dbTypes,
  initialTab = 'connection',
  onClose,
  onSaved,
}: Props) {
  const [tab, setTab] = useState<'connection' | 'knowledge'>(initialTab);

  // Connection Edit state (never prepopulates stored password!)
  const [form, setForm] = useState({
    dialect: db.dialect || 'mssql',
    label: db.label || '',
    host: db.host || '',
    port: db.port ?? 0,
    database: db.database || '',
    schema_name: db.schema_name || '',
    authMode: (db.auth_mode || (db.dialect === 'mssql' && !db.username ? 'windows' : 'sql')) as 'sql' | 'windows',
    username: db.username || '',
    password: '',
    saveDisconnected: false,
  });
  const [testing, setTesting] = useState(false);
  const [testResult, setTestResult] = useState<{ ok: boolean; message: string } | null>(null);
  const [saving, setSaving] = useState(false);

  // Database Knowledge state
  const [knowledge, setKnowledge] = useState<KnowledgeOverview | null>(null);
  const [knowledgeLoading, setKnowledgeLoading] = useState(false);
  const [uploadingPhase, setUploadingPhase] = useState<string | null>(null);
  const [uploadAlert, setUploadAlert] = useState<{ tone: 'error' | 'warn' | 'success'; message: string } | null>(null);
  const [replaceTarget, setReplaceTarget] = useState<KnowledgeDocument | null>(null);
  const [busyAction, setBusyAction] = useState<{ docId: string; kind: string } | null>(null);
  const [pendingConfirmAction, setPendingConfirmAction] = useState<{
    doc: KnowledgeDocument;
    action: 'remove_source' | 'delete_learned';
  } | null>(null);
  const [showRejections, setShowRejections] = useState(false);

  // Dedicated Inspector state (prevents stale data across consecutive inspections!)
  const [inspectorOpen, setInspectorOpen] = useState(false);
  const [inspectLoading, setInspectLoading] = useState(false);
  const [inspectError, setInspectError] = useState<string | null>(null);
  const [inspectDetail, setInspectDetail] = useState<KnowledgeDocumentDetail | null>(null);

  const fileInputRef = useRef<HTMLInputElement>(null);
  const replaceInputRef = useRef<HTMLInputElement>(null);
  const modalBodyRef = useRef<HTMLDivElement>(null);
  const docDelete = useDeleteCollapse();

  const currentType = dbTypes.find(kind => kind.id === form.dialect);
  const needsHost = currentType?.requires_host !== false;
  const needsCreds =
    currentType?.requires_credentials !== false &&
    !(form.dialect === 'mssql' && form.authMode === 'windows');

  const validators = useMemo(
    () => ({
      label: (v: string) => validateRequired(v, 'Connection display name'),
      host: (v: string) => (needsHost ? validateHost(v) : null),
      port: (v: number) => (needsHost ? validatePort(v, { min: 0, max: 65535 }) : null),
      database: (v: string) => validateRequired(v, 'Database name'),
      username: (v: string) => (needsCreds ? validateRequired(v, 'Username') : null),
    }),
    [needsHost, needsCreds],
  );
  const validation = useFormValidation(validators);

  async function loadKnowledge() {
    setKnowledgeLoading(true);
    try {
      const data = await api.databaseKnowledge(db.id);
      setKnowledge(data);
    } catch (err) {
      toast.error(sanitizeErrorMessage(err, 'database'));
    } finally {
      setKnowledgeLoading(false);
    }
  }

  useEffect(() => {
    void loadKnowledge();
  }, [db.id]);

  function validateClientFile(file: File): string | null {
    if (!ALLOWED_EXT_RE.test(file.name)) {
      return `"${file.name}" is not supported. Only PDF (.pdf) and Microsoft Word (.docx) documents are allowed.`;
    }
    if (file.size === 0) {
      return `"${file.name}" is empty.`;
    }
    if (file.size > MAX_DOC_BYTES) {
      return `"${file.name}" exceeds the 20 MB maximum file size.`;
    }
    return null;
  }

  async function handleTestConnection() {
    if (!validation.validateAll(form)) return;
    setTesting(true);
    setTestResult(null);
    try {
      const res = await api.testDatabase(db.id, {
        dialect: form.dialect,
        label: form.label,
        host: form.host,
        port: form.port,
        database: form.database,
        schema_name: form.schema_name,
        auth_mode: form.dialect === 'mssql' ? form.authMode : 'sql',
        username: form.dialect === 'mssql' && form.authMode === 'windows' ? '' : form.username,
        password: form.dialect === 'mssql' && form.authMode === 'windows' ? '' : form.password || undefined,
      });
      setTestResult({ ok: true, message: res.message || 'Connection verified.' });
      toast.success('Connection test succeeded');
    } catch (err) {
      const msg = sanitizeErrorMessage(err, 'database_connection');
      setTestResult({ ok: false, message: msg });
      toast.error(msg);
    } finally {
      setTesting(false);
    }
  }

  async function handleSaveConnection(e: React.FormEvent) {
    e.preventDefault();
    if (!validation.validateAll(form)) return;
    setSaving(true);
    try {
      const res = await api.updateDatabase(db.id, {
        dialect: form.dialect,
        label: form.label,
        host: form.host,
        port: form.port,
        database: form.database,
        schema_name: form.schema_name,
        auth_mode: form.dialect === 'mssql' ? form.authMode : 'sql',
        username: form.dialect === 'mssql' && form.authMode === 'windows' ? '' : form.username,
        password: form.dialect === 'mssql' && form.authMode === 'windows' ? '' : form.password || undefined,
        save_disconnected: form.saveDisconnected,
      });
      if (res.target_changed) {
        toast.warning('Database target changed. Existing documentation has been marked for revalidation.');
      } else {
        toast.success(
          res.warning
            ? sanitizeErrorMessage(res.warning, 'database_connection')
            : 'Database connection updated',
        );
      }
      setForm(prev => ({ ...prev, password: '' }));
      onSaved();
      await loadKnowledge();
    } catch (err) {
      toast.error(sanitizeErrorMessage(err, 'database_connection'));
    } finally {
      setSaving(false);
    }
  }

  async function handleUploadDocuments(files: FileList | null) {
    if (!files?.length) return;
    setUploadAlert(null);
    const list = Array.from(files);
    for (const file of list) {
      const clientErr = validateClientFile(file);
      if (clientErr) {
        setUploadAlert({ tone: 'error', message: clientErr });
        toast.error(clientErr);
        if (fileInputRef.current) fileInputRef.current.value = '';
        return;
      }
    }
    setUploadingPhase('Validating & matching against live database schema…');
    try {
      for (const file of list) {
        const res = await api.uploadKnowledgeDocument(db.id, file);
        if (res.rejected) {
          const msg = res.error
            ? sanitizeErrorMessage(res.error, 'upload')
            : 'This document does not match the connected database or does not contain enough verifiable schema information. Please upload the correct database documentation containing relevant table and column information.';
          setUploadAlert({ tone: 'error', message: msg });
          toast.error(msg);
        } else if (res.awaiting_confirmation) {
          const msg = `"${file.name}" partially matched this database. Review its coverage below and confirm activation or discard it.`;
          setUploadAlert({ tone: 'warn', message: msg });
          toast.warning(msg);
        } else if (res.unchanged) {
          toast.info(`"${file.name}" is unchanged and already active.`);
        } else {
          const msg = `"${file.name}" validated and activated.`;
          setUploadAlert({ tone: 'success', message: msg });
          toast.success(msg);
        }
      }
      await loadKnowledge();
      onSaved();
    } catch (err) {
      const msg = sanitizeErrorMessage(err, 'upload');
      setUploadAlert({ tone: 'error', message: msg });
      toast.error(msg);
    } finally {
      setUploadingPhase(null);
      if (fileInputRef.current) fileInputRef.current.value = '';
    }
  }

  async function handleReplaceDocument(files: FileList | null) {
    if (!files?.length || !replaceTarget) return;
    const file = files[0];
    setUploadAlert(null);
    const clientErr = validateClientFile(file);
    if (clientErr) {
      setUploadAlert({ tone: 'error', message: clientErr });
      toast.error(clientErr);
      setReplaceTarget(null);
      if (replaceInputRef.current) replaceInputRef.current.value = '';
      return;
    }
    setUploadingPhase(`Validating replacement for ${replaceTarget.original_filename}…`);
    try {
      const res = await api.replaceKnowledgeDocument(db.id, replaceTarget.id, file);
      if (res.rejected) {
        const safeErr = res.error
          ? sanitizeErrorMessage(res.error, 'upload')
          : 'Replacement document did not match this database.';
        const msg = `${safeErr} Previous valid document and knowledge remain active.`;
        setUploadAlert({ tone: 'error', message: msg });
        toast.error(msg);
      } else if (res.awaiting_confirmation) {
        const msg = `Replacement partially matched. Previous valid version remains active until you confirm or discard the new version.`;
        setUploadAlert({ tone: 'warn', message: msg });
        toast.warning(msg);
      } else if (res.unchanged) {
        toast.info('Uploaded file is identical to the active version.');
      } else if (res.document) {
        const msg = `Updated "${res.document.original_filename}" to version ${res.document.version_number}.`;
        setUploadAlert({ tone: 'success', message: msg });
        toast.success(msg);
      }
      await loadKnowledge();
      onSaved();
    } catch (err) {
      const msg = sanitizeErrorMessage(err, 'upload');
      setUploadAlert({ tone: 'error', message: msg });
      toast.error(msg);
    } finally {
      setUploadingPhase(null);
      setReplaceTarget(null);
      if (replaceInputRef.current) replaceInputRef.current.value = '';
    }
  }

  async function handleConfirmPartial(doc: KnowledgeDocument) {
    if (busyAction) return;
    setBusyAction({ docId: doc.id, kind: 'confirm' });
    try {
      await api.confirmPartialDocument(db.id, doc.id);
      toast.success(`Partial documentation "${doc.original_filename}" activated for matched schema elements.`);
      setUploadAlert(null);
      await loadKnowledge();
      onSaved();
    } catch (err) {
      toast.error(sanitizeErrorMessage(err, 'upload'));
    } finally {
      setBusyAction(null);
    }
  }

  async function handleDiscardPartial(doc: KnowledgeDocument) {
    if (busyAction) return;
    setBusyAction({ docId: doc.id, kind: 'discard' });
    try {
      await api.discardPartialDocument(db.id, doc.id);
      toast.success(`Discarded "${doc.original_filename}".`);
      if (inspectDetail?.document.id === doc.id) {
        setInspectorOpen(false);
        setInspectDetail(null);
      }
      await loadKnowledge();
      onSaved();
    } catch (err) {
      toast.error(sanitizeErrorMessage(err, 'upload'));
    } finally {
      setBusyAction(null);
    }
  }

  async function handleInspect(docId: string) {
    // Clear previous state immediately so consecutive inspections never show stale data
    setInspectorOpen(true);
    setInspectDetail(null);
    setInspectError(null);
    setInspectLoading(true);
    modalBodyRef.current?.scrollTo({ top: 0, behavior: 'smooth' });
    try {
      const detail = await api.knowledgeDocumentDetail(db.id, docId);
      setInspectDetail(detail);
    } catch (err) {
      const msg = sanitizeErrorMessage(err, 'database');
      setInspectError(msg);
      toast.error(msg);
    } finally {
      setInspectLoading(false);
    }
  }

  async function executeRemoveSource(doc: KnowledgeDocument) {
    if (busyAction || docDelete.isDeleting(doc.id)) return;
    setBusyAction({ docId: doc.id, kind: 'remove_source' });
    try {
      await docDelete.runDelete(
        doc.id,
        async () => {
          const res = await api.removeKnowledgeSource(db.id, doc.id);
          setPendingConfirmAction(null);
          const msg = res.message || 'Source file removed — learned knowledge retained.';
          setUploadAlert({ tone: 'success', message: msg });
          toast.success(msg);
          if (inspectDetail?.document.id === doc.id) {
            setInspectorOpen(false);
            setInspectDetail(null);
          }
        },
        async () => {
          await loadKnowledge();
          onSaved();
        },
      );
    } catch (err) {
      const msg = sanitizeErrorMessage(err, 'upload');
      setUploadAlert({ tone: 'error', message: msg });
      toast.error(msg);
    } finally {
      setBusyAction(null);
    }
  }

  async function executeDeleteLearned(doc: KnowledgeDocument) {
    if (busyAction || docDelete.isDeleting(doc.id)) return;
    setBusyAction({ docId: doc.id, kind: 'delete_learned' });
    try {
      await docDelete.runDelete(
        doc.id,
        async () => {
          await api.deleteLearnedKnowledge(db.id, doc.id);
          setPendingConfirmAction(null);
          const msg = `Learned knowledge deleted for "${doc.original_filename}".`;
          setUploadAlert({ tone: 'success', message: msg });
          toast.success(msg);
          if (inspectDetail?.document.id === doc.id) {
            setInspectorOpen(false);
            setInspectDetail(null);
          }
        },
        async () => {
          await loadKnowledge();
          onSaved();
        },
      );
    } catch (err) {
      const msg = sanitizeErrorMessage(err, 'upload');
      setUploadAlert({ tone: 'error', message: msg });
      toast.error(msg);
    } finally {
      setBusyAction(null);
    }
  }

  const uploadedSourceDocs = (knowledge?.documents || []).filter(d => !d.source_removed);
  const retainedOnlyDocs = (knowledge?.documents || []).filter(d => d.source_removed && d.learned_knowledge_active);
  const recentRejections = knowledge?.recent_rejections || [];

  function renderExtractedMap(title: string, rawObj: unknown, docName: string, docVer: number, kVer: number, statusText: string) {
    const entries = rawObj && typeof rawObj === 'object' ? Object.entries(rawObj as Record<string, string>) : [];
    return (
      <div className="rounded-lg border border-[#D4CCBC] bg-white p-3 dark:border-[#2C3038] dark:bg-[#1C1E22]">
        <div className="flex items-center justify-between">
          <p className="text-xs font-semibold text-[#3E4A63] dark:text-[#C5C9D0]">
            {title} ({entries.length})
          </p>
        </div>
        {entries.length === 0 ? (
          <p className="mt-1 text-xs text-[#6E778C] dark:text-[#8B919E]">Not documented</p>
        ) : (
          <div className="mt-1.5 max-h-40 space-y-1.5 overflow-y-auto text-[11px]">
            {entries.map(([k, v]) => (
              <div key={k} className="border-b border-[#F6F2EA] pb-1 last:border-0 last:pb-0 dark:border-[#2C3038]">
                <div>
                  <strong className="font-mono text-[#14213D] dark:text-[#FAF7F2]">{k}:</strong>{' '}
                  <span className="text-[#3E4A63] dark:text-[#C5C9D0]">{String(v)}</span>
                </div>
                <p className="mt-0.5 text-[10px] text-[#6E778C]">
                  Source: {docName} (doc v{docVer}
                  {kVer > 0 ? ` · knowledge v${kVer}` : ''} · {statusText})
                </p>
              </div>
            ))}
          </div>
        )}
      </div>
    );
  }

  function renderExtractedList(title: string, rawList: unknown, docName: string, docVer: number, kVer: number, statusText: string) {
    const items = Array.isArray(rawList) ? (rawList as string[]) : [];
    return (
      <div className="rounded-lg border border-[#D4CCBC] bg-white p-3 dark:border-[#2C3038] dark:bg-[#1C1E22]">
        <p className="text-xs font-semibold text-[#3E4A63] dark:text-[#C5C9D0]">
          {title} ({items.length})
        </p>
        {items.length === 0 ? (
          <p className="mt-1 text-xs text-[#6E778C] dark:text-[#8B919E]">Not documented</p>
        ) : (
          <ul className="mt-1.5 space-y-1.5 text-[11px] text-[#3E4A63] dark:text-[#C5C9D0]">
            {items.map((item, idx) => (
              <li key={idx} className="border-b border-[#F6F2EA] pb-1 last:border-0 last:pb-0 dark:border-[#2C3038]">
                <div>• {item}</div>
                <p className="mt-0.5 text-[10px] text-[#6E778C]">
                  Source: {docName} (doc v{docVer}
                  {kVer > 0 ? ` · knowledge v${kVer}` : ''} · {statusText})
                </p>
              </li>
            ))}
          </ul>
        )}
      </div>
    );
  }

  return (
    <div
      className="fixed inset-0 z-[70] flex items-center justify-center bg-black/55 px-4 backdrop-blur-[2px]"
      onMouseDown={e => {
        if (e.target === e.currentTarget) onClose();
      }}
    >
      <div
        role="dialog"
        aria-modal="true"
        aria-label={`Configure ${db.label}`}
        className="card flex max-h-[88vh] w-full max-w-3xl flex-col overflow-hidden shadow-float"
      >
        {/* Header */}
        <div className="flex items-start justify-between border-b border-[#D4CCBC] bg-[#FCF9F4] px-6 py-4 dark:border-[#2C3038] dark:bg-[#141619]">
          <div className="min-w-0">
            <h2 className="truncate font-display text-base font-semibold text-[#14213D] dark:text-[#FAF7F2]">
              Configure {db.label}
            </h2>
            <p className="mt-0.5 text-xs text-[#3E4A63] dark:text-[#C5C9D0]">
              Edit connection settings or manage optional datasource-specific documentation.
            </p>
          </div>
          <button type="button" className="icon-button" onClick={onClose} aria-label="Close">
            <X size={16} strokeWidth={1.5} />
          </button>
        </div>

        {/* Tabs */}
        <div className="flex items-center gap-2 border-b border-[#D4CCBC] bg-white px-6 pt-3 dark:border-[#2C3038] dark:bg-[#1C1E22]">
          <button
            type="button"
            onClick={() => {
              setInspectorOpen(false);
              setTab('connection');
            }}
            className={`inline-flex items-center gap-1.5 border-b-2 px-3 pb-2.5 text-xs font-medium transition-colors ${
              tab === 'connection'
                ? 'border-[#14213D] font-semibold text-[#14213D] dark:border-[#EEC067] dark:text-[#EEC067]'
                : 'border-transparent text-[#3E4A63] hover:text-[#14213D] dark:text-[#C5C9D0] dark:hover:text-[#FAF7F2]'
            }`}
          >
            <Settings2 size={14} strokeWidth={1.5} /> Connection settings
          </button>
          <button
            type="button"
            onClick={() => setTab('knowledge')}
            className={`inline-flex items-center gap-1.5 border-b-2 px-3 pb-2.5 text-xs font-medium transition-colors ${
              tab === 'knowledge'
                ? 'border-[#14213D] font-semibold text-[#14213D] dark:border-[#EEC067] dark:text-[#EEC067]'
                : 'border-transparent text-[#3E4A63] hover:text-[#14213D] dark:text-[#C5C9D0] dark:hover:text-[#FAF7F2]'
            }`}
          >
            <BookOpen size={14} strokeWidth={1.5} /> Database knowledge
            {knowledge?.summary.has_active_knowledge && (
              <Badge tone="good">v{knowledge.summary.knowledge_version}</Badge>
            )}
            {knowledge?.summary.has_active_knowledge && knowledge?.summary.stale && <Badge tone="warn">Revalidate</Badge>}
          </button>
        </div>

        {/* Body */}
        <div ref={modalBodyRef} className="flex-1 overflow-y-auto p-6">
          {tab === 'connection' ? (
            <form className="space-y-4" onSubmit={handleSaveConnection} noValidate>
              <div className="grid gap-3 sm:grid-cols-2">
                <Input
                  label="Connection display name"
                  value={form.label}
                  error={validation.errors.label}
                  required
                  onChange={e => {
                    const next = { ...form, label: e.target.value };
                    setForm(next);
                    validation.onChangeField('label', next);
                  }}
                  onBlur={() => validation.onBlurField('label', form)}
                />
                <div className="block text-xs font-semibold text-[#3B4D48] dark:text-[#C5C9D0]">
                  <span className="mb-1.5 block">Database engine</span>
                  <MinimalPillSelect
                    ariaLabel="Database engine"
                    fullWidth
                    size="md"
                    alignText="left"
                    value={form.dialect}
                    onChange={nextDialect => {
                      const kind = dbTypes.find(v => v.id === nextDialect);
                      setForm(prev => ({
                        ...prev,
                        dialect: nextDialect,
                        port: kind?.default_port ?? prev.port,
                        authMode: nextDialect === 'mssql' ? prev.authMode : 'sql',
                      }));
                      validation.resetValidation();
                    }}
                    options={dbTypes.map(kind => ({
                      value: kind.id,
                      label: kind.label,
                    }))}
                  />
                </div>
              </div>

              {currentType?.requires_host !== false && (
                <div className="grid grid-cols-[1fr_120px] gap-3">
                  <Input
                    label="Host"
                    value={form.host}
                    error={validation.errors.host}
                    required
                    onChange={e => {
                      const next = { ...form, host: e.target.value };
                      setForm(next);
                      validation.onChangeField('host', next);
                    }}
                    onBlur={() => validation.onBlurField('host', form)}
                  />
                  <Input
                    label="Port"
                    type="number"
                    min={0}
                    max={65535}
                    required
                    value={form.port}
                    error={validation.errors.port}
                    onChange={e => {
                      const next = { ...form, port: Number(e.target.value) };
                      setForm(next);
                      validation.onChangeField('port', next);
                    }}
                    onBlur={() => validation.onBlurField('port', form)}
                  />
                </div>
              )}

              <div className="grid gap-3 sm:grid-cols-2">
                <Input
                  label="Database name"
                  required
                  value={form.database}
                  error={validation.errors.database}
                  onChange={e => {
                    const next = { ...form, database: e.target.value };
                    setForm(next);
                    validation.onChangeField('database', next);
                  }}
                  onBlur={() => validation.onBlurField('database', form)}
                />
                <Input
                  label="Schema (optional)"
                  placeholder="e.g. dbo"
                  value={form.schema_name}
                  onChange={e => setForm({ ...form, schema_name: e.target.value })}
                />
              </div>

              {form.dialect === 'mssql' && (
                <div className="block text-xs font-semibold text-[#3B4D48] dark:text-[#C5C9D0]">
                  <span className="mb-1.5 block">Authentication</span>
                  <MinimalPillSelect
                    ariaLabel="Authentication"
                    fullWidth
                    size="md"
                    alignText="left"
                    value={form.authMode}
                    onChange={val => {
                      setForm(prev => ({
                        ...prev,
                        authMode: val as 'sql' | 'windows',
                      }));
                      validation.resetValidation();
                    }}
                    options={[
                      { value: 'windows', label: 'Windows Authentication' },
                      { value: 'sql', label: 'SQL Server Authentication' },
                    ]}
                  />
                </div>
              )}

              {currentType?.requires_credentials !== false &&
                !(form.dialect === 'mssql' && form.authMode === 'windows') && (
                  <div className="grid gap-3 sm:grid-cols-2">
                    <Input
                      label="Username"
                      required
                      value={form.username}
                      error={validation.errors.username}
                      onChange={e => {
                        const next = { ...form, username: e.target.value };
                        setForm(next);
                        validation.onChangeField('username', next);
                      }}
                      onBlur={() => validation.onBlurField('username', form)}
                    />
                    <Input
                      label="Replacement password"
                      type="password"
                      autoComplete="new-password"
                      placeholder="Leave blank to keep stored password"
                      value={form.password}
                      onChange={e => setForm({ ...form, password: e.target.value })}
                    />
                  </div>
                )}

              <p className="text-[11px] text-[#3E4A63] dark:text-[#C5C9D0]">
                Stored passwords are encrypted at rest and never returned to the browser. Changing
                only the display name preserves all datasource knowledge; changing the database
                target triggers revalidation.
              </p>

              {testResult && (
                <div
                  className={`flex items-start gap-2 rounded-xl border px-3.5 py-2.5 text-xs ${
                    testResult.ok
                      ? 'border-[#B6C6F2] bg-[#E6F6EF] text-[#127250] dark:border-[#55B88A]/35 dark:bg-[#55B88A]/10 dark:text-[#55B88A]'
                      : 'border-[#F1C5C5] bg-[#FDEEEE] text-[#943939] dark:border-[#D97777]/35 dark:bg-[#D97777]/10 dark:text-[#D97777]'
                  }`}
                >
                  {testResult.ok ? <CheckCircle2 size={15} className="mt-0.5 shrink-0" /> : <AlertTriangle size={15} className="mt-0.5 shrink-0" />}
                  <span>{testResult.message}</span>
                </div>
              )}

              <label className="flex items-center gap-2 text-xs text-[#3E4A63] dark:text-[#C5C9D0]">
                <input
                  type="checkbox"
                  checked={form.saveDisconnected}
                  onChange={e => setForm({ ...form, saveDisconnected: e.target.checked })}
                  className="rounded border-[#B8AF9D]"
                />
                Save configuration as disconnected (skip live connection test)
              </label>

              <div className="flex flex-wrap items-center justify-between gap-2 border-t border-[#D4CCBC] pt-4 dark:border-[#2C3038]">
                <Button
                  type="button"
                  variant="ghost"
                  busy={testing}
                  onClick={() => void handleTestConnection()}
                >
                  <PlugZap size={14} /> Test Connection
                </Button>
                <div className="flex items-center gap-2">
                  <Button type="button" variant="ghost" onClick={onClose}>
                    Cancel
                  </Button>
                  <Button type="submit" busy={saving}>
                    Save Changes
                  </Button>
                </div>
              </div>
            </form>
          ) : inspectorOpen ? (
            /* Dedicated Full-Panel Document & Knowledge Inspector */
            <div className="space-y-4">
              <div className="flex items-center justify-between border-b border-[#D4CCBC] pb-3 dark:border-[#2C3038]">
                <Button
                  type="button"
                  variant="ghost"
                  className="!px-2.5 !py-1.5 !text-xs"
                  onClick={() => {
                    setInspectorOpen(false);
                    setInspectDetail(null);
                    setInspectError(null);
                  }}
                >
                  <ArrowLeft size={14} /> Back to Database Knowledge
                </Button>
                <span className="text-xs font-semibold text-[#3E4A63] dark:text-[#C5C9D0]">
                  Document &amp; Knowledge Inspector
                </span>
              </div>

              {inspectLoading ? (
                <Loading label="Loading document and extracted knowledge…" />
              ) : inspectError ? (
                <div className="rounded-xl border border-[#F1C5C5] bg-[#FDEEEE] p-4 text-xs text-[#943939] dark:border-[#D97777]/35 dark:bg-[#D97777]/10 dark:text-[#D97777]">
                  <div className="flex items-center gap-2 font-bold">
                    <AlertTriangle size={15} /> Unable to inspect document
                  </div>
                  <p className="mt-1">{inspectError}</p>
                </div>
              ) : inspectDetail ? (
                <>
                  {/* A. Document Information */}
                  <section className="rounded-xl border border-[#D4CCBC] bg-[#FCF9F4] p-4 dark:border-[#2C3038] dark:bg-[#141619]">
                    <h3 className="text-xs font-bold uppercase tracking-wider text-[#3E4A63] dark:text-[#C5C9D0]">
                      A. Document Information
                    </h3>
                    <div className="mt-2.5 grid gap-2 text-xs sm:grid-cols-2">
                      <div><span className="text-[#3E4A63]">Filename:</span> <strong>{inspectDetail.document.original_filename}</strong></div>
                      <div><span className="text-[#3E4A63]">Format:</span> <strong>{inspectDetail.document.file_format || inspectDetail.document.file_ext.toUpperCase()}</strong></div>
                      <div><span className="text-[#3E4A63]">File size:</span> <strong>{(inspectDetail.document.file_size / 1024).toFixed(1)} KB</strong></div>
                      <div><span className="text-[#3E4A63]">Document version:</span> <strong>v{inspectDetail.document.version_number}</strong></div>
                      <div><span className="text-[#3E4A63]">Uploaded:</span> <strong>{new Date(inspectDetail.document.created_at).toLocaleString()}</strong></div>
                      <div><span className="text-[#3E4A63]">Last processed:</span> <strong>{inspectDetail.document.last_processed_at ? new Date(inspectDetail.document.last_processed_at).toLocaleString() : 'N/A'}</strong></div>
                      <div className="flex items-center gap-1.5">
                        <span className="text-[#3E4A63]">Source status:</span>
                        <Badge tone={statusTone(inspectDetail.document.source_status || 'stored')}>
                          {inspectDetail.document.source_removed ? 'Removed' : 'Stored'}
                        </Badge>
                      </div>
                      <div className="flex items-center gap-1.5">
                        <span className="text-[#3E4A63]">Knowledge status:</span>
                        <Badge tone={statusTone(inspectDetail.document.knowledge_status || 'none')}>
                          {formatKnowledgeStatus(inspectDetail.document)}
                        </Badge>
                      </div>
                      <div className="flex items-center gap-1.5">
                        <span className="text-[#3E4A63]">Match status:</span>
                        <Badge tone={statusTone(inspectDetail.document.match_status)}>
                          {formatDocStatus(inspectDetail.document.match_status)}
                        </Badge>
                      </div>
                      <div className="flex items-center gap-1.5">
                        <span className="text-[#3E4A63]">Processing status:</span>
                        <Badge tone={statusTone(inspectDetail.document.status)}>
                          {formatDocStatus(inspectDetail.document.status)}
                        </Badge>
                      </div>
                    </div>
                  </section>

                  {/* B. Database Matching Report */}
                  <section className="rounded-xl border border-[#D4CCBC] bg-[#FCF9F4] p-4 dark:border-[#2C3038] dark:bg-[#141619]">
                    <h3 className="text-xs font-bold uppercase tracking-wider text-[#3E4A63] dark:text-[#C5C9D0]">
                      B. Database Matching Report
                    </h3>
                    <div className="mt-2 space-y-2 text-xs">
                      <p className="text-[#3B4D48] dark:text-[#C5C9D0]">
                        {inspectDetail.document.match_report?.reason || 'No validation notes recorded.'}
                      </p>
                      <div className="grid gap-2 sm:grid-cols-2">
                        <div><span className="text-[#3E4A63]">Connected datasource:</span> <strong>{inspectDetail.datasource_label || db.label} ({inspectDetail.database_name || db.database})</strong></div>
                        <div><span className="text-[#3E4A63]">Match confidence score:</span> <strong>{Math.round((inspectDetail.document.match_score || 0) * 100)}%</strong></div>
                        <div><span className="text-[#3E4A63]">Schema coverage:</span> <strong>{inspectDetail.document.match_report?.coverage?.table_coverage_pct ?? 0}% ({inspectDetail.document.match_report?.coverage?.matched_tables?.length ?? 0}/{inspectDetail.document.match_report?.coverage?.total_live_tables ?? 0} tables)</strong></div>
                        <div><span className="text-[#3E4A63]">Database / schema name matched:</span> <strong>{inspectDetail.document.match_report?.signals?.database_name_matched ? 'Yes' : 'No'}</strong></div>
                      </div>
                      <div>
                        <span className="font-semibold text-[#3E4A63]">Matching tables: </span>
                        {(inspectDetail.document.match_report?.coverage?.matched_tables?.length ?? 0) > 0
                          ? inspectDetail.document.match_report.coverage?.matched_tables?.join(', ')
                          : <span className="italic text-[#6E778C]">None</span>}
                      </div>
                      <div>
                        <span className="font-semibold text-[#3E4A63]">Matching columns: </span>
                        {(inspectDetail.document.match_report?.coverage?.matched_columns?.length ?? 0) > 0
                          ? inspectDetail.document.match_report.coverage?.matched_columns?.slice(0, 25).join(', ')
                          : <span className="italic text-[#6E778C]">None</span>}
                      </div>
                      {(inspectDetail.document.match_report?.injection_warnings?.length ?? 0) > 0 && (
                        <div className="rounded-lg border border-[#EAD5A7] bg-[#FDF6E7] px-3 py-2 text-[11px] text-[#8E6420] dark:border-[#D6A85C]/35 dark:bg-[#D6A85C]/10 dark:text-[#D6A85C]">
                          <strong>Validation warnings:</strong> {inspectDetail.document.match_report.injection_warnings?.join(' ')}
                        </div>
                      )}
                    </div>
                  </section>

                  {/* D. Relationship Verification */}
                  <section className="rounded-xl border border-[#D4CCBC] bg-[#FCF9F4] p-4 dark:border-[#2C3038] dark:bg-[#141619]">
                    <h3 className="text-xs font-bold uppercase tracking-wider text-[#3E4A63] dark:text-[#C5C9D0]">
                      C. Relationship Verification ({inspectDetail.relationships.length})
                    </h3>
                    {inspectDetail.relationships.length === 0 ? (
                      <p className="mt-2 text-xs italic text-[#6E778C]">Not documented</p>
                    ) : (
                      <div className="mt-2 space-y-2">
                        {inspectDetail.relationships.map((rel, i) => (
                          <div key={i} className="rounded-lg border border-[#D4CCBC] bg-white p-3 text-xs dark:border-[#2C3038] dark:bg-[#1C1E22]">
                            <div className="flex flex-wrap items-center gap-1.5">
                              <code className="font-mono font-semibold text-[#14213D] dark:text-[#FAF7F2]">
                                {rel.from_table}.{rel.from_column} → {rel.to_table}.{rel.to_column}
                              </code>
                              <Badge tone={statusTone(rel.verification_status)}>{rel.verification_status}</Badge>
                              <Badge tone="neutral">{rel.physical_fk ? 'Physical FK' : 'Business relationship'}</Badge>
                              {rel.cardinality && <span className="text-[11px] text-[#3E4A63]">{rel.cardinality}</span>}
                            </div>
                            {rel.evidence && rel.evidence.length > 0 && (
                              <p className="mt-1 text-[11px] text-[#3E4A63] dark:text-[#C5C9D0]">{rel.evidence.join(' ')}</p>
                            )}
                            <p className="mt-1 text-[10px] text-[#6E778C]">
                              Provenance: {inspectDetail.document.original_filename} (doc v{inspectDetail.document.version_number}
                              {inspectDetail.knowledge_version > 0 ? ` · knowledge v${inspectDetail.knowledge_version}` : ''})
                            </p>
                          </div>
                        ))}
                      </div>
                    )}
                  </section>

                  {/* C & E. Extracted Knowledge + Provenance */}
                  <section className="space-y-2.5">
                    <h3 className="text-xs font-bold uppercase tracking-wider text-[#3E4A63] dark:text-[#C5C9D0]">
                      D. Extracted Knowledge &amp; Provenance
                    </h3>
                    {(() => {
                      const dn = inspectDetail.document.original_filename;
                      const dv = inspectDetail.document.version_number;
                      const kv = inspectDetail.knowledge_version;
                      const st = formatDocStatus(inspectDetail.document.match_status);
                      return (
                        <div className="grid gap-2.5">
                          {renderExtractedList('Database Descriptions', inspectDetail.extracted.database_descriptions, dn, dv, kv, st)}
                          {renderExtractedMap('Schema Descriptions', inspectDetail.extracted.schema_descriptions, dn, dv, kv, st)}
                          {renderExtractedMap('Table Descriptions', inspectDetail.extracted.tables, dn, dv, kv, st)}
                          {renderExtractedMap('Column Descriptions', inspectDetail.extracted.columns, dn, dv, kv, st)}
                          {renderExtractedMap('Business Terminology', inspectDetail.extracted.business_terms, dn, dv, kv, st)}
                          {renderExtractedMap('Calculation Definitions', inspectDetail.extracted.calculations, dn, dv, kv, st)}
                          {renderExtractedMap('Date & Time Semantics', inspectDetail.extracted.date_semantics, dn, dv, kv, st)}
                          {renderExtractedMap('Status & Category Meanings', inspectDetail.extracted.status_meanings, dn, dv, kv, st)}
                          {renderExtractedMap('Units & Currency Definitions', inspectDetail.extracted.units_currency, dn, dv, kv, st)}
                          {renderExtractedList('Documented Business Rules', inspectDetail.extracted.business_rules, dn, dv, kv, st)}
                          {renderExtractedList('Data-Quality Notes', inspectDetail.extracted.data_quality_notes, dn, dv, kv, st)}
                        </div>
                      );
                    })()}
                  </section>
                </>
              ) : null}
            </div>
          ) : (
            <div className="space-y-5">
              {knowledgeLoading && !knowledge ? (
                <Loading label="Loading datasource knowledge…" />
              ) : (
                <>
                  {/* Summary & Status Banner */}
                  <div className="rounded-xl border border-[#D4CCBC] bg-[#FCF9F4] p-4 dark:border-[#2C3038] dark:bg-[#141619]">
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <div>
                        <div className="flex flex-wrap items-center gap-2">
                          <span className="text-xs font-bold text-[#14213D] dark:text-[#FAF7F2]">
                            Knowledge Status
                          </span>
                          <Badge
                            tone={
                              knowledge?.summary.has_active_knowledge && knowledge?.summary.stale
                                ? 'warn'
                                : knowledge?.summary.has_active_knowledge
                                  ? 'good'
                                  : 'neutral'
                            }
                          >
                            {knowledge?.summary.has_active_knowledge && knowledge?.summary.stale
                              ? 'Revalidation Required'
                              : knowledge?.summary.has_active_knowledge
                                ? `Active · Version ${knowledge.summary.knowledge_version}`
                                : 'Optional (standard Atlas pipeline)'}
                          </Badge>
                          {(knowledge?.summary.conflict_count ?? 0) > 0 && (
                            <Badge tone="danger">
                              <ShieldAlert size={11} /> {knowledge?.summary.conflict_count} conflict(s)
                            </Badge>
                          )}
                        </div>
                        <p className="mt-1 text-[11px] text-[#3E4A63] dark:text-[#C5C9D0]">
                          Documentation is optional and isolated to <strong>{db.database}</strong>.
                          {knowledge?.summary.has_active_knowledge && knowledge.summary.counts
                            ? ` Active items: ${knowledge.summary.counts.tables} tables, ${knowledge.summary.counts.columns} columns, ${knowledge.summary.counts.relationships} relationships, ${knowledge.summary.counts.calculations + knowledge.summary.counts.business_terms} definitions.`
                            : ' Without validated documentation, Atlas runs its standard schema-only pipeline with zero overhead.'}
                        </p>
                      </div>
                      <Button variant="ghost" className="!px-2.5 !py-1 !text-xs" onClick={() => void loadKnowledge()}>
                        <RefreshCw size={12} /> Refresh
                      </Button>
                    </div>
                  </div>

                  {/* Inline Upload / Action Feedback */}
                  {uploadAlert && (
                    <div
                      className={`flex items-start justify-between gap-2 rounded-xl border px-3.5 py-2.5 text-xs ${
                        uploadAlert.tone === 'error'
                          ? 'border-[#F1C5C5] bg-[#FDEEEE] text-[#943939] dark:border-[#D97777]/35 dark:bg-[#D97777]/10 dark:text-[#D97777]'
                          : uploadAlert.tone === 'warn'
                            ? 'border-[#EAD5A7] bg-[#FDF6E7] text-[#8E6420] dark:border-[#D6A85C]/35 dark:bg-[#D6A85C]/10 dark:text-[#D6A85C]'
                            : 'border-[#B6C6F2] bg-[#E6F6EF] text-[#127250] dark:border-[#55B88A]/35 dark:bg-[#55B88A]/10 dark:text-[#55B88A]'
                      }`}
                    >
                      <div className="flex items-start gap-2">
                        {uploadAlert.tone === 'success' ? (
                          <AnimatedCheckmark size={16} className="mt-0.5" />
                        ) : (
                          <AlertTriangle size={15} className="mt-0.5 shrink-0" />
                        )}
                        <span>{uploadAlert.message}</span>
                      </div>
                      <button type="button" onClick={() => setUploadAlert(null)} aria-label="Dismiss message">
                        <X size={14} />
                      </button>
                    </div>
                  )}

                  {/* Upload Area — PDF and DOCX ONLY */}
                  <input
                    ref={fileInputRef}
                    type="file"
                    accept=".pdf,.docx,application/pdf,application/vnd.openxmlformats-officedocument.wordprocessingml.document"
                    multiple
                    className="sr-only"
                    onChange={e => void handleUploadDocuments(e.target.files)}
                  />
                  <input
                    ref={replaceInputRef}
                    type="file"
                    accept=".pdf,.docx,application/pdf,application/vnd.openxmlformats-officedocument.wordprocessingml.document"
                    className="sr-only"
                    onChange={e => void handleReplaceDocument(e.target.files)}
                  />
                  <button
                    type="button"
                    disabled={Boolean(uploadingPhase)}
                    onClick={() => fileInputRef.current?.click()}
                    onDragOver={e => e.preventDefault()}
                    onDrop={e => {
                      e.preventDefault();
                      if (e.dataTransfer.files) void handleUploadDocuments(e.dataTransfer.files);
                    }}
                    className="flex w-full flex-col items-center rounded-xl border-2 border-dashed border-[#B8AF9D] bg-[#FCF9F4] px-5 py-6 text-center transition-colors hover:border-[#14213D] hover:bg-[#D9E2FF]/40 disabled:opacity-60 dark:border-[#3C424D] dark:bg-[#141619] dark:hover:border-[#EEC067]"
                  >
                    <div className="mb-2 flex h-10 w-10 items-center justify-center rounded-xl border border-[#B6C6F2] bg-[#D9E2FF] text-[#14213D] dark:border-[#EEC067]/35 dark:bg-[#EEC067]/15 dark:text-[#EEC067]">
                      {uploadingPhase ? <LoaderCircle size={19} className="animate-spin" /> : <CloudUpload size={19} />}
                    </div>
                    <div className="text-xs font-bold text-[#14213D] dark:text-[#FAF7F2]">
                      {uploadingPhase || 'Upload database documentation (drag & drop or browse)'}
                    </div>
                    <p className="mt-1 text-[11px] text-[#3E4A63] dark:text-[#C5C9D0]">
                      Supported formats: PDF and DOCX · Maximum file size: 20 MB
                    </p>
                    <span className="btn-ghost mt-3 !py-1 !text-xs">
                      <Upload size={13} /> Upload PDF or DOCX
                    </span>
                  </button>

                  {/* Inline Confirmation Bar (avoids blocked native window.confirm dialogs) */}
                  {pendingConfirmAction && (
                    <div className="rounded-xl border border-[#EAD5A7] bg-[#FDF6E7] p-3.5 text-xs text-[#8E6420] dark:border-[#D6A85C]/35 dark:bg-[#D6A85C]/10 dark:text-[#D6A85C]">
                      <p className="font-semibold">
                        {pendingConfirmAction.action === 'remove_source'
                          ? `Remove uploaded source file "${pendingConfirmAction.doc.original_filename}"?`
                          : `Delete learned knowledge from "${pendingConfirmAction.doc.original_filename}"?`}
                      </p>
                      <p className="mt-1 text-[11px]">
                        {pendingConfirmAction.action === 'remove_source'
                          ? 'The encrypted source file will be permanently deleted from storage, while its last successfully processed learned knowledge remains active.'
                          : 'Learned definitions from this document will be removed and active knowledge will be recomputed from any remaining valid documents.'}
                      </p>
                      <div className="mt-2.5 flex items-center gap-2">
                        <Button
                          type="button"
                          className="!px-3 !py-1 !text-xs"
                          busy={busyAction?.docId === pendingConfirmAction.doc.id}
                          onClick={() =>
                            void (pendingConfirmAction.action === 'remove_source'
                              ? executeRemoveSource(pendingConfirmAction.doc)
                              : executeDeleteLearned(pendingConfirmAction.doc))
                          }
                        >
                          {pendingConfirmAction.action === 'remove_source'
                            ? 'Confirm Remove File'
                            : 'Confirm Delete Knowledge'}
                        </Button>
                        <Button
                          type="button"
                          variant="ghost"
                          className="!px-3 !py-1 !text-xs"
                          onClick={() => setPendingConfirmAction(null)}
                        >
                          Cancel
                        </Button>
                      </div>
                    </div>
                  )}

                  {/* Conflicts Alert */}
                  {(knowledge?.conflicts?.length ?? 0) > 0 && (
                    <div className="rounded-xl border border-[#F1C5C5] bg-[#FDEEEE] p-3.5 text-xs text-[#943939] dark:border-[#D97777]/35 dark:bg-[#D97777]/10 dark:text-[#D97777]">
                      <div className="flex items-center gap-1.5 font-bold">
                        <AlertTriangle size={14} /> Conflicting definitions detected across documents
                      </div>
                      <ul className="mt-2 space-y-1.5 text-[11px]">
                        {knowledge?.conflicts.slice(0, 6).map((c, idx) => (
                          <li key={idx}>
                            <strong>{c.kind} ({c.key}):</strong> &ldquo;{c.existing.definition}&rdquo; ({c.existing.provenance?.filename}) vs &ldquo;{c.conflicting.definition}&rdquo; ({c.conflicting.provenance?.filename})
                          </li>
                        ))}
                      </ul>
                    </div>
                  )}

                  {/* Accepted Uploaded Source Documents */}
                  <div className="space-y-2.5">
                    <h3 className="text-xs font-bold uppercase tracking-wider text-[#3E4A63] dark:text-[#C5C9D0]">
                      Uploaded Documents ({uploadedSourceDocs.length})
                    </h3>
                    {uploadedSourceDocs.length === 0 ? (
                      <p className="rounded-xl border border-[#D4CCBC] px-4 py-5 text-center text-xs text-[#3E4A63] dark:border-[#2C3038] dark:text-[#C5C9D0]">
                        No active source files uploaded for this datasource.
                      </p>
                    ) : (
                      uploadedSourceDocs.map(doc => (
                        <CollapsibleDeleteItem key={doc.id} collapsing={docDelete.isCollapsing(doc.id)}>
                          <div
                            className="rounded-xl border border-[#D4CCBC] bg-white p-3.5 dark:border-[#2C3038] dark:bg-[#141619]"
                          >
                          <div className="flex flex-wrap items-start justify-between gap-2">
                            <div className="flex min-w-0 items-start gap-2.5">
                              <FileText size={16} className="mt-0.5 shrink-0 text-[#14213D] dark:text-[#EEC067]" />
                              <div className="min-w-0">
                                <div className="flex flex-wrap items-center gap-1.5">
                                  <span className="truncate text-xs font-bold text-[#14213D] dark:text-[#FAF7F2]">
                                    {doc.original_filename}
                                  </span>
                                  <Badge tone={statusTone(doc.match_status)}>
                                    {formatDocStatus(doc.match_status)}
                                  </Badge>
                                  <Badge tone={statusTone(doc.source_status || 'stored')}>
                                    Source: Stored
                                  </Badge>
                                  <Badge tone={statusTone(doc.knowledge_status || 'none')}>
                                    Knowledge: {formatKnowledgeStatus(doc)}
                                  </Badge>
                                </div>
                                <p className="mt-1 text-[11px] text-[#3E4A63] dark:text-[#C5C9D0]">
                                  {doc.file_format || doc.file_ext.toUpperCase()} · {(doc.file_size / 1024).toFixed(1)} KB · Doc v{doc.version_number}
                                  {doc.last_processed_at ? ` · Processed ${new Date(doc.last_processed_at).toLocaleString()}` : ''}
                                </p>
                                {doc.awaiting_confirmation && (
                                  <p className="mt-1 text-[11px] text-[#A97928] dark:text-[#D6A85C]">
                                    {doc.match_report?.reason || 'Partial match requires confirmation before activation.'}
                                  </p>
                                )}
                              </div>
                            </div>

                            <div className="flex flex-wrap items-center gap-1.5">
                              {doc.awaiting_confirmation && (
                                <>
                                  <Button
                                    type="button"
                                    className="!px-2.5 !py-1 !text-[11px]"
                                    busy={busyAction?.docId === doc.id && busyAction.kind === 'confirm'}
                                    onClick={() => void handleConfirmPartial(doc)}
                                  >
                                    Confirm &amp; Activate
                                  </Button>
                                  <Button
                                    type="button"
                                    variant="ghost"
                                    className="!px-2.5 !py-1 !text-[11px] text-[#C45151] dark:text-[#D97777]"
                                    busy={busyAction?.docId === doc.id && busyAction.kind === 'discard'}
                                    onClick={() => void handleDiscardPartial(doc)}
                                  >
                                    Discard
                                  </Button>
                                </>
                              )}
                              <Button
                                type="button"
                                variant="ghost"
                                className="!px-2.5 !py-1 !text-[11px]"
                                onClick={() => void handleInspect(doc.id)}
                              >
                                <Eye size={12} /> Inspect
                              </Button>
                              <Button
                                type="button"
                                variant="ghost"
                                className="!px-2.5 !py-1 !text-[11px]"
                                disabled={Boolean(uploadingPhase)}
                                onClick={() => {
                                  setReplaceTarget(doc);
                                  replaceInputRef.current?.click();
                                }}
                              >
                                <RefreshCw size={12} /> Replace
                              </Button>
                              <Button
                                type="button"
                                variant="ghost"
                                className="!px-2.5 !py-1 !text-[11px]"
                                disabled={Boolean(busyAction)}
                                busy={busyAction?.docId === doc.id && busyAction.kind === 'remove_source'}
                                onClick={() => setPendingConfirmAction({ doc, action: 'remove_source' })}
                              >
                                Remove file
                              </Button>
                              {doc.learned_knowledge_active && (
                                <Button
                                  type="button"
                                  variant="ghost"
                                  className="!px-2.5 !py-1 !text-[11px] text-[#C45151] dark:text-[#D97777]"
                                  disabled={Boolean(busyAction)}
                                  busy={busyAction?.docId === doc.id && busyAction.kind === 'delete_learned'}
                                  onClick={() => setPendingConfirmAction({ doc, action: 'delete_learned' })}
                                >
                                  <Trash2 size={12} /> Delete learned knowledge
                                </Button>
                              )}
                            </div>
                          </div>
                          </div>
                        </CollapsibleDeleteItem>
                      ))
                    )}
                  </div>

                  {/* Separate Section: Retained Learned Knowledge whose Source File was Removed */}
                  {retainedOnlyDocs.length > 0 && (
                    <div className="space-y-2.5">
                      <h3 className="text-xs font-bold uppercase tracking-wider text-[#3E4A63] dark:text-[#C5C9D0]">
                        Retained Learned Knowledge — Source File Removed ({retainedOnlyDocs.length})
                      </h3>
                      {retainedOnlyDocs.map(doc => (
                        <CollapsibleDeleteItem key={doc.id} collapsing={docDelete.isCollapsing(doc.id)}>
                          <div
                            className="rounded-xl border border-[#EAD5A7] bg-[#FDF6E7]/60 p-3.5 dark:border-[#D6A85C]/30 dark:bg-[#141619]"
                          >
                          <div className="flex flex-wrap items-start justify-between gap-2">
                            <div className="min-w-0">
                              <div className="flex flex-wrap items-center gap-1.5">
                                <span className="truncate text-xs font-bold text-[#14213D] dark:text-[#FAF7F2]">
                                  {doc.original_filename}
                                </span>
                                <Badge tone="warn">Source: Removed</Badge>
                                <Badge tone={statusTone(doc.knowledge_status || 'active')}>
                                  Knowledge: {formatKnowledgeStatus(doc)}
                                </Badge>
                              </div>
                              <p className="mt-1 text-[11px] text-[#3E4A63] dark:text-[#C5C9D0]">
                                Source file removed — learned knowledge retained (last valid doc v{doc.last_valid_version}).
                              </p>
                            </div>
                            <div className="flex items-center gap-1.5">
                              <Button
                                type="button"
                                variant="ghost"
                                className="!px-2.5 !py-1 !text-[11px]"
                                onClick={() => void handleInspect(doc.id)}
                              >
                                <Eye size={12} /> Inspect
                              </Button>
                              <Button
                                type="button"
                                variant="ghost"
                                className="!px-2.5 !py-1 !text-[11px] text-[#C45151] dark:text-[#D97777]"
                                disabled={Boolean(busyAction)}
                                busy={busyAction?.docId === doc.id && busyAction.kind === 'delete_learned'}
                                onClick={() => setPendingConfirmAction({ doc, action: 'delete_learned' })}
                              >
                                <Trash2 size={12} /> Delete learned knowledge
                              </Button>
                            </div>
                          </div>
                          </div>
                        </CollapsibleDeleteItem>
                      ))}
                    </div>
                  )}

                  {/* Separate Collapsible Rejection History (minimal audit metadata only — never in Uploaded Documents!) */}
                  {recentRejections.length > 0 && (
                    <div className="border-t border-[#D4CCBC] pt-3 dark:border-[#2C3038]">
                      <button
                        type="button"
                        onClick={() => setShowRejections(prev => !prev)}
                        className="inline-flex items-center gap-1.5 text-xs font-semibold text-[#3E4A63] hover:text-[#14213D] dark:text-[#C5C9D0] dark:hover:text-[#FAF7F2]"
                      >
                        <History size={13} />
                        {showRejections ? 'Hide' : 'Show'} rejection history ({recentRejections.length})
                      </button>
                      {showRejections && (
                        <div className="mt-2 space-y-1.5">
                          {recentRejections.map(rej => (
                            <div
                              key={rej.id}
                              className="rounded-lg border border-[#D4CCBC] bg-[#FCF9F4] px-3 py-2 text-[11px] dark:border-[#2C3038] dark:bg-[#141619]"
                            >
                              <div className="flex flex-wrap items-center gap-1.5">
                                <span className="font-semibold text-[#14213D] dark:text-[#FAF7F2]">{rej.filename}</span>
                                <Badge tone="danger">Rejected ({rej.match_status})</Badge>
                                <span className="text-[#6E778C]">{new Date(rej.created_at).toLocaleString()}</span>
                              </div>
                              <p className="mt-0.5 text-[#3E4A63] dark:text-[#C5C9D0]">{rej.reason}</p>
                            </div>
                          ))}
                        </div>
                      )}
                    </div>
                  )}
                </>
              )}
            </div>
          )}
        </div>
      </div>
    </div>
  );
}
