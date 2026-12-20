import { useEffect, useRef, useState } from 'react';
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
import { Badge, Button, Empty, Input, Loading, SectionHeading } from '../components/UI';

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

  async function create(e: React.FormEvent) {
    e.preventDefault();
    setSaving(true);
    try {
      const result = await api.addDatabase({
        dialect: form.dialect,
        label: form.label,
        host: form.host,
        port: form.port,
        database: form.database,
        username: form.dialect === 'mssql' && form.authMode === 'windows' ? '' : form.username,
        password: form.dialect === 'mssql' && form.authMode === 'windows' ? '' : form.password,
      });
      toast.success(
        result.warning
          ? sanitizeErrorMessage(result.warning, 'database_connection')
          : 'Database connection saved',
      );
      setForm(initialForm);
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
    if (action === 'delete' && !window.confirm('Remove this saved database connection?')) return;
    setBusyId(id);
    try {
      if (action === 'connect') await api.connectDb(id);
      if (action === 'disconnect') await api.disconnectDb(id);
      if (action === 'delete') await api.deleteDb(id);
      toast.success(
        action === 'connect'
          ? 'Database connected'
          : action === 'disconnect'
            ? 'Database disconnected'
            : 'Database removed',
      );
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
        toast.success(`Loaded ${data.sheets.length} sheet(s) from ${file.name}`);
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
    if (!window.confirm(`Remove ${name}?`)) return;
    setBusyId(name);
    try {
      await api.deleteFile(name);
      await refresh();
      onChanged();
      toast.success('File removed');
    } catch (err) {
      toast.error(sanitizeErrorMessage(err, 'upload'));
    } finally {
      setBusyId(null);
    }
  }

  return (
    <div className="space-y-8">
      <SectionHeading
        eyebrow="CONNECTIONS"
        title="Data Sources"
        description="Connect SQL databases and upload Excel or CSV workbooks. Credentials remain encrypted on your local server."
        action={
          <div className="flex items-center gap-2">
            <Button variant="ghost" onClick={() => void refresh()} title="Refresh sources">
              <RefreshCw size={15} />
              Refresh
            </Button>
            <Button onClick={() => setAddOpen(true)}>
              <Plus size={15} />
              Add Database
            </Button>
          </div>
        }
      />

      {/* Summary KPI Row */}
      <div className="grid gap-4 sm:grid-cols-3">
        {[
          {
            label: 'Saved Databases',
            value: dbs.length,
            Icon: Database,
            tint: 'border-[#B7E4D6] bg-[#E2F5EF] text-[#0D9B78] dark:border-[#55BFA3]/35 dark:bg-[#55BFA3]/15 dark:text-[#55BFA3]',
          },
          {
            label: 'Active Connections',
            value: dbs.filter(x => x.connected).length,
            Icon: Link2,
            tint: 'border-[#B7E4D6] bg-[#E6F6EF] text-[#168B61] dark:border-[#55B88A]/35 dark:bg-[#55B88A]/14 dark:text-[#55B88A]',
          },
          {
            label: 'Loaded Sheets',
            value: files.sheets.length,
            Icon: FileSpreadsheet,
            tint: 'border-[#B7E4D6] bg-[#E2F5EF] text-[#0D9B78] dark:border-[#55BFA3]/35 dark:bg-[#55BFA3]/14 dark:text-[#55BFA3]',
          },
        ].map(item => (
          <div className="card flex items-center justify-between gap-4 p-5" key={item.label}>
            <div>
              <p className="text-xs font-semibold uppercase tracking-[0.05em] text-[#687873] dark:text-[#A3AAAD]">
                {item.label}
              </p>
              <p className="mt-1.5 font-display text-2xl font-bold tabular-nums text-[#172421] dark:text-[#F2F4F5]">
                {item.value}
              </p>
            </div>
            <div className={`flex h-10 w-10 items-center justify-center rounded-xl border ${item.tint}`}>
              <item.Icon size={19} />
            </div>
          </div>
        ))}
      </div>

      {/* SQL Database Connections */}
      <section className="space-y-4">
        <div>
          <h2 className="font-display text-lg font-bold text-[#172421] dark:text-[#F2F4F5]">
            SQL Database Connections
          </h2>
          <p className="mt-0.5 text-xs text-[#687873] dark:text-[#A3AAAD]">
            Connect saved SQL databases to make their schemas and tables available in Chats and
            Schema Explorer.
          </p>
        </div>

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
              <div key={db.id} className="card flex flex-col justify-between p-5">
                <div>
                  <div className="flex items-start justify-between gap-3">
                    <div className="flex min-w-0 items-center gap-3">
                      <div className="flex h-10 w-10 shrink-0 items-center justify-center rounded-xl border border-[#B7E4D6] bg-[#E2F5EF] text-[#0D9B78] dark:border-[#55BFA3]/35 dark:bg-[#55BFA3]/15 dark:text-[#55BFA3]">
                        <Database size={18} />
                      </div>
                      <div className="min-w-0">
                        <div className="truncate font-display text-sm font-bold text-[#172421] dark:text-[#F2F4F5]">
                          {db.label}
                        </div>
                        <p className="mt-0.5 truncate text-xs text-[#687873] dark:text-[#A3AAAD]">
                          {db.database} · <span className="uppercase">{db.dialect}</span>
                          {db.host ? ` · ${db.host}:${db.port}` : ''}
                        </p>
                      </div>
                    </div>

                    <Badge tone={db.connected ? 'good' : db.supported === false ? 'warn' : 'neutral'}>
                      {db.connected ? (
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

                  <div className="mt-3 flex flex-wrap items-center justify-between gap-2 text-xs text-[#687873] dark:text-[#A3AAAD]">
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
                        className="inline-flex items-center gap-1 rounded-full border border-[#B7E4D6] bg-[#E2F5EF] px-2 py-0.5 text-[11px] font-semibold text-[#0D9B78] hover:bg-[#D1EFE5] dark:border-[#55BFA3]/35 dark:bg-[#55BFA3]/15 dark:text-[#55BFA3]"
                      >
                        <BookOpen size={11} /> Docs v{db.knowledge.knowledge_version}
                      </button>
                    )}
                    {db.knowledge?.stale && (
                      <button
                        type="button"
                        onClick={() => setEditingDb({ db, tab: 'knowledge' })}
                        className="inline-flex items-center gap-1 rounded-full border border-[#EAD5A7] bg-[#FDF6E7] px-2 py-0.5 text-[11px] font-semibold text-[#A97928] dark:border-[#D6A85C]/35 dark:bg-[#D6A85C]/15 dark:text-[#D6A85C]"
                      >
                        Docs need revalidation
                      </button>
                    )}
                  </div>
                </div>

                <div className="mt-4 flex items-center justify-between gap-2 border-t border-[#F1F5F3] pt-3.5 dark:border-[#292F30]">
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

                  <div className="flex items-center gap-1">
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
                    <button
                      type="button"
                      disabled={busyId === db.id || db.configured}
                      onClick={() => void handleDb(db.id, 'delete')}
                      aria-label={`Remove ${db.label}`}
                      title={db.configured ? 'Configured in server .env' : 'Remove connection'}
                      className="icon-button text-[#899791] hover:bg-[#FDEEEE] hover:text-[#C45151] disabled:opacity-35 dark:hover:bg-[#D97777]/15 dark:hover:text-[#D97777]"
                    >
                      <Trash2 size={15} />
                    </button>
                  </div>
                </div>
              </div>
            ))}
          </div>
        )}
      </section>

      {/* Spreadsheet Files */}
      <section className="space-y-4">
        <div>
          <h2 className="font-display text-lg font-bold text-[#172421] dark:text-[#F2F4F5]">
            Excel & CSV Workbooks
          </h2>
          <p className="mt-0.5 text-xs text-[#687873] dark:text-[#A3AAAD]">
            Upload spreadsheets (`.xlsx`, `.xls`, `.csv`) to analyze alongside your SQL databases.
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
            className="flex w-full flex-col items-center rounded-xl border-2 border-dashed border-[#CBD6D1] bg-[#F7F9F8] px-6 py-8 text-center transition-colors hover:border-[#0D9B78] hover:bg-[#E2F5EF]/40 disabled:opacity-60 dark:border-[#363E40] dark:bg-[#101213] dark:hover:border-[#55BFA3] dark:hover:bg-[#1B1F20]/50"
          >
            <div className="mb-3 flex h-12 w-12 items-center justify-center rounded-xl border border-[#B7E4D6] bg-[#E2F5EF] text-[#0D9B78] dark:border-[#55BFA3]/35 dark:bg-[#55BFA3]/15 dark:text-[#55BFA3]">
              {uploadBusy ? (
                <LoaderCircle size={22} className="animate-spin" />
              ) : (
                <CloudUpload size={22} />
              )}
            </div>
            <div className="text-sm font-bold text-[#172421] dark:text-[#F2F4F5]">
              {uploadBusy
                ? 'Uploading and indexing sheets…'
                : 'Click to upload or drag & drop files here'}
            </div>
            <p className="mt-1 text-xs text-[#687873] dark:text-[#A3AAAD]">
              Supports `.xlsx`, `.xls`, and `.csv` · Up to 15 MB per file
            </p>
            <span className="btn-ghost mt-4 !py-1.5 !text-xs">
              <Upload size={14} /> Choose Files
            </span>
          </button>

          {!!files.files.length && (
            <div className="mt-5 space-y-2">
              {files.files.map(file => (
                <div
                  key={file.filename}
                  className="flex items-center gap-3 rounded-xl border border-[#E1E8E5] bg-[#F7F9F8] px-4 py-3 dark:border-[#292F30] dark:bg-[#101213]"
                >
                  <div className="flex h-9 w-9 shrink-0 items-center justify-center rounded-lg border border-[#B7E4D6] bg-[#E6F6EF] text-[#168B61] dark:border-[#55B88A]/35 dark:bg-[#55B88A]/14 dark:text-[#55B88A]">
                    <FileSpreadsheet size={17} />
                  </div>
                  <div className="min-w-0 flex-1">
                    <div className="flex items-center gap-2">
                      <p className="truncate text-xs font-bold text-[#172421] dark:text-[#F2F4F5]">
                        {file.filename}
                      </p>
                      {file.supported === false && <Badge tone="warn">Disabled source</Badge>}
                    </div>
                    <p className="mt-0.5 text-[11px] tabular-nums text-[#687873] dark:text-[#A3AAAD]">
                      {(file.size / 1024).toFixed(1)} KB
                    </p>
                  </div>
                  <button
                    type="button"
                    onClick={() => void deleteFile(file.filename)}
                    className="icon-button text-[#899791] hover:bg-[#FDEEEE] hover:text-[#C45151] dark:hover:bg-[#D97777]/15 dark:hover:text-[#D97777]"
                    disabled={busyId === file.filename}
                    title="Remove file"
                    aria-label={`Remove ${file.filename}`}
                  >
                    <Trash2 size={15} />
                  </button>
                </div>
              ))}
            </div>
          )}

          {!!files.sheets.length && (
            <div className="mt-5 flex flex-wrap items-center gap-2 border-t border-[#F1F5F3] pt-4 dark:border-[#292F30]">
              <span className="mr-1 text-xs font-semibold text-[#687873] dark:text-[#C8CFD1]">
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
            if (e.target === e.currentTarget) setAddOpen(false);
          }}
        >
          <div
            role="dialog"
            aria-modal="true"
            aria-label="Connect SQL database"
            className="card w-full max-w-xl overflow-hidden shadow-float"
          >
            <div className="flex items-start justify-between border-b border-[#E1E8E5] bg-[#F7F9F8] px-6 py-4 dark:border-[#292F30] dark:bg-[#101213]">
              <div>
                <h2 className="font-display text-lg font-bold text-[#172421] dark:text-[#F2F4F5]">
                  Add Database Connection
                </h2>
                <p className="mt-0.5 text-xs text-[#687873] dark:text-[#A3AAAD]">
                  Credentials are encrypted and stored locally on your server.
                </p>
              </div>
              <button
                type="button"
                className="icon-button"
                onClick={() => setAddOpen(false)}
                aria-label="Close"
              >
                <X size={18} />
              </button>
            </div>

            <form className="max-h-[76vh] space-y-4 overflow-y-auto p-6" onSubmit={create}>
              <label className="block text-xs font-semibold text-[#3B4D48] dark:text-[#C8CFD1]">
                Database engine
                <select
                  className="field mt-1.5"
                  value={form.dialect}
                  onChange={e => {
                    const kind = dbTypes.find(v => v.id === e.target.value);
                    setForm(prev => ({
                      ...prev,
                      dialect: e.target.value,
                      port: kind?.default_port ?? 0,
                      authMode: e.target.value === 'mssql' ? 'windows' : 'sql',
                      username: '',
                      password: '',
                    }));
                  }}
                >
                  {dbTypes.map(kind => (
                    <option key={kind.id} value={kind.id}>
                      {kind.label}
                    </option>
                  ))}
                </select>
              </label>

              <Input
                label="Connection name"
                value={form.label}
                placeholder="e.g. Production Analytics DB"
                onChange={e => setForm({ ...form, label: e.target.value })}
                required
              />

              {currentType?.requires_host !== false && (
                <div className="grid grid-cols-[1fr_120px] gap-3">
                  <Input
                    label="Host"
                    value={form.host}
                    required
                    onChange={e => setForm({ ...form, host: e.target.value })}
                  />
                  <Input
                    label="Port"
                    type="number"
                    min={0}
                    max={65535}
                    required
                    value={form.port}
                    onChange={e => setForm({ ...form, port: Number(e.target.value) })}
                  />
                </div>
              )}

              <p className="text-[11px] text-[#687873] dark:text-[#A3AAAD]">
                Port 0 uses the default database port or SQL Server named-instance endpoint.
              </p>

              <Input
                label={currentType?.requires_host === false ? 'Database file path' : 'Database name'}
                required
                placeholder="Database to analyze"
                value={form.database}
                onChange={e => setForm({ ...form, database: e.target.value })}
              />

              {currentType?.requires_host === false && (
                <p className="text-[11px] text-[#687873] dark:text-[#A3AAAD]">
                  Use an existing local database file under an approved directory
                  (`ATLAS_LOCAL_DATABASE_ROOT` or `ATLAS_LOCAL_DATABASE_ROOTS` in `.env`).
                </p>
              )}

              {form.dialect === 'mssql' && (
                <label className="block text-xs font-semibold text-[#3B4D48] dark:text-[#C8CFD1]">
                  Authentication
                  <select
                    className="field mt-1.5"
                    value={form.authMode}
                    onChange={e =>
                      setForm(prev => ({
                        ...prev,
                        authMode: e.target.value as 'sql' | 'windows',
                        username: '',
                        password: '',
                      }))
                    }
                  >
                    <option value="windows">Windows Authentication</option>
                    <option value="sql">SQL Server Authentication</option>
                  </select>
                </label>
              )}

              {currentType?.requires_credentials !== false &&
                !(form.dialect === 'mssql' && form.authMode === 'windows') && (
                  <div className="grid gap-3 sm:grid-cols-2">
                    <Input
                      label="Username"
                      required
                      value={form.username}
                      onChange={e => setForm({ ...form, username: e.target.value })}
                    />
                    <Input
                      label="Password"
                      type="password"
                      autoComplete="off"
                      required
                      value={form.password}
                      onChange={e => setForm({ ...form, password: e.target.value })}
                    />
                  </div>
                )}

              {form.dialect === 'mssql' && form.authMode === 'windows' && (
                <p className="text-[11px] text-[#687873] dark:text-[#A3AAAD]">
                  Uses the Windows account running the Atlas AI backend. No SQL Server username or
                  password is needed.
                </p>
              )}

              <div className="flex justify-end gap-2.5 border-t border-[#E1E8E5] pt-4 dark:border-[#292F30]">
                <Button variant="ghost" type="button" onClick={() => setAddOpen(false)}>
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
