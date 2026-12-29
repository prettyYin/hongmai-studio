import { useState, type FormEvent } from "react";
import { LockKeyhole, Search } from "lucide-react";
import { Modal, ModalActions, ModalButton } from "@/components/Modal";
import { useToast } from "@/components/Toast";
import { api } from "@/lib/api";
import { useAuth } from "@/lib/auth";
import { permissionGroups, setPermissionsChecked } from "@/lib/accessFilters";
import { PERMS } from "@/lib/permissions";
import type { PermissionDef, RoleRecord } from "@/types/api";

interface RoleEditorProps {
  role: RoleRecord | null;
  permissions: PermissionDef[];
  onClose: () => void;
  onSaved: () => void;
}

const field = "theme-input w-full h-9 px-3 rounded-xl text-sm";
const checkbox = "size-4 shrink-0 accent-[var(--accent-1)]";

export function RoleEditor({ role, permissions, onClose, onSaved }: RoleEditorProps) {
  const { showToast } = useToast();
  const { can } = useAuth();
  const editable = can(role ? PERMS.RBAC_UPDATE : PERMS.RBAC_CREATE);
  const fixed = role?.code === "super_admin";
  const [code, setCode] = useState(role?.code ?? "");
  const [name, setName] = useState(role?.name ?? "");
  const [description, setDescription] = useState(role?.description ?? "");
  const [selected, setSelected] = useState(() => new Set<string>(
    role?.permissions ?? [PERMS.LIVE_READ, PERMS.MATERIAL_READ, PERMS.ORDER_READ]
  ));
  const [saving, setSaving] = useState(false);
  const [query, setQuery] = useState("");
  const [onlySelected, setOnlySelected] = useState(false);
  const [moduleKey, setModuleKey] = useState("");

  const modules = permissionGroups(permissions, selected, query, onlySelected);
  const active = modules.find(group => group.key === moduleKey) ?? modules[0];
  const allChecked = active?.matches.every(p => selected.has(p.code));
  const limited = active && active.matches.length < active.total;

  function change(items: PermissionDef[], checked: boolean) {
    if (!editable || fixed || saving) return;
    setSelected(previous => setPermissionsChecked(previous, items, checked));
  }

  async function save(event: FormEvent) {
    event.preventDefault();
    if (!editable || saving) return;
    if (!name.trim() || (!role && code.trim().length < 2)) {
      showToast(!name.trim() ? "请填写角色名称" : "角色编码至少需要 2 个字符", "warning");
      return;
    }
    setSaving(true);
    try {
      const payload = {
        name: name.trim(),
        description: description.trim(),
        ...(!fixed && { permission_codes: Array.from(selected) }),
      };
      if (role) await api.patch("/api/v1/rbac/roles/" + role.id, payload);
      else await api.post("/api/v1/rbac/roles", { ...payload, code: code.trim() });
      showToast(role ? "角色已更新" : "已创建新角色", "success");
      onSaved();
    } catch (error) {
      showToast(error instanceof Error ? error.message : "保存角色失败", "error");
    } finally {
      setSaving(false);
    }
  }

  return (
    <Modal open onClose={() => { if (!saving) onClose(); }} maxWidthClass="max-w-3xl"
      title={role ? (editable ? "编辑角色权限" : "查看角色权限") : "新建角色"}>
      <form onSubmit={save} className="space-y-4 [&_button:enabled]:cursor-pointer">
        <div className={"grid gap-3 " + (role ? "sm:grid-cols-[1fr_2fr]" : "grid-cols-2 sm:grid-cols-3")}>
          <label className="min-w-0">
            <span className="block text-xs theme-text-muted mb-1.5">角色名称</span>
            <input aria-label="角色名称" className={field} value={name} maxLength={100} required
              readOnly={!editable} placeholder="输入角色名称" onChange={e => setName(e.target.value)} />
          </label>
          {!role && (
            <label className="min-w-0">
              <span className="block text-xs theme-text-muted mb-1.5">角色编码</span>
              <input aria-label="角色编码" className={field} value={code} required minLength={2} maxLength={64}
                placeholder="如 ops_lead" onChange={e => setCode(e.target.value)} />
            </label>
          )}
          <label className={role ? "min-w-0" : "min-w-0 max-sm:col-span-2"}>
            <span className="block text-xs theme-text-muted mb-1.5">角色描述</span>
            <input aria-label="角色描述" className={field} value={description} maxLength={255} title={description}
              readOnly={!editable} placeholder="选填" onChange={e => setDescription(e.target.value)} />
          </label>
        </div>

        <div className="rounded-2xl overflow-hidden border border-[var(--border-subtle)]">
          <div className="flex items-center justify-between gap-2 p-3 border-b border-[var(--border-subtle)]">
            <label className="relative flex-1 min-w-0 max-w-72">
              <Search size={15} className="absolute top-2.5 left-3 theme-text-muted" />
              <input type="search" aria-label="搜索权限" placeholder="搜索模块或权限"
                className={field + " !pl-9"} value={query} onChange={e => setQuery(e.target.value)}
                onKeyDown={e => { if (e.key === "Enter") e.preventDefault(); }} />
            </label>
            <label className="flex items-center gap-1.5 shrink-0 text-xs cursor-pointer">
              <input type="checkbox" className={checkbox} checked={onlySelected}
                onChange={e => setOnlySelected(e.target.checked)} />仅看已选
            </label>
          </div>
          {active ? (
            <div className="sm:grid sm:grid-cols-[216px_minmax(0,1fr)] sm:grid-rows-1 sm:h-[clamp(210px,calc(90dvh_-_308px),364px)]">
              <div className="hidden sm:block overflow-y-auto bg-[var(--surface-inset)] border-r border-[var(--border-subtle)] p-2 space-y-1"
                role="group" aria-label="权限模块">
                {modules.map(group => (
                  <button key={group.key} type="button" aria-pressed={active.key === group.key}
                    title={group.label} onClick={() => setModuleKey(group.key)}
                    className={"flex w-full items-center gap-1 justify-between rounded-lg py-2.5 px-2.5 text-left text-[13px] cursor-pointer " +
                      (active.key === group.key ? "badge-crimson font-semibold" : "hover:bg-[var(--surface-hover)]")}>
                    <span>{group.label.replace(/^系统配置 · /, "")}</span>
                    <span className="shrink-0 text-xs tabular-nums opacity-75">{group.count}/{group.total}</span>
                  </button>
                ))}
              </div>
              <div className="min-w-0 min-h-0 flex flex-col">
                <select className="sm:hidden theme-select h-9 text-sm rounded-lg mx-3 mt-3 px-2"
                  aria-label="选择权限模块" value={active.key} onChange={e => setModuleKey(e.target.value)}>
                  {modules.map(group => <option value={group.key} key={group.key}>
                    {group.label}（{group.count}/{group.total}）
                  </option>)}
                </select>
                <div className="flex items-center justify-between gap-2 mx-4 py-3 border-b border-[var(--border-subtle)]">
                  <h4 className="hidden sm:block text-sm font-semibold">{active.label}</h4>
                  <span className="sm:hidden text-xs theme-text-muted">{active.matches.length} 项权限</span>
                  {editable && !fixed && (
                    <button type="button" disabled={saving} className="shrink-0 text-xs font-medium theme-text-accent hover:underline cursor-pointer"
                      onClick={() => change(active.matches, !allChecked)}>
                      {limited ? (allChecked ? "取消这 " : "全选这 ") + active.matches.length + " 项"
                        : allChecked ? "清空本模块" : "全选本模块"}
                    </button>
                  )}
                </div>
                <div key={active.key} className="min-h-0 overflow-y-auto max-sm:max-h-[clamp(128px,calc(90dvh_-_480px),256px)] px-2 py-0.5">
                  {active.matches.map(p => (
                    <label key={p.code} title={p.code}
                      className={"flex gap-3 px-2 py-3 sm:py-2 text-sm items-center rounded-lg hover:bg-[var(--surface-hover)] " +
                        (editable && !fixed ? "cursor-pointer" : "")}>
                      <input type="checkbox" className={checkbox} checked={selected.has(p.code)}
                        disabled={!editable || fixed || saving} onChange={e => change([p], e.target.checked)} />
                      {p.name}
                    </label>
                  ))}
                </div>
              </div>
            </div>
          ) : (
            <div className="grid place-content-center text-center text-sm theme-text-muted h-48 sm:h-[clamp(210px,calc(90dvh_-_308px),364px)]">
              {query.trim() ? "没有匹配的权限" : onlySelected ? "还没有选择权限" : "暂无可用权限"}
              {(query.trim() || onlySelected) && <button type="button" className="theme-text-accent mt-2"
                onClick={() => { setQuery(""); setOnlySelected(false); }}>查看全部权限</button>}
            </div>
          )}
        </div>

        <ModalActions>
          <span className="text-xs theme-text-muted tabular-nums mr-auto" aria-live="polite">
            已选 <strong className="theme-text-main">{selected.size}</strong> / {permissions.length}
          </span>
          {fixed && <span className="text-xs theme-text-muted inline-flex items-center gap-1 sm:mr-2 max-sm:order-first max-sm:w-full">
            <LockKeyhole size={13} />超级管理员权限固定
          </span>}
          <ModalButton onClick={onClose} disabled={saving}>{editable ? "取消" : "关闭"}</ModalButton>
          {editable && <ModalButton variant="primary" type="submit" disabled={saving}>
            {saving ? "保存中…" : role ? "保存修改" : "创建角色"}
          </ModalButton>}
        </ModalActions>
      </form>
    </Modal>
  );
}
