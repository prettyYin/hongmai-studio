import React, { useCallback, useEffect, useState } from "react";
import { Eye, KeyRound, LockKeyhole, Pencil, Plus, Power, RefreshCw, Search, ShieldCheck, Trash2, UserPlus, Users } from "lucide-react";
import { Pagination } from "@/components/Pagination";
import { DEFAULT_PAGE_SIZE, pageCount } from "@/lib/pagination";
import { FilterActions } from "@/components/FilterActions";
import { RoleEditor } from "@/components/RoleEditor";
import { useConfirm } from "@/components/ConfirmDialog";
import { GlassCard } from "@/components/GlassCard";
import { Modal, ModalFormActions } from "@/components/Modal";
import { PasswordInput } from "@/components/PasswordInput";
import { PermissionGate } from "@/components/PermissionGate";
import { StatusBadge } from "@/components/StatusBadge";
import { UserAvatar } from "@/components/UserAvatar";
import { useToast } from "@/components/Toast";
import { initialRoles, initialUsers, matchRole, matchUser } from "@/lib/accessFilters";
import type { RoleFilter, UserFilter } from "@/lib/accessFilters";
import { api, unwrapList } from "@/lib/api";
import { useAuth } from "@/lib/auth";
import { formatDateTime } from "@/lib/format";
import { PERMISSION_MODULE_LABELS, PERMS } from "@/lib/permissions";
import type { BrandItem, PaginatedResponse, PermissionDef, RoleRecord, UserRecord } from "@/types/api";

const selectStyle = "theme-select rounded-xl text-sm h-9 px-2 max-w-full";

// The user API is paginated. Filters and role membership counts need the complete set.
async function loadUsers() {
  const users: UserRecord[] = [];
  for (let page = 1; ; page++) {
    const response = await api.get<UserRecord[] | PaginatedResponse<UserRecord>>(
      "/api/v1/rbac/users", { page, page_size: 100 }
    );
    const { items, total } = unwrapList(response);
    users.push(...items);
    if (users.length >= total || !items.length) return users;
  }
}

