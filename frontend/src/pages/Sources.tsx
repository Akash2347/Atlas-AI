import { useEffect, useMemo, useRef, useState } from 'react';
import {
  ArrowRight,
  BookOpen,
  CheckCircle2,
  CloudUpload,
  Database,
  FileSpreadsheet,
  Link2,
  LoaderCircle,
  Pencil,
  Plus,
  RefreshCw,
  Server,
  Trash2,
  Unplug,
  Upload,
  X,
} from 'lucide-react';
import { toast } from 'sonner';
import type { Database as DatabaseData, DatabaseType, FilesInfo } from '../lib/api';
import { api } from '../lib/api';
import { sanitizeErrorMessage } from '../lib/errorSanitizer';
import DatabaseConfigModal from '../components/DatabaseConfigModal';
import MinimalPillSelect from '../components/MinimalPillSelect';
import { Badge, Button, CollapsibleDeleteItem, Empty, Input, Loading, SectionHeading, SuccessNotice } from '../components/UI';
import { useDeleteCollapse } from '../lib/useDeleteCollapse';
import {
  useFormValidation,
  validateHost,
  validatePassword,
  validatePort,
  validateRequired,
} from '../lib/validation';

type Props = { onChanged: () => void; refreshTrigger?: number };

const initialForm = {
  dialect: 'mssql',
  label: '',
  host: '127.0.0.1',
  port: 0,
  username: '',
  password: '',
  database: '',
  authMode: 'windows' as 'sql' | 'windows',
};

