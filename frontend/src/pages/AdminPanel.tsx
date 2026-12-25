import { useCallback, useEffect, useState } from 'react';
import {
  ArrowLeft,
  ChevronLeft,
  ChevronRight,
  Database,
  FileSpreadsheet,
  History,
  Plus,
  Search,
  ShieldCheck,
  User as UserIcon,
  Users,
} from 'lucide-react';
import { toast } from 'sonner';
import {
  api,
  type AdminAuditLogItem,
  type AdminEmployeeProfile,
  type AdminEmployeeResource,
  type AdminEmployeeSearchItem,
  type AdminUsageActivityItem,
} from '../lib/api';
import { sanitizeErrorMessage } from '../lib/errorSanitizer';
import { cn, initials } from '../lib/utils';
import { Badge, Button, Empty, ErrorNotice, Loading, SegmentedTabs } from '../components/UI';
import MinimalPillSelect from '../components/MinimalPillSelect';
import PermissionModal from '../components/admin/PermissionModal';
import RevokeModal from '../components/admin/RevokeModal';

type AdminTab = 'databases' | 'access' | 'usage' | 'profile' | 'audit';
type ResourceTypeFilter = 'all' | 'databases' | 'files';
type AccessFilter = 'all' | 'granted' | 'revoked';

const VALID_TABS: ReadonlySet<string> = new Set(['databases', 'access', 'usage', 'profile', 'audit']);
const VALID_TYPE_FILTERS: ReadonlySet<string> = new Set(['all', 'databases', 'files']);
const VALID_ACCESS_FILTERS: ReadonlySet<string> = new Set(['all', 'granted', 'revoked']);
const PRESENCE_POLL_INTERVAL_MS = 10000;

export type AdminRouteState = {
  selectedUserId: number | null;
  searchQuery: string;
  searchPage: number;
  activeTab: AdminTab;
  resourceTypeFilter: ResourceTypeFilter;
  accessFilter: AccessFilter;
  resourceSearch: string;
  usageResourceFilter: string;
  usagePage: number;
  auditPage: number;
};

export function parseAdminRoute(pathname: string, search: string): AdminRouteState {
  const params = new URLSearchParams(search || '');
  const match = (pathname || '').match(/^\/admin\/employees\/(\d+)\/?$/);
  const selectedUserId = match ? Number(match[1]) : null;
  const rawTab = params.get('tab') || 'databases';
  const rawType = params.get('type') || 'all';
  const rawAccess = params.get('access') || 'all';
  const positiveInt = (val: string | null) => {
    const n = Number(val);
    return Number.isInteger(n) && n >= 1 ? n : 1;
  };
  return {
    selectedUserId: selectedUserId && Number.isInteger(selectedUserId) && selectedUserId > 0 ? selectedUserId : null,
    searchQuery: params.get('q') || '',
    searchPage: positiveInt(params.get('page')),
    activeTab: (VALID_TABS.has(rawTab) ? rawTab : 'databases') as AdminTab,
    resourceTypeFilter: (VALID_TYPE_FILTERS.has(rawType) ? rawType : 'all') as ResourceTypeFilter,
    accessFilter: (VALID_ACCESS_FILTERS.has(rawAccess) ? rawAccess : 'all') as AccessFilter,
    resourceSearch: params.get('rq') || '',
    usageResourceFilter: params.get('urt') || 'all',
    usagePage: positiveInt(params.get('upage')),
    auditPage: positiveInt(params.get('apage')),
  };
}

export function buildAdminUrl(state: AdminRouteState): string {
  const params = new URLSearchParams();
  if (state.selectedUserId !== null) {
    if (state.activeTab !== 'databases') params.set('tab', state.activeTab);
    if (state.resourceTypeFilter !== 'all') params.set('type', state.resourceTypeFilter);
    if (state.accessFilter !== 'all') params.set('access', state.accessFilter);
    if (state.resourceSearch.trim()) params.set('rq', state.resourceSearch);
    if (state.usageResourceFilter !== 'all') params.set('urt', state.usageResourceFilter);
    if (state.usagePage > 1) params.set('upage', String(state.usagePage));
    if (state.auditPage > 1) params.set('apage', String(state.auditPage));
    const qs = params.toString();
    return `/admin/employees/${state.selectedUserId}${qs ? `?${qs}` : ''}`;
  }
  if (state.searchQuery.trim()) params.set('q', state.searchQuery);
  if (state.searchPage > 1) params.set('page', String(state.searchPage));
  const qs = params.toString();
  return `/admin${qs ? `?${qs}` : ''}`;
}

function formatTimestamp(iso: string | null | undefined): string {
  if (!iso) return '—';
  const parsed = new Date(iso);
  if (Number.isNaN(parsed.getTime())) return iso;
  return parsed.toISOString().replace('T', ' ').slice(0, 16) + ' UTC';
}