export function AdminUsersRolesPage() {
  const { showToast } = useToast();
  const confirm = useConfirm();
  const { user: currentUser, can } = useAuth();
  const [userFilter, setUserFilter] = useState(initialUsers);
  const [roleFilter, setRoleFilter] = useState(initialRoles);
  const [expanded, setExpanded] = useState({ users: false, roles: false });
  const [pages, setPages] = useState({ users: 1, roles: 1 });
  const [sizes, setSizes] = useState({ users: DEFAULT_PAGE_SIZE, roles: DEFAULT_PAGE_SIZE });
  const [tab, setTab] = useState<"users" | "roles">("users");

  const [users, setUsers] = useState<UserRecord[]>([]);
  const [roles, setRoles] = useState<RoleRecord[]>([]);
  const [permissions, setPermissions] = useState<PermissionDef[]>([]);
  const [brands, setBrands] = useState<BrandItem[]>([]);
  const [loading, setLoading] = useState(true);

  // Create / Edit user modal
  const [userModalOpen, setUserModalOpen] = useState(false);
  const [editingUser, setEditingUser] = useState<UserRecord | null>(null);
  const [username, setUsername] = useState("");
  const [displayName, setDisplayName] = useState("");
  const [password, setPassword] = useState("");
  const [userActive, setUserActive] = useState(true);
  const [selectedRoleCodes, setSelectedRoleCodes] = useState<string[]>(["operation_specialist"]);
  const [selectedBrandIds, setSelectedBrandIds] = useState<number[]>([]);
  const [savingUser, setSavingUser] = useState(false);
  const [rowBusyId, setRowBusyId] = useState<number | null>(null);

  // Role modal
  const [roleModalOpen, setRoleModalOpen] = useState(false);
  const [editingRole, setEditingRole] = useState<RoleRecord | null>(null);

  const loadAll = useCallback(async () => {
    setLoading(true);
    try {
      const [uRes, rRes, pRes, bRes] = await Promise.all([
        loadUsers(),
        api.get<RoleRecord[] | { items: RoleRecord[]; total: number }>("/api/v1/rbac/roles"),
        api.get<PermissionDef[] | { items: PermissionDef[]; total: number }>(
          "/api/v1/rbac/permissions"
        ),
        api
          .get<BrandItem[] | { items: BrandItem[]; total: number }>("/api/v1/brands")
          .catch(() => [] as BrandItem[]),
      ]);
      setUsers(uRes);
      setRoles(unwrapList(rRes).items);
      setPermissions(unwrapList(pRes).items);
      setBrands(unwrapList(bRes).items);
    } catch (err) {
      showToast(err instanceof Error ? err.message : "加载用户与角色失败", "error");
    } finally {
      setLoading(false);
    }
  }, [showToast]);

  useEffect(() => {
    void loadAll();
  }, [loadAll]);

  const openCreateUser = () => {
    setEditingUser(null);
    setUsername("");
    setDisplayName("");
    setPassword("");
    setUserActive(true);
    setSelectedRoleCodes(["operation_specialist"]);
    setSelectedBrandIds(brands.length === 1 ? [brands[0].id] : []);
    setUserModalOpen(true);
  };

  const openEditUser = (u: UserRecord) => {
    setEditingUser(u);
    setUsername(u.username);
    setDisplayName(u.display_name);
    setPassword("");
    setUserActive(u.is_active);
    setSelectedRoleCodes(u.roles || []);
    setSelectedBrandIds(
      u.brand_ids && u.brand_ids.length > 0
        ? u.brand_ids
        : (u.brands || []).map((b) => b.id)
    );
    setUserModalOpen(true);
  };

  const toggleRoleCode = (code: string) => {
    setSelectedRoleCodes((prev) =>
      prev.includes(code) ? prev.filter((c) => c !== code) : [...prev, code]
    );
  };

  const toggleBrandId = (brandId: number) => {
    setSelectedBrandIds((prev) =>
      prev.includes(brandId) ? prev.filter((id) => id !== brandId) : [...prev, brandId]
    );
  };

  const handleSaveUser = async (e: React.FormEvent) => {
    e.preventDefault();
    setSavingUser(true);
    try {
      const roleIds = roles
        .filter((r) => selectedRoleCodes.includes(r.code))
        .map((r) => r.id);

      if (editingUser) {
        const patchPayload: Record<string, unknown> = {
          display_name: displayName.trim() || undefined,
          role_codes: selectedRoleCodes,
          role_ids: roleIds,
          brand_ids: selectedBrandIds,
        };
        if (userActive !== editingUser.is_active) {
          patchPayload.is_active = userActive;
        }
        if (password.trim()) {
          patchPayload.password = password.trim();
        }
        await api.patch(`/api/v1/rbac/users/${editingUser.id}`, patchPayload);
        showToast("用户信息已更新", "success");
      } else {
        if (!username.trim()) {
          showToast("请填写登录用户名", "warning");
          setSavingUser(false);
          return;
        }
        const createPayload: Record<string, unknown> = {
          username: username.trim(),
          display_name: displayName.trim() || username.trim(),
          is_active: userActive,
          role_codes: selectedRoleCodes,
          role_ids: roleIds,
          brand_ids: selectedBrandIds,
        };
        if (password.trim()) {
          createPayload.password = password.trim();
        }
        await api.post("/api/v1/rbac/users", createPayload);
        showToast("已创建运营账号", "success");
      }
      setUserModalOpen(false);
      await loadAll();
    } catch (err) {
      showToast(err instanceof Error ? err.message : "保存用户失败", "error");
    } finally {
      setSavingUser(false);
    }
  };

  const handleToggleUserActive = async (u: UserRecord) => {
    if (u.id === currentUser?.id && u.is_active) {
      showToast("不能停用当前登录账号", "warning");
      return;
    }
    setRowBusyId(u.id);
    try {
      await api.patch(`/api/v1/rbac/users/${u.id}`, { is_active: !u.is_active });
      showToast(`已${u.is_active ? "停用" : "启用"}用户「${u.display_name || u.username}」`, "success");
      await loadAll();
    } catch (err) {
      showToast(err instanceof Error ? err.message : "切换用户状态失败", "error");
    } finally {
      setRowBusyId(null);
    }
  };

  const handleDeleteUser = async (u: UserRecord) => {
    if (u.id === currentUser?.id) {
      showToast("不能删除当前登录账号", "warning");
      return;
    }
    const ok = await confirm({
      title: "删除用户确认",
      message: `确定要删除用户「${u.display_name || u.username}」(${u.username}) 吗？删除后该账号将禁止登录并从用户列表中移除。`,
      confirmText: "确认删除",
      tone: "danger",
    });
    if (!ok) {
      return;
    }
    setRowBusyId(u.id);
    try {
      await api.delete(`/api/v1/rbac/users/${u.id}`);
      showToast("用户已删除", "success");
      await loadAll();
    } catch (err) {
      showToast(err instanceof Error ? err.message : "删除用户失败", "error");
    } finally {
      setRowBusyId(null);
    }
  };

  const definitions = new Map(permissions.map(p => [p.code, p]));
  const modules = Array.from(new Set(permissions.map(p => p.module)));
  const matchingUsers = users.filter(user => matchUser(user, userFilter));
  const matchingRoles = roles.filter(role => matchRole(role, roleFilter, definitions));
  const memberCount = new Map<string, number>();
  for (const user of users) {
    for (const role of user.roles) memberCount.set(role, (memberCount.get(role) ?? 0) + 1);
  }
  const showingUsers = tab === "users";
  const currentFilter = showingUsers ? userFilter : roleFilter;
  const filtered = Object.values(currentFilter).some(Boolean);
  const resultCount = showingUsers ? matchingUsers.length : matchingRoles.length;
  const pageSize = sizes[tab];
  const totalPages = pageCount(resultCount, pageSize);
  const activePage = Math.min(pages[tab], totalPages);
  const start = (activePage - 1) * pageSize;
  const pageUsers = matchingUsers.slice(start, start + pageSize);
  const pageRoles = matchingRoles.slice(start, start + pageSize);
  const canEditRole = can(PERMS.RBAC_UPDATE);

  function updateUsers(change: Partial<UserFilter>) {
    setUserFilter(prev => ({ ...prev, ...change }));
    setPages(prev => ({ ...prev, users: 1 }));
  }
  function updateRoles(change: Partial<RoleFilter>) {
    setRoleFilter(prev => ({ ...prev, ...change }));
    setPages(prev => ({ ...prev, roles: 1 }));
  }
  function resetFilter() {
    if (showingUsers) updateUsers(initialUsers);
    else updateRoles(initialRoles);
  }
  function openRole(role: RoleRecord | null) {
    setEditingRole(role);
    setRoleModalOpen(true);
  }

  const resolveUserBrands = (u: UserRecord) => {
    if (u.brands && u.brands.length > 0) return u.brands;
    if (u.brand_ids && u.brand_ids.length > 0) {
      return brands.filter((b) => u.brand_ids?.includes(b.id));
    }
    return [];
  };

  const resolveRoleName = (code: string) => {
    return roles.find((r) => r.code === code)?.name || code;
  };

  return (
    <div className="space-y-5 theme-text-main [&_button:enabled]:cursor-pointer">
      <div data-tour="users-header" className="flex items-center gap-2 flex-wrap">
        <h1 className="mr-auto font-extrabold text-xl sm:text-2xl">用户与权限</h1>
        <button type="button" aria-label="刷新" title="刷新" disabled={loading} onClick={() => void loadAll()}
          className="inline-flex items-center justify-center gap-1.5 rounded-xl theme-btn-secondary px-3.5 py-2 text-sm disabled:opacity-60 max-sm:w-9 max-sm:!px-0">
          <RefreshCw size={16} className={loading ? "animate-spin" : ""} /><span className="max-sm:hidden">刷新</span>
        </button>
        <PermissionGate perm={PERMS.RBAC_CREATE}>
          <button type="button" onClick={showingUsers ? openCreateUser : () => openRole(null)}
            disabled={loading}
            className="inline-flex items-center gap-1.5 px-3.5 py-2 rounded-xl theme-btn-primary text-sm font-semibold disabled:opacity-60">
            {showingUsers ? <><UserPlus size={16} />新增用户</> : <><Plus size={16} />新建角色</>}
          </button>
        </PermissionGate>
      </div>

      <div className="flex items-center gap-3 flex-wrap justify-between">
        <div data-tour="users-tabs" className="glass-panel inline-flex gap-1 p-1 rounded-2xl max-sm:w-full">
          {([["users", "用户列表", Users], ["roles", "角色权限", ShieldCheck]] as const).map(([key, label, Icon]) => (
            <button key={key} type="button" onClick={() => setTab(key)} aria-pressed={tab === key}
              className={"flex items-center justify-center gap-1.5 h-9 px-4 rounded-xl text-sm font-semibold max-sm:flex-1 " +
                (tab === key ? "bg-[var(--accent-1)] text-[var(--text-on-accent)] shadow-sm"
                  : "theme-text-muted hover:text-[var(--text-main)]")}>
              <Icon size={16} />{label}
              {tab === key && !loading && (
                <span className="px-1.5 text-[11px] tabular-nums rounded-full bg-white/20">{resultCount}</span>
              )}
            </button>
          ))}
        </div>
        <div className="flex grow justify-end items-center gap-2 min-w-0 max-sm:w-full">
          <label className="relative flex-1 min-w-0 sm:basis-44 sm:max-w-60">
            <Search size={15} className="absolute left-3 top-2.5 theme-text-muted" />
            <input type="search" value={currentFilter.search} className="w-full theme-input rounded-xl text-sm h-9 pl-9 pr-3"
              aria-label={showingUsers ? "搜索用户" : "搜索角色"}
              placeholder={showingUsers ? "搜索用户名或昵称" : "搜索角色或权限"}
              onChange={e => showingUsers ? updateUsers({ search: e.target.value }) : updateRoles({ search: e.target.value })} />
          </label>
          <FilterActions controls="admin-filters" expanded={expanded[tab]}
            onExpand={open => setExpanded(prev => ({ ...prev, [tab]: open }))}
            filtered={filtered} onReset={resetFilter} />
        </div>
      </div>
      <div id="admin-filters" hidden={!expanded[tab]}>
        <div className="flex flex-wrap items-center gap-2">
          {showingUsers ? <>
            <select className={selectStyle} aria-label="分配角色" value={userFilter.role}
              onChange={e => updateUsers({ role: e.target.value })}>
              <option value="">全部角色</option>
              {roles.map(role => <option value={role.code} key={role.id}>{role.name}</option>)}
            </select>
            <select className={selectStyle} aria-label="所属品牌" value={userFilter.brand}
              onChange={e => updateUsers({ brand: e.target.value })}>
              <option value="">全部品牌</option>
              {brands.map(brand => <option value={brand.id} key={brand.id}>{brand.name}</option>)}
              <option value="none">未分配品牌</option>
            </select>
            <select className={selectStyle} aria-label="用户状态" value={userFilter.status}
              onChange={e => updateUsers({ status: e.target.value })}>
              <option value="">全部状态</option>
              <option value="active">正常</option>
              <option value="inactive">已停用</option>
            </select>
          </> : <>
            <select className={selectStyle} aria-label="角色类型" value={roleFilter.type}
              onChange={e => updateRoles({ type: e.target.value })}>
              <option value="">全部类型</option>
              <option value="system">系统内置</option>
              <option value="custom">自定义</option>
            </select>
            <select className={selectStyle} aria-label="权限模块" value={roleFilter.module}
              onChange={e => updateRoles({ module: e.target.value })}>
              <option value="">全部权限模块</option>
              {modules.map(module => <option key={module} value={module}>{PERMISSION_MODULE_LABELS[module] || module}</option>)}
            </select>
          </>}
        </div>
      </div>

      <div data-tour="users-content">
      {loading && !resultCount ? (
        <GlassCard className="p-10 text-sm theme-text-muted text-center">加载中…</GlassCard>
      ) : !resultCount ? (
        <GlassCard className="p-10 text-center text-sm theme-text-muted" role="status">
          {filtered ? (showingUsers ? "没有匹配的用户" : "没有匹配的角色") : (showingUsers ? "暂无用户" : "暂无角色")}
          {filtered && <button type="button" className="theme-text-accent block mx-auto mt-2" onClick={resetFilter}>清空筛选</button>}
        </GlassCard>
      ) : showingUsers ? (
        <GlassCard className="overflow-hidden">
          <div className="overflow-x-auto">
            <table className="w-full text-left border-collapse max-md:block">
              <thead className="max-md:hidden">
                <tr className="theme-table-head text-xs whitespace-nowrap">
                  <th className="py-3.5 px-4 font-semibold">用户</th>
                  <th className="py-3.5 px-4 font-semibold">分配角色</th>
                  <th className="py-3.5 px-4 font-semibold">所属品牌</th>
                  <th className="py-3.5 px-4 font-semibold">状态</th>
                  <th className="py-3.5 px-4 font-semibold">最近登录</th>
                  <th className="py-3.5 px-4 font-semibold text-right">操作</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-[var(--border-subtle)] text-sm max-md:block">
                {pageUsers.map((u) => {
                  const userBrands = resolveUserBrands(u);
                  const isUserSuper = u.roles.includes("super_admin");
                  return (
                    <tr key={u.id} className="hover:bg-[var(--surface-hover)] transition-colors max-md:grid max-md:grid-cols-[minmax(0,1fr)_auto] max-md:p-4 max-md:gap-3">
                      <td className="md:px-4 md:py-3">
                        <div className="flex gap-2.5 items-center">
                          <UserAvatar avatarUrl={u.avatar_url} name={u.display_name || u.username} size="sm" />
                          <div className="min-w-0">
                            <div className="truncate max-w-44 font-medium" title={u.display_name}>{u.display_name || u.username}</div>
                            {u.display_name && u.display_name !== u.username &&
                              <div className="text-xs theme-text-muted truncate max-w-44" title={u.username}>{u.username}</div>}
                          </div>
                        </div>
                      </td>
                      <td className="md:py-3.5 md:px-4 max-md:col-span-2">
                        <div className="flex flex-wrap gap-1.5">
                          {u.roles.length ? u.roles.map((r) => (
                            <StatusBadge key={r} variant="amber">
                              {resolveRoleName(r)}
                            </StatusBadge>
                          )) : <span className="text-xs theme-text-muted">未分配角色</span>}
                        </div>
                      </td>
                      <td className="md:py-3.5 md:px-4 max-md:col-span-2">
                        <div className="flex flex-wrap gap-1.5">
                          {userBrands.length > 0 ? (
                            userBrands.map((b) => (
                              <span
                                key={b.id}
                                className="inline-flex items-center gap-1.5 text-xs px-2 py-0.5 rounded-full border border-[var(--border-subtle)] bg-[var(--surface)] text-[var(--text-main)]"
                              >
                                <span
                                  className="w-2 h-2 rounded-full shrink-0"
                                  style={{
                                    backgroundColor: b.accent_color || "var(--accent-1)",
                                  }}
                                />
                                {b.name}
                              </span>
                            ))
                          ) : isUserSuper ? (
                            <StatusBadge variant="sky">全部品牌</StatusBadge>
                          ) : (
                            <span className="text-xs text-[var(--text-muted)]">未分配</span>
                          )}
                        </div>
                      </td>
                      <td className="md:py-3.5 md:px-4 max-md:row-start-1 max-md:col-start-2 max-md:self-center max-md:justify-self-end">
                        <StatusBadge variant={u.is_active ? "emerald" : "rose"}>
                          {u.is_active ? "正常" : "已停用"}
                        </StatusBadge>
                      </td>
                      <td className="md:py-3.5 md:px-4 text-xs text-[var(--text-muted)] max-md:col-span-2">
                        <span className="md:hidden">最近登录 </span>{formatDateTime(u.last_login_at)}
                      </td>
                      <td className="md:py-3.5 md:px-4 text-right whitespace-nowrap max-md:col-span-2">
                        <div className="inline-flex items-center gap-1.5">
                          <PermissionGate perm={PERMS.RBAC_UPDATE}>
                            <button
                              type="button"
                              onClick={() => openEditUser(u)}
                              className="inline-flex items-center gap-1 px-3 py-1.5 rounded-lg text-xs theme-btn-secondary cursor-pointer"
                            >
                              <KeyRound className="w-3.5 h-3.5" />
                              编辑
                            </button>
                          </PermissionGate>
                          {!isUserSuper &&
                            (u.is_active ? (
                              <PermissionGate perm={PERMS.RBAC_UPDATE}>
                                <button
                                  type="button"
                                  disabled={rowBusyId === u.id || u.id === currentUser?.id}
                                  onClick={() => void handleToggleUserActive(u)}
                                  title={
                                    u.id === currentUser?.id ? "不能停用当前登录账号" : "停用该用户"
                                  }
                                  className="inline-flex items-center gap-1 px-3 py-1.5 rounded-lg text-xs border border-[var(--badge-amber-border)] bg-[var(--badge-amber-bg)] text-[var(--tone-amber-text)] hover:brightness-105 disabled:opacity-45 cursor-pointer"
                                >
                                  <Power className="w-3.5 h-3.5" />
                                  停用
                                </button>
                              </PermissionGate>
                            ) : (
                              <>
                                <PermissionGate perm={PERMS.RBAC_UPDATE}>
                                  <button
                                    type="button"
                                    disabled={rowBusyId === u.id}
                                    onClick={() => void handleToggleUserActive(u)}
                                    className="inline-flex items-center gap-1 px-3 py-1.5 rounded-lg text-xs border border-[var(--badge-emerald-border)] bg-[var(--badge-emerald-bg)] text-[var(--tone-emerald-text)] hover:brightness-105 disabled:opacity-45 cursor-pointer"
                                  >
                                    <Power className="w-3.5 h-3.5" />
                                    启用
                                  </button>
                                </PermissionGate>
                                <PermissionGate perm={PERMS.RBAC_DELETE}>
                                  <button
                                    type="button"
                                    disabled={rowBusyId === u.id || u.id === currentUser?.id}
                                    onClick={() => void handleDeleteUser(u)}
                                    className="inline-flex items-center gap-1 px-3 py-1.5 rounded-lg text-xs border border-[var(--badge-rose-border)] bg-[var(--badge-rose-bg)] text-[var(--tone-rose-text)] hover:brightness-105 disabled:opacity-45 cursor-pointer"
                                  >
                                    <Trash2 className="w-3.5 h-3.5" />
                                    删除
                                  </button>
                                </PermissionGate>
                              </>
                            ))}
                        </div>
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        </GlassCard>
      ) : (
        <GlassCard className="overflow-hidden">
          <table className="w-full text-sm text-left max-md:block">
            <thead className="theme-table-head text-xs max-md:hidden">
              <tr>
                <th className="py-3.5 px-5 font-semibold">角色</th>
                <th className="px-3 font-semibold">类型</th>
                <th className="px-3 font-semibold text-center">成员数</th>
                <th className="px-3 font-semibold text-center">权限数</th>
                <th className="px-5 font-semibold text-right">操作</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-[var(--border-subtle)] max-md:block">
              {pageRoles.map(role => (
                <tr key={role.id} className="hover:bg-[var(--surface-hover)] transition-colors max-md:grid max-md:grid-cols-[auto_1fr_auto] max-md:items-center max-md:gap-3 max-md:p-4">
                  <td className="md:px-5 md:py-3.5 max-md:col-span-2">
                    <div className="flex gap-3 items-center">
                      <div className="size-9 rounded-xl grid place-items-center shrink-0 bg-[var(--surface)] border border-[var(--border-subtle)] theme-text-muted">
                        {role.code === "super_admin" ? <LockKeyhole size={16} /> : <ShieldCheck size={18} />}
                      </div>
                      <div className="min-w-0">
                        <div className="font-semibold truncate md:max-w-56 xl:max-w-sm" title={role.name + " · " + role.code}>{role.name}</div>
                        <div className="text-xs mt-1 truncate theme-text-muted md:max-w-56 xl:max-w-sm" title={role.description || role.code}>
                          {role.description || role.code}
                        </div>
                      </div>
                    </div>
                  </td>
                  <td className="md:px-3 max-md:justify-self-end">
                    <StatusBadge variant={role.is_system ? "slate" : "sky"}>{role.is_system ? "系统内置" : "自定义"}</StatusBadge>
                  </td>
                  <td className="md:px-3 md:text-center tabular-nums max-md:text-xs">
                    <span className="md:hidden theme-text-muted">成员 </span>{memberCount.get(role.code) ?? 0}
                  </td>
                  <td className="md:px-3 md:text-center tabular-nums max-md:text-xs">
                    <span className="md:hidden theme-text-muted">权限 </span>{role.permissions.length}
                  </td>
                  <td className="md:px-5 text-right whitespace-nowrap">
                    <button type="button" className="inline-flex items-center gap-1.5 theme-btn-secondary rounded-lg text-xs px-3 py-1.5"
                      aria-label={(canEditRole ? "编辑权限 " : "查看权限 ") + role.name} onClick={() => openRole(role)}>
                      {canEditRole ? <Pencil size={14} /> : <Eye size={14} />}
                      {canEditRole ? "编辑权限" : "查看权限"}
                    </button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </GlassCard>
      )}
      {resultCount > 0 && <Pagination name={showingUsers ? "用户" : "角色"} page={activePage} pageSize={pageSize}
        total={resultCount} loading={loading} onChange={(page, size) => {
          setPages(prev => ({ ...prev, [tab]: page }));
          setSizes(prev => ({ ...prev, [tab]: size }));
        }} />}
      </div>

      {/* User Modal */}
      <Modal
        open={userModalOpen}
        onClose={() => setUserModalOpen(false)}
        title={editingUser ? `编辑用户 · ${editingUser.username}` : "创建运营用户"}
      >
        <form onSubmit={handleSaveUser} className="space-y-4">
          {!editingUser && (
            <div>
              <label className="block text-xs text-[var(--text-muted)] mb-1">
                登录用户名 *
              </label>
              <input
                type="text"
                value={username}
                onChange={(e) => setUsername(e.target.value)}
                className="w-full px-3.5 py-2 rounded-xl theme-input text-sm"
              />
            </div>
          )}
          <div>
            <label className="block text-xs text-[var(--text-muted)] mb-1">用户昵称</label>
            <input
              type="text"
              value={displayName}
              onChange={(e) => setDisplayName(e.target.value)}
              className="w-full px-3.5 py-2 rounded-xl theme-input text-sm"
            />
          </div>
          <div>
            <label className="block text-xs text-[var(--text-muted)] mb-1">
              {editingUser ? "重置密码（留空不修改）" : "初始密码（非必填）"}
            </label>
            <PasswordInput
              value={password}
              onChange={(e) => setPassword(e.target.value)}
              autoComplete="new-password"
              placeholder={undefined}
            />
          </div>
          <div>
            <label className="block text-xs text-[var(--text-muted)] mb-1.5">
              分配角色（超级管理员仅限唯一账号，不可分配给其他用户）
            </label>
            <div className="flex flex-wrap gap-2">
              {roles
                .filter((r) => {
                  const editingIsSuper = Boolean(editingUser?.roles?.includes("super_admin"));
                  return editingIsSuper ? true : r.code !== "super_admin";
                })
                .map((r) => {
                  const checked = selectedRoleCodes.includes(r.code);
                  const lockedSuper =
                    Boolean(editingUser?.roles?.includes("super_admin")) &&
                    r.code === "super_admin";
                  return (
                    <label
                      key={r.id}
                      className={`flex items-center gap-1.5 px-3 py-1.5 rounded-xl border text-xs transition-colors ${
                        lockedSuper ? "opacity-75 cursor-not-allowed" : "cursor-pointer"
                      } ${
                        checked
                          ? "badge-crimson"
                          : "bg-[var(--surface)] border-[var(--border-subtle)] text-[var(--text-muted)] hover:text-[var(--text-main)]"
                      }`}
                    >
                      <input
                        type="checkbox"
                        checked={checked}
                        disabled={lockedSuper}
                        onChange={() => toggleRoleCode(r.code)}
                        className="accent-[var(--accent-1)]"
                      />
                      {r.name} ({r.code})
                    </label>
                  );
                })}
            </div>
          </div>

          <div>
            <label className="block text-xs text-[var(--text-muted)] mb-1.5">
              所属品牌（多品牌数据隔离，super_admin 默认拥有全部品牌权限）
            </label>
            {brands.length === 0 ? (
              <div className="text-xs text-[var(--text-muted)] px-3 py-2 rounded-xl bg-[var(--surface-inset)] border border-[var(--border-subtle)]">
                暂无可选品牌，请先在「品牌与商品」中添加品牌
              </div>
            ) : (
              <div className="flex flex-wrap gap-2">
                {brands.map((b) => {
                  const checked = selectedBrandIds.includes(b.id);
                  return (
                    <label
                      key={b.id}
                      className={`flex items-center gap-1.5 px-3 py-1.5 rounded-xl border text-xs cursor-pointer transition-colors ${
                        checked
                          ? "badge-sky"
                          : "bg-[var(--surface)] border-[var(--border-subtle)] text-[var(--text-muted)] hover:text-[var(--text-main)]"
                      }`}
                    >
                      <input
                        type="checkbox"
                        checked={checked}
                        onChange={() => toggleBrandId(b.id)}
                        className="accent-[var(--accent-1)]"
                      />
                      <span
                        className="w-2.5 h-2.5 rounded-full shrink-0"
                        style={{ backgroundColor: b.accent_color || "var(--accent-1)" }}
                      />
                      <span>{b.name}</span>
                      {!b.is_active && (
                        <span className="text-[10px] opacity-70">(停用)</span>
                      )}
                    </label>
                  );
                })}
              </div>
            )}
          </div>

          <label
            className={`flex items-center gap-2 text-sm text-[var(--text-main)] ${
              editingUser?.roles?.includes("super_admin")
                ? "opacity-75 cursor-not-allowed"
                : "cursor-pointer"
            }`}
          >
            <input
              type="checkbox"
              checked={userActive}
              disabled={Boolean(editingUser?.roles?.includes("super_admin"))}
              onChange={(e) => setUserActive(e.target.checked)}
              className="accent-[var(--accent-1)]"
            />
            允许该账号登录系统
          </label>
          <ModalFormActions onCancel={() => setUserModalOpen(false)} submitDisabled={savingUser}>
            {savingUser ? "保存中..." : "保存用户"}
          </ModalFormActions>
        </form>
      </Modal>

      {roleModalOpen && <RoleEditor role={editingRole} permissions={permissions}
        onClose={() => setRoleModalOpen(false)}
        onSaved={() => { setRoleModalOpen(false); void loadAll(); }} />}
    </div>
  );
}