export default function Sources({ onChanged, refreshTrigger }: Props) {
  const [dbs, setDbs] = useState<DatabaseData[]>([]);
  const [dbTypes, setDbTypes] = useState<DatabaseType[]>([]);
  const [files, setFiles] = useState<FilesInfo>({ files: [], sheets: [] });
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [addOpen, setAddOpen] = useState(false);
  const [form, setForm] = useState(initialForm);
  const [uploadBusy, setUploadBusy] = useState(false);
  const [confirmedMsg, setConfirmedMsg] = useState<string | null>(null);
  const sourceDelete = useDeleteCollapse();
  const picker = useRef<HTMLInputElement>(null);
  const [busyId, setBusyId] = useState<string | null>(null);
  const [editingDb, setEditingDb] = useState<{ db: DatabaseData; tab: 'connection' | 'knowledge' } | null>(null);

  async function refresh() {
    try {
      const [databases, fileInfo, types] = await Promise.all([
        api.databases(),
        api.files(),
        api.databaseTypes(),
      ]);
      setDbs(databases);
      setFiles(fileInfo);
      setDbTypes(types);
    } catch (err) {
      toast.error(sanitizeErrorMessage(err, 'database'));
    } finally {
      setLoading(false);
    }
  }

  useEffect(() => {
    void refresh();
  }, [refreshTrigger]);

  const currentType = dbTypes.find(kind => kind.id === form.dialect);
  const needsHost = currentType?.requires_host !== false;
  const needsCreds =
    currentType?.requires_credentials !== false &&
    !(form.dialect === 'mssql' && form.authMode === 'windows');

  const validators = useMemo(
    () => ({
      label: (v: string) => validateRequired(v, 'Connection name'),
      host: (v: string) => (needsHost ? validateHost(v) : null),
      port: (v: number) => (needsHost ? validatePort(v, { min: 0, max: 65535 }) : null),
      database: (v: string) =>
        validateRequired(v, needsHost ? 'Database name' : 'Database file path'),
      username: (v: string) => (needsCreds ? validateRequired(v, 'Username') : null),
      password: (v: string) => (needsCreds ? validatePassword(v) : null),
    }),
    [needsHost, needsCreds],
  );
  const validation = useFormValidation(validators);

  function closeAddModal() {
    validation.resetValidation();
    setAddOpen(false);
  }

  async function create(e: React.FormEvent) {
    e.preventDefault();
    if (!validation.validateAll(form)) return;
    setSaving(true);
    try {
      const result = await api.addDatabase({
        dialect: form.dialect,
        label: form.label.trim(),
        host: form.host.trim(),
        port: form.port,
        database: form.database.trim(),
        username: form.dialect === 'mssql' && form.authMode === 'windows' ? '' : form.username.trim(),
        password: form.dialect === 'mssql' && form.authMode === 'windows' ? '' : form.password,
      });
      toast.success(
        result.warning
          ? sanitizeErrorMessage(result.warning, 'database_connection')
          : 'Database connection saved',
      );
      setForm(initialForm);
      validation.resetValidation();
      setAddOpen(false);
      await refresh();
      onChanged();
    } catch (err) {
      toast.error(sanitizeErrorMessage(err, 'database_connection'));
    } finally {
      setSaving(false);
    }
  }

  async function handleDb(id: string, action: 'connect' | 'disconnect' | 'delete') {
    if (action === 'delete') {
      if (sourceDelete.isDeleting(id)) return;
      if (!window.confirm('Remove this saved database connection?')) return;
      setBusyId(id);
      try {
        await sourceDelete.runDelete(
          id,
          async () => {
            await api.deleteDb(id);
          },
          () => {
            setDbs(prev => prev.filter(d => d.id !== id));
            toast.success('Database removed');
            void refresh();
            onChanged();
          },
        );
      } catch (err) {
        toast.error(sanitizeErrorMessage(err, 'database_connection'));
      } finally {
        setBusyId(null);
      }
      return;
    }
    setBusyId(id);
    try {
      if (action === 'connect') await api.connectDb(id);
      if (action === 'disconnect') await api.disconnectDb(id);
      if (action === 'connect') setConfirmedMsg('Database connected and verified.');
      toast.success(action === 'connect' ? 'Database connected' : 'Database disconnected');
      await refresh();
      onChanged();
    } catch (err) {
      toast.error(sanitizeErrorMessage(err, 'database_connection'));
    } finally {
      setBusyId(null);
    }
  }

  async function upload(fileList: FileList | null) {
    if (!fileList?.length) return;
    if (Array.from(fileList).some(file => !/\.(xlsx?|csv)$/i.test(file.name))) {
      toast.error('Choose Excel workbooks (.xlsx or .xls) or CSV files (.csv).');
      return;
    }
    setUploadBusy(true);
    try {
      for (const file of Array.from(fileList)) {
        const data = await api.upload(file);
        const msg = `Loaded ${data.sheets.length} sheet(s) from ${file.name}`;
        setConfirmedMsg(msg);
        toast.success(msg);
      }
      await refresh();
      onChanged();
    } catch (err) {
      toast.error(sanitizeErrorMessage(err, 'upload'));
    } finally {
      setUploadBusy(false);
      if (picker.current) picker.current.value = '';
    }
  }

  async function deleteFile(name: string) {
    if (sourceDelete.isDeleting(name)) return;
    if (!window.confirm(`Remove ${name}?`)) return;
    setBusyId(name);
    try {
      await sourceDelete.runDelete(
        name,
        async () => {
          await api.deleteFile(name);
        },
        () => {
          toast.success('File removed');
          void refresh();
          onChanged();
        },
      );
    } catch (err) {
      toast.error(sanitizeErrorMessage(err, 'upload'));
    } finally {
      setBusyId(null);
    }
  }

  return (
    <div className="space-y-8">
      <SectionHeading
        title="Data sources"
        description="Connect SQL databases and upload Excel or CSV workbooks. Credentials remain encrypted on your local server."
        action={
          <div className="flex items-center gap-2">
            <Button variant="ghost" onClick={() => void refresh()} title="Refresh sources">
              <RefreshCw size={15} strokeWidth={1.5} />
              Refresh
            </Button>
            <Button onClick={() => setAddOpen(true)}>
              <Plus size={15} strokeWidth={2} />
              Add database
            </Button>
          </div>
        }
      />

      {/* Compact Summary Strip */}
      <div className="grid gap-4 sm:grid-cols-3">
        {[
          { label: 'Saved databases', value: dbs.length },
          { label: 'Active connections', value: dbs.filter(x => x.connected).length },
          { label: 'Loaded sheets', value: files.sheets.length },
        ].map(item => (
          <div className="card px-5 py-4" key={item.label}>
            <p className="text-xs font-medium text-[#3E4A63] dark:text-[#C5C9D0]">
              {item.label}
            </p>
            <p className="mt-2 font-display text-2xl font-semibold leading-none tracking-[-0.02em] tabular-nums text-[#14213D] dark:text-[#FAF7F2]">
              {item.value}
            </p>
          </div>
        ))}
      </div>

      {/* SQL Database Connections */}
      <section className="space-y-4">
        <div>
          <h2 className="font-display text-base font-semibold text-[#14213D] dark:text-[#FAF7F2]">
            SQL database connections
          </h2>
          <p className="mt-0.5 text-xs text-[#3E4A63] dark:text-[#C5C9D0]">
            Connect saved SQL databases to make their schemas and tables available in Chats and
            Schema explorer.
          </p>
        </div>

        {confirmedMsg && <SuccessNotice message={confirmedMsg} />}
      {loading ? (
          <Loading label="Loading connections…" />
        ) : dbs.length === 0 ? (
          <Empty
            title="No SQL databases configured"
            description="Add a PostgreSQL, MySQL, SQLite, or Microsoft SQL Server connection to query live tables safely."
            icon={<Server size={22} />}
            action={
              <Button onClick={() => setAddOpen(true)}>
                <Plus size={15} /> Connect Database
              </Button>
            }
          />
        ) : (
          <div className="grid gap-4 md:grid-cols-2">
            {dbs.map(db => (
              <CollapsibleDeleteItem key={db.id} collapsing={sourceDelete.isCollapsing(db.id)}>
                <div className="card flex h-full flex-col justify-between p-5">
                <div>
                  <div className="flex items-start justify-between gap-3">
                    <div className="flex min-w-0 items-center gap-3">
                      <div className="flex h-9 w-9 shrink-0 items-center justify-center rounded-lg border border-[#D4CCBC] bg-[#FCF9F4] text-[#3E4A63] dark:border-[#2C3038] dark:bg-[#141619] dark:text-[#C5C9D0]">
                        <Database size={16} strokeWidth={1.5} />
                      </div>
                      <div className="min-w-0">
                        <div className="truncate font-display text-sm font-semibold text-[#14213D] dark:text-[#FAF7F2]">
                          {db.label}
                        </div>
                        <p className="mt-0.5 truncate font-mono text-[11px] text-[#3E4A63] dark:text-[#C5C9D0]">
                          {db.database} · {db.dialect}
                          {db.host ? ` · ${db.host}:${db.port}` : ''}
                        </p>
                      </div>
                    </div>

                    <Badge
                      tone={
                        db.access_revoked
                          ? 'danger'
                          : db.connected
                            ? 'good'
                            : db.supported === false
                              ? 'warn'
                              : 'neutral'
                      }
                    >
                      {db.access_revoked ? (
                        'Access revoked'
                      ) : db.connected ? (
                        <>
                          <span className="h-1.5 w-1.5 rounded-full bg-[#168B61] dark:bg-[#55B88A]" />
                          Connected
                        </>
                      ) : db.supported === false ? (
                        'Disabled source'
                      ) : (
                        'Saved'
                      )}
                    </Badge>
                  </div>

                  <div className="mt-3 flex flex-wrap items-center justify-between gap-2 text-xs text-[#3E4A63] dark:text-[#C5C9D0]">
                    <span className="truncate">
                      {db.dialect === 'mssql' && !db.username
                        ? 'Authentication: Windows Integrated'
                        : db.username
                          ? `User: ${db.username}`
                          : 'Local file source'}
                    </span>
                    {db.knowledge?.has_active_knowledge && (
                      <button
                        type="button"
                        onClick={() => setEditingDb({ db, tab: 'knowledge' })}
                        className="inline-flex items-center gap-1 rounded-full border border-[#B6C6F2] bg-[#D9E2FF] px-2 py-0.5 text-[11px] font-semibold text-[#14213D] hover:bg-[#C7D4FA] dark:border-[#EEC067]/35 dark:bg-[#EEC067]/15 dark:text-[#EEC067]"
                      >
                        <BookOpen size={11} /> Docs v{db.knowledge.knowledge_version}
                      </button>
                    )}
                    {db.knowledge?.has_active_knowledge && db.knowledge?.stale && (
                      <button
                        type="button"
                        onClick={() => setEditingDb({ db, tab: 'knowledge' })}
                        className="inline-flex items-center gap-1 rounded-full border border-[#E5C98B] bg-[#F7E6C4] px-2 py-0.5 text-[11px] font-semibold text-[#7B5902] dark:border-[#6B5014] dark:bg-[#3B2B08] dark:text-[#EEC067]"
                      >
                        Docs need revalidation
                      </button>
                    )}
                  </div>
                </div>

                <div className="mt-4 flex items-center justify-between gap-2 border-t border-[#F6F2EA] pt-3.5 dark:border-[#2C3038]">
                  {db.access_revoked ? (
                    <span className="text-xs font-medium text-[#BA1A1A] dark:text-[#FFB4AB]">
                      Access revoked by administrator
                    </span>
                  ) : (
                    <Button
                      className="!px-3.5 !py-1.5 !text-xs"
                      disabled={db.supported === false && !db.connected}
                      busy={busyId === db.id}
                      onClick={() => void handleDb(db.id, db.connected ? 'disconnect' : 'connect')}
                      variant={db.connected ? 'ghost' : 'primary'}
                    >
                      {db.connected ? (
                        <>
                          <Unplug size={13} /> Disconnect
                        </>
                      ) : (
                        <>
                          <Link2 size={13} /> Connect
                        </>
                      )}
                    </Button>
                  )}

                  <div className="flex items-center gap-1">
                    {!db.access_revoked && (
                      <Button
                        type="button"
                        variant="ghost"
                        className="!px-2.5 !py-1.5 !text-xs"
                        disabled={busyId === db.id || db.configured}
                        onClick={() => setEditingDb({ db, tab: 'connection' })}
                        title={db.configured ? 'Configured in server .env' : 'Edit connection & database knowledge'}
                      >
                        <Pencil size={13} /> Edit
                      </Button>
                    )}
                    <button
                      type="button"
                      disabled={busyId === db.id || db.configured}
                      onClick={() => void handleDb(db.id, 'delete')}
                      aria-label={`Remove ${db.label}`}
                      title={db.configured ? 'Configured in server .env' : 'Remove connection'}
                      className="icon-button text-[#6E778C] hover:bg-[#FDEEEE] hover:text-[#C45151] disabled:opacity-35 dark:hover:bg-[#D97777]/15 dark:hover:text-[#D97777]"
                    >
                      <Trash2 size={15} />
                    </button>
                  </div>
                </div>
              </div>
              </CollapsibleDeleteItem>
            ))}
          </div>
        )}
      </section>

      {/* Spreadsheet Files */}
      <section className="space-y-4">
        <div>
          <h2 className="font-display text-base font-semibold text-[#14213D] dark:text-[#FAF7F2]">
            Excel and CSV workbooks
          </h2>
          <p className="mt-0.5 text-xs text-[#3E4A63] dark:text-[#C5C9D0]">
            Upload spreadsheets (.xlsx, .xls, .csv) to analyze alongside your SQL databases.
          </p>
        </div>

        <div className="card p-5">
          <input
            ref={picker}
            type="file"
            accept=".xlsx,.xls,.csv"
            multiple
            onChange={e => void upload(e.target.files)}
            className="sr-only"
            id="source-file-picker"
          />
          <button
            type="button"
            onClick={() => picker.current?.click()}
            disabled={uploadBusy}
            onDragOver={e => e.preventDefault()}
            onDrop={e => {
              e.preventDefault();
              if (e.dataTransfer.files) void upload(e.dataTransfer.files);
            }}
            className="flex w-full flex-col items-center rounded-lg border border-dashed border-[#B8AF9D] bg-[#FCF9F4] px-6 py-7 text-center transition-colors duration-150 hover:border-[#14213D] hover:bg-[#D9E2FF]/40 disabled:opacity-60 dark:border-[#2C3038] dark:bg-[#141619] dark:hover:border-[#EEC067] dark:hover:bg-[#24272D]/50"
          >
            <div className="mb-3 flex h-10 w-10 items-center justify-center rounded-lg border border-[#D4CCBC] bg-white text-[#3E4A63] dark:border-[#2C3038] dark:bg-[#1C1E22] dark:text-[#C5C9D0]">
              {uploadBusy ? (
                <LoaderCircle size={18} strokeWidth={1.5} className="animate-spin text-[#14213D] dark:text-[#EEC067]" />
              ) : (
                <CloudUpload size={18} strokeWidth={1.5} />
              )}
            </div>
            <div className="text-[13px] font-semibold text-[#14213D] dark:text-[#FAF7F2]">
              {uploadBusy
                ? 'Uploading and indexing sheets…'
                : 'Click to upload or drag and drop files here'}
            </div>
            <p className="mt-1 text-xs text-[#3E4A63] dark:text-[#C5C9D0]">
              Supports .xlsx, .xls, and .csv · Up to 15 MB per file
            </p>
            <span className="btn-ghost mt-4 !py-1.5 !text-xs">
              <Upload size={14} strokeWidth={1.5} /> Choose files
            </span>
          </button>

          {!!files.files.length && (
            <div className="mt-5 space-y-2">
              {files.files.map(file => (
                <CollapsibleDeleteItem key={file.filename} collapsing={sourceDelete.isCollapsing(file.filename)}>
                  <div
                    className="flex items-center gap-3 rounded-xl border border-[#D4CCBC] bg-[#FCF9F4] px-4 py-3 dark:border-[#2C3038] dark:bg-[#141619]"
                  >
                  <div className="flex h-9 w-9 shrink-0 items-center justify-center rounded-lg border border-[#B6C6F2] bg-[#E6F6EF] text-[#168B61] dark:border-[#55B88A]/35 dark:bg-[#55B88A]/14 dark:text-[#55B88A]">
                    <FileSpreadsheet size={17} />
                  </div>
                  <div className="min-w-0 flex-1">
                    <div className="flex items-center gap-2">
                      <p className="truncate text-xs font-bold text-[#14213D] dark:text-[#FAF7F2]">
                        {file.filename}
                      </p>
                      {file.access_revoked && <Badge tone="danger">Access revoked</Badge>}
                      {file.supported === false && <Badge tone="warn">Disabled source</Badge>}
                    </div>
                    <p className="mt-0.5 text-[11px] tabular-nums text-[#3E4A63] dark:text-[#C5C9D0]">
                      {(file.size / 1024).toFixed(1)} KB
                    </p>
                  </div>
                  <button
                    type="button"
                    onClick={() => void deleteFile(file.filename)}
                    className="icon-button text-[#6E778C] hover:bg-[#FDEEEE] hover:text-[#C45151] dark:hover:bg-[#D97777]/15 dark:hover:text-[#D97777]"
                    disabled={busyId === file.filename}
                    title="Remove file"
                    aria-label={`Remove ${file.filename}`}
                  >
                    <Trash2 size={15} />
                  </button>
                </div>
                </CollapsibleDeleteItem>
              ))}
            </div>
          )}

          {!!files.sheets.length && (
            <div className="mt-5 flex flex-wrap items-center gap-2 border-t border-[#F6F2EA] pt-4 dark:border-[#2C3038]">
              <span className="mr-1 text-xs font-semibold text-[#3E4A63] dark:text-[#C5C9D0]">
                Loaded sheets:
              </span>
              {files.sheets.map(sheet => (
                <Badge key={sheet} tone="good">
                  <CheckCircle2 size={12} />
                  {sheet}
                </Badge>
              ))}
            </div>
          )}
        </div>
      </section>

      {/* Add Database Modal */}
      {addOpen && (
        <div
          className="fixed inset-0 z-[70] flex items-center justify-center bg-black/55 px-4 backdrop-blur-[2px]"
          onMouseDown={e => {
            if (e.target === e.currentTarget) closeAddModal();
          }}
        >
          <div
            role="dialog"
            aria-modal="true"
            aria-label="Connect SQL database"
            className="card w-full max-w-xl overflow-hidden shadow-float"
          >
            <div className="flex items-start justify-between border-b border-[#D4CCBC] bg-[#FCF9F4] px-6 py-4 dark:border-[#2C3038] dark:bg-[#141619]">
              <div>
                <h2 className="font-display text-base font-semibold text-[#14213D] dark:text-[#FAF7F2]">
                  Add database connection
                </h2>
                <p className="mt-0.5 text-xs text-[#3E4A63] dark:text-[#C5C9D0]">
                  Credentials are encrypted and stored locally on your server.
                </p>
              </div>
              <button
                type="button"
                className="icon-button"
                onClick={closeAddModal}
                aria-label="Close"
              >
                <X size={16} strokeWidth={1.5} />
              </button>
            </div>

            <form className="max-h-[76vh] space-y-4 overflow-y-auto p-6" onSubmit={create} noValidate>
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
                      port: kind?.default_port ?? 0,
                      authMode: nextDialect === 'mssql' ? 'windows' : 'sql',
                      username: '',
                      password: '',
                    }));
                    validation.resetValidation();
                  }}
                  options={dbTypes.map(kind => ({
                    value: kind.id,
                    label: kind.label,
                  }))}
                />
              </div>

              <Input
                label="Connection name"
                value={form.label}
                error={validation.errors.label}
                placeholder="e.g. Production Analytics DB"
                onChange={e => {
                  const next = { ...form, label: e.target.value };
                  setForm(next);
                  validation.onChangeField('label', next);
                }}
                onBlur={() => validation.onBlurField('label', form)}
                required
              />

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

              <p className="text-[11px] text-[#3E4A63] dark:text-[#C5C9D0]">
                Port 0 uses the default database port or SQL Server named-instance endpoint.
              </p>

              <Input
                label={currentType?.requires_host === false ? 'Database file path' : 'Database name'}
                required
                placeholder="Database to analyze"
                value={form.database}
                error={validation.errors.database}
                onChange={e => {
                  const next = { ...form, database: e.target.value };
                  setForm(next);
                  validation.onChangeField('database', next);
                }}
                onBlur={() => validation.onBlurField('database', form)}
              />

              {currentType?.requires_host === false && (
                <p className="text-[11px] text-[#3E4A63] dark:text-[#C5C9D0]">
                  Use an existing local database file under an approved directory
                  (`ATLAS_LOCAL_DATABASE_ROOT` or `ATLAS_LOCAL_DATABASE_ROOTS` in `.env`).
                </p>
              )}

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
                        username: '',
                        password: '',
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
                      label="Password"
                      type="password"
                      autoComplete="off"
                      required
                      value={form.password}
                      error={validation.errors.password}
                      onChange={e => {
                        const next = { ...form, password: e.target.value };
                        setForm(next);
                        validation.onChangeField('password', next);
                      }}
                      onBlur={() => validation.onBlurField('password', form)}
                    />
                  </div>
                )}

              {form.dialect === 'mssql' && form.authMode === 'windows' && (
                <p className="text-[11px] text-[#3E4A63] dark:text-[#C5C9D0]">
                  Uses the Windows account running the Atlas backend. No SQL Server username or
                  password is needed.
                </p>
              )}

              <div className="flex justify-end gap-2.5 border-t border-[#D4CCBC] pt-4 dark:border-[#2C3038]">
                <Button variant="ghost" type="button" onClick={closeAddModal}>
                  Cancel
                </Button>
                <Button type="submit" busy={saving}>
                  Save & Connect <ArrowRight size={14} />
                </Button>
              </div>
            </form>
          </div>
        </div>
      )}
      {/* Edit Connection & Database Knowledge Modal */}
      {editingDb && (
        <DatabaseConfigModal
          db={editingDb.db}
          dbTypes={dbTypes}
          initialTab={editingDb.tab}
          onClose={() => setEditingDb(null)}
          onSaved={() => {
            void refresh();
            onChanged();
          }}
        />
      )}
    </div>
  );
}