export default function AdminPanel() {
  const initialRoute =
    typeof window !== 'undefined'
      ? parseAdminRoute(window.location.pathname, window.location.search)
      : parseAdminRoute('/admin', '');

  // View 1: Employee search state
  const [searchQuery, setSearchQuery] = useState(initialRoute.searchQuery);
  const [searchPage, setSearchPage] = useState(initialRoute.searchPage);
  const [employees, setEmployees] = useState<AdminEmployeeSearchItem[]>([]);
  const [employeesTotal, setEmployeesTotal] = useState(0);
  const [employeesTotalPages, setEmployeesTotalPages] = useState(1);
  const [employeesLoading, setEmployeesLoading] = useState(true);
  const [employeesError, setEmployeesError] = useState<string | null>(null);

  // View 2: Selected employee state
  const [selectedUserId, setSelectedUserId] = useState<number | null>(initialRoute.selectedUserId);
  const [employee, setEmployee] = useState<AdminEmployeeProfile | null>(null);
  const [employeeLoading, setEmployeeLoading] = useState(false);
  const [employeeError, setEmployeeError] = useState<string | null>(null);
  const [activeTab, setActiveTab] = useState<AdminTab>(initialRoute.activeTab);

  // Resources state (Databases & Files + Access Management)
  const [resources, setResources] = useState<AdminEmployeeResource[]>([]);
  const [allResources, setAllResources] = useState<AdminEmployeeResource[]>([]);
  const [resourcesLoading, setResourcesLoading] = useState(false);
  const [resourcesError, setResourcesError] = useState<string | null>(null);
  const [resourceTypeFilter, setResourceTypeFilter] = useState<ResourceTypeFilter>(initialRoute.resourceTypeFilter);
  const [accessFilter, setAccessFilter] = useState<AccessFilter>(initialRoute.accessFilter);
  const [resourceSearch, setResourceSearch] = useState(initialRoute.resourceSearch);

  // Usage activity state
  const [usageItems, setUsageItems] = useState<AdminUsageActivityItem[]>([]);
  const [usageLoading, setUsageLoading] = useState(false);
  const [usageError, setUsageError] = useState<string | null>(null);
  const [usagePage, setUsagePage] = useState(initialRoute.usagePage);
  const [usageTotalPages, setUsageTotalPages] = useState(1);
  const [usageResourceFilter, setUsageResourceFilter] = useState(initialRoute.usageResourceFilter);

  // Audit history state
  const [auditItems, setAuditItems] = useState<AdminAuditLogItem[]>([]);
  const [auditLoading, setAuditLoading] = useState(false);
  const [auditError, setAuditError] = useState<string | null>(null);
  const [auditPage, setAuditPage] = useState(initialRoute.auditPage);
  const [auditTotalPages, setAuditTotalPages] = useState(1);

  // Modals
  const [permModalOpen, setPermModalOpen] = useState(false);
  const [permModalResourceId, setPermModalResourceId] = useState<string | null>(null);
  const [permSaving, setPermSaving] = useState(false);
  const [revokeResource, setRevokeResource] = useState<AdminEmployeeResource | null>(null);
  const [revoking, setRevoking] = useState(false);

  const syncUrl = useCallback((next: AdminRouteState, mode: 'push' | 'replace' = 'replace') => {
    if (typeof window === 'undefined') return;
    const url = buildAdminUrl(next);
    const current = `${window.location.pathname}${window.location.search}`;
    if (url === current) return;
    if (mode === 'push') {
      window.history.pushState(null, '', url);
    } else {
      window.history.replaceState(null, '', url);
    }
  }, []);

  const loadEmployees = useCallback(async (q: string, page: number, options?: { silent?: boolean }) => {
    if (!options?.silent) {
      setEmployeesLoading(true);
      setEmployeesError(null);
    }
    try {
      const res = await api.adminSearchEmployees({ q: q.trim(), page, page_size: 20 });
      setEmployees(res.items);
      setEmployeesTotal(res.total);
      setEmployeesTotalPages(res.total_pages);
      if (options?.silent) setEmployeesError(null);
    } catch (err) {
      if (!options?.silent) {
        setEmployeesError(sanitizeErrorMessage(err, 'default'));
      }
    } finally {
      if (!options?.silent) {
        setEmployeesLoading(false);
      }
    }
  }, []);

  useEffect(() => {
    if (selectedUserId !== null) return;
    const handle = window.setTimeout(() => {
      void loadEmployees(searchQuery, searchPage);
    }, 150);
    return () => window.clearTimeout(handle);
  }, [searchQuery, searchPage, selectedUserId, loadEmployees]);

  // Real-time SSE presence stream with automatic silent polling fallback
  useEffect(() => {
    if (selectedUserId !== null || typeof window === 'undefined') return;
    let es: EventSource | null = null;
    if (typeof EventSource !== 'undefined') {
      es = new EventSource('/api/admin/presence/stream', { withCredentials: true });
      const applyOnlineSet = (onlineIds: number[]) => {
        const set = new Set(onlineIds);
        setEmployees(prev =>
          prev.map(emp => {
            const nextStatus = set.has(emp.user_id) ? 'Online' : 'Offline';
            return emp.logged_in_status === nextStatus
              ? emp
              : { ...emp, logged_in_status: nextStatus };
          }),
        );
      };
      const onSnapshot = (ev: MessageEvent) => {
        try {
          const data = JSON.parse(ev.data || '{}') as { online_user_ids?: number[] };
          if (Array.isArray(data.online_user_ids)) applyOnlineSet(data.online_user_ids);
        } catch {
          /* ignore malformed event */
        }
      };
      const onPresence = (ev: MessageEvent) => {
        try {
          const data = JSON.parse(ev.data || '{}') as {
            online_user_ids?: number[];
            updates?: Array<{ user_id: number; logged_in_status: string }>;
          };
          if (Array.isArray(data.online_user_ids)) {
            applyOnlineSet(data.online_user_ids);
            return;
          }
          if (Array.isArray(data.updates) && data.updates.length > 0) {
            const map = new Map(data.updates.map(u => [u.user_id, u.logged_in_status]));
            setEmployees(prev =>
              prev.map(emp =>
                map.has(emp.user_id)
                  ? { ...emp, logged_in_status: map.get(emp.user_id)! }
                  : emp,
              ),
            );
          }
        } catch {
          /* ignore malformed event */
        }
      };
      es.addEventListener('presence_snapshot', onSnapshot as EventListener);
      es.addEventListener('presence', onPresence as EventListener);
    }

    const poll = () => {
      if (typeof document !== 'undefined' && document.visibilityState === 'hidden') return;
      void loadEmployees(searchQuery, searchPage, { silent: true });
    };
    const interval = window.setInterval(poll, PRESENCE_POLL_INTERVAL_MS);
    const onFocus = () => poll();
    const onVisibility = () => {
      if (document.visibilityState === 'visible') poll();
    };
    window.addEventListener('focus', onFocus);
    document.addEventListener('visibilitychange', onVisibility);
    return () => {
      if (es) es.close();
      window.clearInterval(interval);
      window.removeEventListener('focus', onFocus);
      document.removeEventListener('visibilitychange', onVisibility);
    };
  }, [selectedUserId, searchQuery, searchPage, loadEmployees]);

  // Keep URL query params synced for filters & pagination without spamming history
  useEffect(() => {
    syncUrl(
      {
        selectedUserId,
        searchQuery,
        searchPage,
        activeTab,
        resourceTypeFilter,
        accessFilter,
        resourceSearch,
        usageResourceFilter,
        usagePage,
        auditPage,
      },
      'replace',
    );
  }, [
    selectedUserId,
    searchQuery,
    searchPage,
    activeTab,
    resourceTypeFilter,
    accessFilter,
    resourceSearch,
    usageResourceFilter,
    usagePage,
    auditPage,
    syncUrl,
  ]);

  // Browser Back / Forward support within Admin Panel
  useEffect(() => {
    if (typeof window === 'undefined') return;
    const onPopState = () => {
      if (!window.location.pathname.startsWith('/admin')) return;
      const parsed = parseAdminRoute(window.location.pathname, window.location.search);
      setSelectedUserId(parsed.selectedUserId);
      setSearchQuery(parsed.searchQuery);
      setSearchPage(parsed.searchPage);
      setActiveTab(parsed.activeTab);
      setResourceTypeFilter(parsed.resourceTypeFilter);
      setAccessFilter(parsed.accessFilter);
      setResourceSearch(parsed.resourceSearch);
      setUsageResourceFilter(parsed.usageResourceFilter);
      setUsagePage(parsed.usagePage);
      setAuditPage(parsed.auditPage);
      if (parsed.selectedUserId === null) {
        setEmployee(null);
      }
    };
    window.addEventListener('popstate', onPopState);
    return () => window.removeEventListener('popstate', onPopState);
  }, []);

  const loadEmployeeProfile = useCallback(async (uid: number) => {
    setEmployeeLoading(true);
    setEmployeeError(null);
    try {
      const profile = await api.adminGetEmployee(uid);
      setEmployee(profile);
    } catch (err) {
      setEmployeeError(sanitizeErrorMessage(err, 'default'));
    } finally {
      setEmployeeLoading(false);
    }
  }, []);

  const loadResources = useCallback(
    async (uid: number, type: ResourceTypeFilter, access: AccessFilter, q: string) => {
      setResourcesLoading(true);
      setResourcesError(null);
      try {
        const res = await api.adminGetEmployeeResources(uid, { type, access, q });
        setResources(res.items);
        if (type === 'all' && access === 'all' && !q.trim()) {
          setAllResources(res.items);
        }
      } catch (err) {
        setResourcesError(sanitizeErrorMessage(err, 'default'));
      } finally {
        setResourcesLoading(false);
      }
    },
    [],
  );

  const loadUsage = useCallback(async (uid: number, resType: string, page: number) => {
    setUsageLoading(true);
    setUsageError(null);
    try {
      const res = await api.adminGetEmployeeUsage(uid, {
        resource_type: resType === 'all' ? '' : resType,
        page,
        page_size: 20,
      });
      setUsageItems(res.items);
      setUsageTotalPages(res.total_pages);
    } catch (err) {
      setUsageError(sanitizeErrorMessage(err, 'default'));
    } finally {
      setUsageLoading(false);
    }
  }, []);

  const loadAudit = useCallback(async (uid: number, page: number) => {
    setAuditLoading(true);
    setAuditError(null);
    try {
      const res = await api.adminGetEmployeeAudit(uid, { page, page_size: 20 });
      setAuditItems(res.items);
      setAuditTotalPages(res.total_pages);
    } catch (err) {
      setAuditError(sanitizeErrorMessage(err, 'default'));
    } finally {
      setAuditLoading(false);
    }
  }, []);

  const openEmployee = (uid: number) => {
    const nextState: AdminRouteState = {
      selectedUserId: uid,
      searchQuery,
      searchPage,
      activeTab: 'databases',
      resourceTypeFilter: 'all',
      accessFilter: 'all',
      resourceSearch: '',
      usageResourceFilter: 'all',
      usagePage: 1,
      auditPage: 1,
    };
    syncUrl(nextState, 'push');
    setSelectedUserId(uid);
    setActiveTab('databases');
    setResourceTypeFilter('all');
    setAccessFilter('all');
    setResourceSearch('');
    setUsagePage(1);
    setUsageResourceFilter('all');
    setAuditPage(1);
  };

  // Load employee profile & full resource pool whenever selectedUserId is set (including after browser refresh!)
  useEffect(() => {
    if (selectedUserId === null) return;
    void loadEmployeeProfile(selectedUserId);
    void api
      .adminGetEmployeeResources(selectedUserId)
      .then(r => setAllResources(r.items))
      .catch(() => {});
  }, [selectedUserId, loadEmployeeProfile]);

  useEffect(() => {
    if (selectedUserId === null) return;
    const handle = window.setTimeout(() => {
      void loadResources(selectedUserId, resourceTypeFilter, accessFilter, resourceSearch);
    }, 120);
    return () => window.clearTimeout(handle);
  }, [selectedUserId, resourceTypeFilter, accessFilter, resourceSearch, loadResources]);

  useEffect(() => {
    if (selectedUserId === null || activeTab !== 'usage') return;
    void loadUsage(selectedUserId, usageResourceFilter, usagePage);
  }, [selectedUserId, activeTab, usageResourceFilter, usagePage, loadUsage]);

  useEffect(() => {
    if (selectedUserId === null || activeTab !== 'audit') return;
    void loadAudit(selectedUserId, auditPage);
  }, [selectedUserId, activeTab, auditPage, loadAudit]);

  const handleSavePermissions = async (payload: {
    resourceId: string;
    allowed_units: string[];
    restricted_columns: string[];
    operations: string[];
    reason: string;
  }) => {
    if (selectedUserId === null) return;
    setPermSaving(true);
    try {
      await api.adminUpdateEmployeeResourcePermissions(selectedUserId, payload.resourceId, {
        allowed_units: payload.allowed_units,
        restricted_columns: payload.restricted_columns,
        operations: payload.operations,
        reason: payload.reason,
      });
      toast.success('Permissions saved and enforced.');
      setPermModalOpen(false);
      setPermModalResourceId(null);
      await Promise.all([
        loadResources(selectedUserId, resourceTypeFilter, accessFilter, resourceSearch),
        api.adminGetEmployeeResources(selectedUserId).then(r => setAllResources(r.items)).catch(() => {}),
        loadAudit(selectedUserId, 1),
      ]);
      setAuditPage(1);
    } catch (err) {
      toast.error(sanitizeErrorMessage(err, 'default'));
    } finally {
      setPermSaving(false);
    }
  };

  const handleConfirmRevoke = async (reason: string) => {
    if (selectedUserId === null || !revokeResource) return;
    setRevoking(true);
    try {
      await api.adminRevokeEmployeeResourceAccess(selectedUserId, revokeResource.resource_id, { reason });
      toast.success(`Access to ${revokeResource.name} revoked.`);
      setRevokeResource(null);
      await Promise.all([
        loadResources(selectedUserId, resourceTypeFilter, accessFilter, resourceSearch),
        api.adminGetEmployeeResources(selectedUserId).then(r => setAllResources(r.items)).catch(() => {}),
        loadAudit(selectedUserId, 1),
      ]);
      setAuditPage(1);
    } catch (err) {
      toast.error(sanitizeErrorMessage(err, 'default'));
    } finally {
      setRevoking(false);
    }
  };

  const openPermModal = (resourceId: string | null) => {
    const pool = allResources.length > 0 ? allResources : resources;
    if (pool.length === 0) {
      toast.error('No registered databases or files are available in this organization.');
      return;
    }
    setPermModalResourceId(resourceId);
    setPermModalOpen(true);
  };

  // -------------------------------------------------------------------------
  // VIEW 1: Employee Administration Search
  // -------------------------------------------------------------------------
  if (selectedUserId === null) {
    return (
      <div className="mx-auto flex w-full max-w-6xl flex-1 flex-col gap-5 px-6 py-6">
        <div className="flex flex-wrap items-end justify-between gap-4 border-b border-[#D4CCBC] pb-5 dark:border-[#2C3038]">
          <div>
            <h1 className="page-title">Employee Administration</h1>
            <p className="page-subtitle">
              Locate an employee by Employee ID or registered account email to inspect data access and manage
              Atlas-level permissions.
            </p>
          </div>
          <div className="flex items-center gap-2">
            <Badge tone="good">
              <span className="h-1.5 w-1.5 rounded-full bg-[#166534] dark:bg-[#4ADE80]" />
              Atlas-Level RBAC Active
            </Badge>
            <span className="font-mono text-xs text-[#6E778C] tabular-nums dark:text-[#8B919E]">
              {employeesTotal} {employeesTotal === 1 ? 'employee' : 'employees'}
            </span>
          </div>
        </div>

        <div className="flex flex-wrap items-center gap-3 rounded-lg border border-[#D4CCBC] bg-[#F6F2EA] p-4 dark:border-[#2C3038] dark:bg-[#141619]">
          <label className="relative flex min-w-[260px] flex-1 items-center">
            <Search
              size={15}
              className="pointer-events-none absolute left-3 text-[#6E778C] dark:text-[#8B919E]"
              aria-hidden="true"
            />
            <input
              type="search"
              value={searchQuery}
              onChange={e => {
                setSearchQuery(e.target.value);
                setSearchPage(1);
              }}
              placeholder="Search by Employee ID (e.g., EMP-0001) or registered email..."
              data-testid="employee-search-input"
              className="field pl-9"
            />
          </label>
          <Button
            type="button"
            variant="ghost"
            onClick={() => {
              setSearchQuery('');
              setSearchPage(1);
            }}
          >
            Reset
          </Button>
        </div>

        {employeesError && (
          <ErrorNotice
            message={employeesError}
            onRetry={() => void loadEmployees(searchQuery, searchPage)}
          />
        )}

        {employeesLoading ? (
          <Loading label="Loading employees…" />
        ) : employees.length === 0 ? (
          <Empty
            icon={<Users size={18} strokeWidth={1.5} />}
            title={searchQuery.trim() ? 'No matching employees found' : 'No registered employees yet'}
            description={
              searchQuery.trim()
                ? 'Try a different Employee ID or registered account email address.'
                : 'Registered Atlas accounts in this organization will appear here.'
            }
          />
        ) : (
          <div className="overflow-hidden rounded-lg border border-[#D4CCBC] bg-white dark:border-[#2C3038] dark:bg-[#1C1E22]">
            <div className="overflow-x-auto">
              <table className="w-full border-collapse text-left" data-testid="employee-search-table">
                <thead className="border-b border-[#D4CCBC] bg-[#F6F2EA] dark:border-[#2C3038] dark:bg-[#141619]">
                  <tr>
                    <th scope="col" className="px-4 py-3 text-xs font-semibold text-[#3E4A63] dark:text-[#C5C9D0]">
                      Employee ID
                    </th>
                    <th scope="col" className="px-4 py-3 text-xs font-semibold text-[#3E4A63] dark:text-[#C5C9D0]">
                      Employee Name
                    </th>
                    <th scope="col" className="px-4 py-3 text-xs font-semibold text-[#3E4A63] dark:text-[#C5C9D0]">
                      Registered Account Email
                    </th>
                    <th scope="col" className="px-4 py-3 text-xs font-semibold text-[#3E4A63] dark:text-[#C5C9D0]">
                      Logged-in Status
                    </th>
                    <th scope="col" className="px-4 py-3 text-xs font-semibold text-[#3E4A63] dark:text-[#C5C9D0]">
                      Department
                    </th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-[#D4CCBC] dark:divide-[#2C3038]">
                  {employees.map(emp => (
                    <tr
                      key={emp.user_id}
                      onClick={() => openEmployee(emp.user_id)}
                      className="cursor-pointer transition-colors hover:bg-[#FCF9F4] dark:hover:bg-[#24272D]"
                    >
                      <td className="px-4 py-3 font-mono text-xs font-semibold text-[#7B5902] tabular-nums dark:text-[#EEC067]">
                        {emp.employee_id}
                      </td>
                      <td className="px-4 py-3 text-sm font-semibold text-[#14213D] dark:text-[#FAF7F2]">
                        <button
                          type="button"
                          onClick={e => {
                            e.stopPropagation();
                            openEmployee(emp.user_id);
                          }}
                          className="text-left hover:underline"
                        >
                          {emp.name}
                        </button>
                      </td>
                      <td className="px-4 py-3 text-xs text-[#3E4A63] dark:text-[#C5C9D0]">{emp.email}</td>
                      <td className="px-4 py-3">
                        <Badge tone={emp.logged_in_status === 'Online' || emp.logged_in_status === 'Active' ? 'good' : 'neutral'}>
                          <span
                            className={cn(
                              'h-1.5 w-1.5 rounded-full',
                              emp.logged_in_status === 'Online' || emp.logged_in_status === 'Active'
                                ? 'bg-[#166534] dark:bg-[#4ADE80]'
                                : 'bg-[#6E778C] dark:bg-[#8B919E]',
                            )}
                          />
                          {emp.logged_in_status}
                        </Badge>
                      </td>
                      <td className="px-4 py-3 text-xs text-[#3E4A63] dark:text-[#C5C9D0]">{emp.department}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>

            {employeesTotalPages > 1 && (
              <div className="flex items-center justify-between border-t border-[#D4CCBC] bg-[#F6F2EA] px-4 py-2.5 text-xs text-[#3E4A63] dark:border-[#2C3038] dark:bg-[#141619] dark:text-[#C5C9D0]">
                <span>
                  Page {searchPage} of {employeesTotalPages}
                </span>
                <div className="flex items-center gap-1.5">
                  <Button
                    type="button"
                    variant="ghost"
                    disabled={searchPage <= 1}
                    onClick={() => setSearchPage(p => Math.max(1, p - 1))}
                  >
                    <ChevronLeft size={14} />
                    Previous
                  </Button>
                  <Button
                    type="button"
                    variant="ghost"
                    disabled={searchPage >= employeesTotalPages}
                    onClick={() => setSearchPage(p => Math.min(employeesTotalPages, p + 1))}
                  >
                    Next
                    <ChevronRight size={14} />
                  </Button>
                </div>
              </div>
            )}
          </div>
        )}
      </div>
    );
  }

  // -------------------------------------------------------------------------
  // VIEW 2: Employee Details & Access Management
  // -------------------------------------------------------------------------
  const modalResources = allResources.length > 0 ? allResources : resources;

  return (
    <div className="mx-auto flex w-full max-w-6xl flex-1 flex-col gap-5 px-6 py-6">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <button
          type="button"
          onClick={() => {
            syncUrl(
              {
                selectedUserId: null,
                searchQuery,
                searchPage,
                activeTab: 'databases',
                resourceTypeFilter: 'all',
                accessFilter: 'all',
                resourceSearch: '',
                usageResourceFilter: 'all',
                usagePage: 1,
                auditPage: 1,
              },
              'push',
            );
            setSelectedUserId(null);
            setEmployee(null);
          }}
          data-testid="back-to-employee-search"
          className="inline-flex items-center gap-1.5 text-xs font-semibold text-[#3E4A63] transition-colors hover:text-[#14213D] dark:text-[#C5C9D0] dark:hover:text-[#FAF7F2]"
        >
          <ArrowLeft size={15} />
          <span>Back to Employee Search</span>
        </button>
        <span className="text-xs text-[#6E778C] dark:text-[#8B919E]">
          Atlas-level permissions only · Changes revalidate immediately without modifying source DB credentials
        </span>
      </div>

      {employeeError && (
        <ErrorNotice message={employeeError} onRetry={() => void loadEmployeeProfile(selectedUserId)} />
      )}

      {employeeLoading || !employee ? (
        <Loading label="Loading employee details…" />
      ) : (
        <>
          {/* Employee Identity Header — Strictly 5 Profile Fields Only (NO session/login timestamps) */}
          <section
            data-testid="employee-details-header"
            className="flex flex-wrap items-center justify-between gap-4 rounded-lg border border-[#D4CCBC] bg-white p-5 dark:border-[#2C3038] dark:bg-[#1C1E22]"
          >
            <div className="flex items-center gap-4">
              <div className="flex h-12 w-12 shrink-0 items-center justify-center rounded-full border border-[#D4CCBC] bg-[#F7E6C4] font-display text-sm font-bold text-[#412D00] dark:border-[#6B5014] dark:bg-[#3B2B08] dark:text-[#FFDEA4]">
                {initials(employee.full_name)}
              </div>
              <div>
                <div className="flex flex-wrap items-center gap-2.5">
                  <h1 className="font-display text-xl font-bold text-[#14213D] dark:text-[#FAF7F2]">
                    {employee.full_name}
                  </h1>
                  <Badge tone={employee.account_status === 'Active' ? 'good' : 'danger'}>
                    {employee.account_status}
                  </Badge>
                </div>
                <div className="mt-1 flex flex-wrap items-center gap-x-4 gap-y-1 text-xs text-[#3E4A63] dark:text-[#C5C9D0]">
                  <span className="font-mono font-semibold text-[#7B5902] tabular-nums dark:text-[#EEC067]">
                    {employee.employee_id}
                  </span>
                  <span>{employee.email}</span>
                  <span>{employee.department}</span>
                </div>
              </div>
            </div>
          </section>

          {/* 5 Horizontal Tabs */}
          <div className="flex flex-wrap items-center gap-6 border-b border-[#D4CCBC] dark:border-[#2C3038]" role="tablist">
            {(
              [
                { id: 'databases', label: 'Databases & Files' },
                { id: 'access', label: 'Access Management' },
                { id: 'usage', label: 'Usage Activity' },
                { id: 'profile', label: 'Profile' },
                { id: 'audit', label: 'Audit History' },
              ] as const
            ).map(tab => {
              const active = activeTab === tab.id;
              return (
                <button
                  key={tab.id}
                  type="button"
                  role="tab"
                  aria-selected={active}
                  data-testid={`admin-tab-${tab.id}`}
                  onClick={() => {
                    syncUrl(
                      {
                        selectedUserId,
                        searchQuery,
                        searchPage,
                        activeTab: tab.id,
                        resourceTypeFilter,
                        accessFilter,
                        resourceSearch,
                        usageResourceFilter,
                        usagePage,
                        auditPage,
                      },
                      'push',
                    );
                    setActiveTab(tab.id);
                  }}
                  className={cn(
                    '-mb-px border-b-2 pb-3 text-sm font-semibold transition-colors',
                    active
                      ? 'border-[#14213D] text-[#14213D] dark:border-[#EEC067] dark:text-[#FAF7F2]'
                      : 'border-transparent text-[#6E778C] hover:text-[#14213D] dark:text-[#8B919E] dark:hover:text-[#FAF7F2]',
                  )}
                >
                  {tab.label}
                </button>
              );
            })}
          </div>

          {/* TAB 1: Databases & Files */}
          {activeTab === 'databases' && (
            <div className="flex flex-col gap-4" data-testid="panel-databases">
              <div className="flex flex-wrap items-center justify-between gap-3">
                <div className="flex flex-wrap items-center gap-3">
                  <SegmentedTabs<ResourceTypeFilter>
                    ariaLabel="Filter by resource type"
                    value={resourceTypeFilter}
                    onChange={setResourceTypeFilter}
                    items={[
                      { id: 'all', label: 'All resources' },
                      { id: 'databases', label: 'Databases' },
                      { id: 'files', label: 'Excel & CSV files' },
                    ]}
                  />
                  <SegmentedTabs<AccessFilter>
                    ariaLabel="Filter by access status"
                    value={accessFilter}
                    onChange={setAccessFilter}
                    items={[
                      { id: 'all', label: 'All' },
                      { id: 'granted', label: 'Granted' },
                      { id: 'revoked', label: 'Revoked' },
                    ]}
                  />
                </div>

                <label className="relative flex w-full items-center sm:w-64">
                  <Search
                    size={14}
                    className="pointer-events-none absolute left-3 text-[#6E778C] dark:text-[#8B919E]"
                    aria-hidden="true"
                  />
                  <input
                    type="search"
                    value={resourceSearch}
                    onChange={e => setResourceSearch(e.target.value)}
                    placeholder="Filter database or file by name..."
                    className="field py-1.5 pl-8 text-xs"
                  />
                </label>
              </div>

              {resourcesError && (
                <ErrorNotice
                  message={resourcesError}
                  onRetry={() => void loadResources(selectedUserId, resourceTypeFilter, accessFilter, resourceSearch)}
                />
              )}

              {resourcesLoading ? (
                <Loading label="Loading organizational resources…" />
              ) : resources.length === 0 ? (
                <Empty
                  icon={<Database size={18} strokeWidth={1.5} />}
                  title="No matching resources found"
                  description="No registered organizational databases or uploaded Excel/CSV files match the current filter."
                />
              ) : (
                <div className="overflow-hidden rounded-lg border border-[#D4CCBC] bg-white dark:border-[#2C3038] dark:bg-[#1C1E22]">
                  <div className="overflow-x-auto">
                    <table className="w-full border-collapse text-left">
                      <thead className="border-b border-[#D4CCBC] bg-[#F6F2EA] dark:border-[#2C3038] dark:bg-[#141619]">
                        <tr>
                          <th className="px-4 py-3 text-xs font-semibold text-[#3E4A63] dark:text-[#C5C9D0]">
                            Database / File
                          </th>
                          <th className="px-3 py-3 text-xs font-semibold text-[#3E4A63] dark:text-[#C5C9D0]">Type</th>
                          <th className="px-3 py-3 text-xs font-semibold text-[#3E4A63] dark:text-[#C5C9D0]">
                            Access Status
                          </th>
                          <th className="px-3 py-3 text-xs font-semibold text-[#3E4A63] dark:text-[#C5C9D0]">
                            Actual Usage
                          </th>
                          <th className="px-3 py-3 text-xs font-semibold text-[#3E4A63] dark:text-[#C5C9D0]">
                            Last Successful Access
                          </th>
                          <th className="px-3 py-3 text-xs font-semibold text-[#3E4A63] dark:text-[#C5C9D0]">
                            Permission Scope
                          </th>
                          <th className="px-4 py-3 text-right text-xs font-semibold text-[#3E4A63] dark:text-[#C5C9D0]">
                            Actions
                          </th>
                        </tr>
                      </thead>
                      <tbody className="divide-y divide-[#D4CCBC] dark:divide-[#2C3038]">
                        {resources.map(res => {
                          const isGranted = res.access_status === 'Granted';
                          return (
                            <tr
                              key={res.resource_id}
                              className="transition-colors hover:bg-[#FCF9F4] dark:hover:bg-[#24272D]"
                            >
                              <td className="px-4 py-3">
                                <div className="flex items-center gap-2">
                                  {res.resource_kind === 'database' ? (
                                    <Database size={14} className="shrink-0 text-[#7B5902] dark:text-[#EEC067]" />
                                  ) : (
                                    <FileSpreadsheet size={14} className="shrink-0 text-[#7B5902] dark:text-[#EEC067]" />
                                  )}
                                  <span className="font-mono text-xs font-semibold text-[#14213D] dark:text-[#FAF7F2]">
                                    {res.name}
                                  </span>
                                </div>
                              </td>
                              <td className="px-3 py-3 text-xs text-[#3E4A63] dark:text-[#C5C9D0]">
                                {res.resource_type}
                              </td>
                              <td className="px-3 py-3">
                                <Badge tone={isGranted ? 'good' : 'danger'}>{res.access_status}</Badge>
                              </td>
                              <td className="px-3 py-3">
                                <Badge
                                  tone={
                                    res.usage_status === 'Used'
                                      ? 'accent'
                                      : res.usage_status === 'Not recently used'
                                        ? 'warn'
                                        : 'neutral'
                                  }
                                >
                                  {res.usage_status}
                                </Badge>
                              </td>
                              <td className="px-3 py-3 font-mono text-[11.5px] text-[#6E778C] tabular-nums dark:text-[#8B919E]">
                                {formatTimestamp(res.last_successful_access)}
                              </td>
                              <td className="max-w-[240px] px-3 py-3 text-xs text-[#3E4A63] dark:text-[#C5C9D0]">
                                <span className="line-clamp-2">{res.permission_scope.summary}</span>
                              </td>
                              <td className="px-4 py-3 text-right">
                                <div className="inline-flex items-center gap-1.5">
                                  {isGranted ? (
                                    <>
                                      <Button
                                        type="button"
                                        variant="ghost"
                                        className="px-2.5 py-1 text-xs"
                                        onClick={() => openPermModal(res.resource_id)}
                                      >
                                        Edit
                                      </Button>
                                      <Button
                                        type="button"
                                        variant="danger"
                                        className="px-2.5 py-1 text-xs"
                                        onClick={() => setRevokeResource(res)}
                                      >
                                        Revoke
                                      </Button>
                                    </>
                                  ) : (
                                    <Button
                                      type="button"
                                      variant="primary"
                                      className="px-2.5 py-1 text-xs"
                                      onClick={() => openPermModal(res.resource_id)}
                                    >
                                      Grant Access
                                    </Button>
                                  )}
                                </div>
                              </td>
                            </tr>
                          );
                        })}
                      </tbody>
                    </table>
                  </div>
                </div>
              )}
            </div>
          )}

          {/* TAB 2: Access Management */}
          {activeTab === 'access' && (
            <div className="flex flex-col gap-4" data-testid="panel-access">
              <div className="flex flex-wrap items-center justify-between gap-4 rounded-lg border border-[#D4CCBC] bg-white p-5 dark:border-[#2C3038] dark:bg-[#1C1E22]">
                <div>
                  <h2 className="font-display text-base font-bold text-[#14213D] dark:text-[#FAF7F2]">
                    Effective Permissions &amp; Policy Review
                  </h2>
                  <p className="mt-1 text-xs text-[#3E4A63] dark:text-[#C5C9D0]">
                    Permissions apply strictly within Atlas AI. Cached query scopes and dashboard filters are purged
                    immediately upon revocation without affecting shared files or database snapshots.
                  </p>
                </div>
                <Button
                  type="button"
                  variant="primary"
                  data-testid="access-tab-grant-btn"
                  onClick={() => openPermModal(null)}
                >
                  <Plus size={14} />
                  Grant Resource Access
                </Button>
              </div>

              {modalResources.filter(r => r.access_status === 'Granted').length === 0 ? (
                <Empty
                  icon={<ShieldCheck size={18} strokeWidth={1.5} />}
                  title="No active resource grants"
                  description="This employee does not currently have granted access to any organizational resource."
                />
              ) : (
                <div className="grid grid-cols-1 gap-4 md:grid-cols-2">
                  {modalResources
                    .filter(r => r.access_status === 'Granted')
                    .map(res => (
                      <div
                        key={res.resource_id}
                        className="flex flex-col justify-between gap-3 rounded-lg border border-[#D4CCBC] bg-white p-4 dark:border-[#2C3038] dark:bg-[#1C1E22]"
                      >
                        <div>
                          <div className="flex items-start justify-between gap-2">
                            <div>
                              <div className="font-mono text-xs font-semibold text-[#14213D] dark:text-[#FAF7F2]">
                                {res.name}
                              </div>
                              <div className="mt-0.5 text-[11px] text-[#6E778C] dark:text-[#8B919E]">
                                {res.resource_type}
                              </div>
                            </div>
                            <Badge tone="good">Granted</Badge>
                          </div>
                          <p className="mt-2.5 text-xs text-[#3E4A63] dark:text-[#C5C9D0]">
                            {res.permission_scope.summary}
                          </p>
                        </div>
                        <div className="flex items-center justify-end gap-2 border-t border-[#D4CCBC] pt-3 dark:border-[#2C3038]">
                          <Button
                            type="button"
                            variant="ghost"
                            className="px-2.5 py-1 text-xs"
                            onClick={() => openPermModal(res.resource_id)}
                          >
                            Edit Scope
                          </Button>
                          <Button
                            type="button"
                            variant="danger"
                            className="px-2.5 py-1 text-xs"
                            onClick={() => setRevokeResource(res)}
                          >
                            Revoke
                          </Button>
                        </div>
                      </div>
                    ))}
                </div>
              )}
            </div>
          )}

          {/* TAB 3: Usage Activity */}
          {activeTab === 'usage' && (
            <div className="flex flex-col gap-4" data-testid="panel-usage">
              <div className="flex flex-wrap items-center justify-between gap-3 rounded-lg border border-[#D4CCBC] bg-[#F6F2EA] px-4 py-3 dark:border-[#2C3038] dark:bg-[#141619]">
                <div className="flex items-center gap-2 text-xs text-[#3E4A63] dark:text-[#C5C9D0]">
                  <ShieldCheck size={16} className="shrink-0 text-[#7B5902] dark:text-[#EEC067]" />
                  <span>
                    Showing verified query executions, exports, dashboard refreshes, and file-read events only.
                    Schema discovery and failed authorization attempts are excluded.
                  </span>
                </div>
                <MinimalPillSelect
                  ariaLabel="Filter usage by resource type"
                  testId="usage-resource-filter"
                  size="sm"
                  placement="bottom-right"
                  alignText="left"
                  value={usageResourceFilter}
                  onChange={next => {
                    setUsageResourceFilter(next);
                    setUsagePage(1);
                  }}
                  options={[
                    { value: 'all', label: 'All resource types' },
                    { value: 'database', label: 'Databases', icon: <Database size={13} /> },
                    { value: 'file', label: 'Excel & CSV files', icon: <FileSpreadsheet size={13} /> },
                  ]}
                />
              </div>

              {usageError && (
                <ErrorNotice
                  message={usageError}
                  onRetry={() => void loadUsage(selectedUserId, usageResourceFilter, usagePage)}
                />
              )}

              {usageLoading ? (
                <Loading label="Loading usage activity…" />
              ) : usageItems.length === 0 ? (
                <Empty
                  icon={<History size={18} strokeWidth={1.5} />}
                  title="No verified analytical usage recorded"
                  description="Successful SQL queries, workbook/CSV reads, exports, and dashboard refreshes will appear here."
                />
              ) : (
                <div className="overflow-hidden rounded-lg border border-[#D4CCBC] bg-white dark:border-[#2C3038] dark:bg-[#1C1E22]">
                  <div className="overflow-x-auto">
                    <table className="w-full border-collapse text-left">
                      <thead className="border-b border-[#D4CCBC] bg-[#F6F2EA] dark:border-[#2C3038] dark:bg-[#141619]">
                        <tr>
                          <th className="px-4 py-3 text-xs font-semibold text-[#3E4A63] dark:text-[#C5C9D0]">
                            Resource Accessed
                          </th>
                          <th className="px-3 py-3 text-xs font-semibold text-[#3E4A63] dark:text-[#C5C9D0]">Type</th>
                          <th className="px-3 py-3 text-xs font-semibold text-[#3E4A63] dark:text-[#C5C9D0]">
                            Activity Type
                          </th>
                          <th className="px-3 py-3 text-xs font-semibold text-[#3E4A63] dark:text-[#C5C9D0]">
                            Query / File-Read Activity
                          </th>
                          <th className="px-3 py-3 text-xs font-semibold text-[#3E4A63] dark:text-[#C5C9D0]">
                            Table / Sheet
                          </th>
                          <th className="px-3 py-3 text-xs font-semibold text-[#3E4A63] dark:text-[#C5C9D0]">
                            Status
                          </th>
                          <th className="px-4 py-3 text-xs font-semibold text-[#3E4A63] dark:text-[#C5C9D0]">
                            Timestamp
                          </th>
                        </tr>
                      </thead>
                      <tbody className="divide-y divide-[#D4CCBC] dark:divide-[#2C3038]">
                        {usageItems.map(item => (
                          <tr key={item.id} className="hover:bg-[#FCF9F4] dark:hover:bg-[#24272D]">
                            <td className="px-4 py-3 font-mono text-xs font-semibold text-[#14213D] dark:text-[#FAF7F2]">
                              {item.resource_name}
                            </td>
                            <td className="px-3 py-3 text-xs text-[#3E4A63] dark:text-[#C5C9D0]">
                              {item.resource_type}
                            </td>
                            <td className="px-3 py-3">
                              <Badge tone="accent">{item.activity_type}</Badge>
                            </td>
                            <td className="max-w-[260px] px-3 py-3 text-xs text-[#3E4A63] dark:text-[#C5C9D0]">
                              <span className="line-clamp-2">{item.detail || '—'}</span>
                            </td>
                            <td className="px-3 py-3 font-mono text-xs text-[#6E778C] dark:text-[#8B919E]">
                              {item.table_or_sheet || '—'}
                            </td>
                            <td className="px-3 py-3">
                              <Badge tone="good">{item.execution_status}</Badge>
                            </td>
                            <td className="px-4 py-3 font-mono text-[11.5px] text-[#6E778C] tabular-nums dark:text-[#8B919E]">
                              {formatTimestamp(item.timestamp)}
                            </td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                  {usageTotalPages > 1 && (
                    <div className="flex items-center justify-between border-t border-[#D4CCBC] bg-[#F6F2EA] px-4 py-2.5 text-xs text-[#3E4A63] dark:border-[#2C3038] dark:bg-[#141619] dark:text-[#C5C9D0]">
                      <span>
                        Page {usagePage} of {usageTotalPages}
                      </span>
                      <div className="flex items-center gap-1.5">
                        <Button
                          type="button"
                          variant="ghost"
                          disabled={usagePage <= 1}
                          onClick={() => setUsagePage(p => Math.max(1, p - 1))}
                        >
                          Previous
                        </Button>
                        <Button
                          type="button"
                          variant="ghost"
                          disabled={usagePage >= usageTotalPages}
                          onClick={() => setUsagePage(p => Math.min(usageTotalPages, p + 1))}
                        >
                          Next
                        </Button>
                      </div>
                    </div>
                  )}
                </div>
              )}
            </div>
          )}

          {/* TAB 4: Profile — Strictly 5 fields ONLY */}
          {activeTab === 'profile' && (
            <div className="max-w-2xl rounded-lg border border-[#D4CCBC] bg-white p-6 dark:border-[#2C3038] dark:bg-[#1C1E22]" data-testid="panel-profile">
              <div className="mb-5 flex items-center gap-2">
                <UserIcon size={17} className="text-[#7B5902] dark:text-[#EEC067]" />
                <h2 className="font-display text-base font-bold text-[#14213D] dark:text-[#FAF7F2]">
                  Employee Profile
                </h2>
              </div>
              <dl className="grid grid-cols-1 gap-4 sm:grid-cols-2">
                <div className="rounded border border-[#D4CCBC] bg-[#F6F2EA] p-3.5 dark:border-[#2C3038] dark:bg-[#181A1E]">
                  <dt className="text-[11px] font-semibold uppercase tracking-wide text-[#6E778C] dark:text-[#8B919E]">
                    Employee ID
                  </dt>
                  <dd className="mt-1 font-mono text-sm font-semibold text-[#7B5902] tabular-nums dark:text-[#EEC067]">
                    {employee.employee_id}
                  </dd>
                </div>
                <div className="rounded border border-[#D4CCBC] bg-[#F6F2EA] p-3.5 dark:border-[#2C3038] dark:bg-[#181A1E]">
                  <dt className="text-[11px] font-semibold uppercase tracking-wide text-[#6E778C] dark:text-[#8B919E]">
                    Full Name
                  </dt>
                  <dd className="mt-1 text-sm font-semibold text-[#14213D] dark:text-[#FAF7F2]">
                    {employee.full_name}
                  </dd>
                </div>
                <div className="rounded border border-[#D4CCBC] bg-[#F6F2EA] p-3.5 dark:border-[#2C3038] dark:bg-[#181A1E]">
                  <dt className="text-[11px] font-semibold uppercase tracking-wide text-[#6E778C] dark:text-[#8B919E]">
                    Registered Email
                  </dt>
                  <dd className="mt-1 text-sm text-[#14213D] dark:text-[#FAF7F2]">{employee.email}</dd>
                </div>
                <div className="rounded border border-[#D4CCBC] bg-[#F6F2EA] p-3.5 dark:border-[#2C3038] dark:bg-[#181A1E]">
                  <dt className="text-[11px] font-semibold uppercase tracking-wide text-[#6E778C] dark:text-[#8B919E]">
                    Department
                  </dt>
                  <dd className="mt-1 text-sm text-[#14213D] dark:text-[#FAF7F2]">{employee.department}</dd>
                </div>
                <div className="rounded border border-[#D4CCBC] bg-[#F6F2EA] p-3.5 sm:col-span-2 dark:border-[#2C3038] dark:bg-[#181A1E]">
                  <dt className="text-[11px] font-semibold uppercase tracking-wide text-[#6E778C] dark:text-[#8B919E]">
                    Account Status
                  </dt>
                  <dd className="mt-1.5">
                    <Badge tone={employee.account_status === 'Active' ? 'good' : 'danger'}>
                      {employee.account_status}
                    </Badge>
                  </dd>
                </div>
              </dl>
            </div>
          )}

          {/* TAB 5: Audit History */}
          {activeTab === 'audit' && (
            <div className="flex flex-col gap-4" data-testid="panel-audit">
              {auditError && (
                <ErrorNotice message={auditError} onRetry={() => void loadAudit(selectedUserId, auditPage)} />
              )}

              {auditLoading ? (
                <Loading label="Loading audit history…" />
              ) : auditItems.length === 0 ? (
                <Empty
                  icon={<History size={18} strokeWidth={1.5} />}
                  title="No administrative permission changes recorded"
                  description="Access grants, revocations, and scope modifications for this employee are recorded immutably here."
                />
              ) : (
                <div className="overflow-hidden rounded-lg border border-[#D4CCBC] bg-white dark:border-[#2C3038] dark:bg-[#1C1E22]">
                  <div className="overflow-x-auto">
                    <table className="w-full border-collapse text-left">
                      <thead className="border-b border-[#D4CCBC] bg-[#F6F2EA] dark:border-[#2C3038] dark:bg-[#141619]">
                        <tr>
                          <th className="px-4 py-3 text-xs font-semibold text-[#3E4A63] dark:text-[#C5C9D0]">Action</th>
                          <th className="px-3 py-3 text-xs font-semibold text-[#3E4A63] dark:text-[#C5C9D0]">
                            Resource
                          </th>
                          <th className="px-3 py-3 text-xs font-semibold text-[#3E4A63] dark:text-[#C5C9D0]">
                            Administrator
                          </th>
                          <th className="px-3 py-3 text-xs font-semibold text-[#3E4A63] dark:text-[#C5C9D0]">
                            Timestamp
                          </th>
                          <th className="px-4 py-3 text-xs font-semibold text-[#3E4A63] dark:text-[#C5C9D0]">
                            Reason for Change
                          </th>
                        </tr>
                      </thead>
                      <tbody className="divide-y divide-[#D4CCBC] dark:divide-[#2C3038]">
                        {auditItems.map(item => (
                          <tr key={item.id} className="hover:bg-[#FCF9F4] dark:hover:bg-[#24272D]">
                            <td className="px-4 py-3">
                              <Badge
                                tone={
                                  item.action === 'Access Revoked'
                                    ? 'danger'
                                    : item.action === 'Access Granted'
                                      ? 'good'
                                      : 'accent'
                                }
                              >
                                {item.action}
                              </Badge>
                            </td>
                            <td className="px-3 py-3 font-mono text-xs font-semibold text-[#14213D] dark:text-[#FAF7F2]">
                              {item.resource}
                            </td>
                            <td className="px-3 py-3 text-xs text-[#14213D] dark:text-[#FAF7F2]">
                              {item.administrator}
                            </td>
                            <td className="px-3 py-3 font-mono text-[11.5px] text-[#6E778C] tabular-nums dark:text-[#8B919E]">
                              {formatTimestamp(item.timestamp)}
                            </td>
                            <td className="px-4 py-3 text-xs text-[#3E4A63] dark:text-[#C5C9D0]">
                              {item.reason || '—'}
                            </td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                  {auditTotalPages > 1 && (
                    <div className="flex items-center justify-between border-t border-[#D4CCBC] bg-[#F6F2EA] px-4 py-2.5 text-xs text-[#3E4A63] dark:border-[#2C3038] dark:bg-[#141619] dark:text-[#C5C9D0]">
                      <span>
                        Page {auditPage} of {auditTotalPages}
                      </span>
                      <div className="flex items-center gap-1.5">
                        <Button
                          type="button"
                          variant="ghost"
                          disabled={auditPage <= 1}
                          onClick={() => setAuditPage(p => Math.max(1, p - 1))}
                        >
                          Previous
                        </Button>
                        <Button
                          type="button"
                          variant="ghost"
                          disabled={auditPage >= auditTotalPages}
                          onClick={() => setAuditPage(p => Math.min(auditTotalPages, p + 1))}
                        >
                          Next
                        </Button>
                      </div>
                    </div>
                  )}
                </div>
              )}
            </div>
          )}
        </>
      )}

      <PermissionModal
        open={permModalOpen}
        resources={modalResources}
        initialResourceId={permModalResourceId}
        saving={permSaving}
        onClose={() => {
          setPermModalOpen(false);
          setPermModalResourceId(null);
        }}
        onSave={handleSavePermissions}
      />

      <RevokeModal
        open={Boolean(revokeResource)}
        employee={employee}
        resource={revokeResource}
        revoking={revoking}
        onClose={() => setRevokeResource(null)}
        onConfirm={handleConfirmRevoke}
      />
    </div>
  );
}
