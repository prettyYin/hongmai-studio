import { useMemo, useState, type FormEvent } from "react";
import { RotateCcw, Search } from "lucide-react";
import { Modal, ModalActions, ModalButton } from "@/components/Modal";
import { PermissionModuleMobileSelect, PermissionModuleTree } from "@/components/PermissionModuleTree";
import { useToast } from "@/components/Toast";
import { api } from "@/lib/api";
import { buildPermissionTree, findPermissionTreeNode } from "@/lib/accessFilters";
import type { PermissionDef, UserPermissionOverrideItem, UserRecord } from "@/types/api";

interface UserOverrideEditorProps {
  user: UserRecord;
  permissions: PermissionDef[];
  onClose: () => void;
  onSaved: () => void;
}

const field = "theme-input w-full h-9 px-3 rounded-xl text-sm";

export function UserOverrideEditor({ user, permissions, onClose, onSaved }: UserOverrideEditorProps) {
  const { showToast } = useToast();
  const inherited = useMemo(() => new Set(user.inherited_permissions ?? user.permissions ?? []), [user]);
  const [overrides, setOverrides] = useState<Map<string, "allow" | "deny">>(() => {
    const map = new Map<string, "allow" | "deny">();
    for (const ov of user.permission_overrides ?? []) map.set(ov.permission_code, ov.effect);
    return map;
  });
  const [query, setQuery] = useState("");
  const [onlyAuthorized, setOnlyAuthorized] = useState(false);
  const [moduleKey, setModuleKey] = useState("");
  const [saving, setSaving] = useState(false);

  const effectiveSelected = useMemo(() => {
    const set = new Set<string>();
    for (const p of permissions) {
      const state = overrides.get(p.code);
      if (state === "allow" || (state !== "deny" && inherited.has(p.code))) {
        set.add(p.code);
      }
    }
    return set;
  }, [permissions, overrides, inherited]);

  const overrideSet = useMemo(() => new Set(overrides.keys()), [overrides]);

  const sections = useMemo(
    () => buildPermissionTree(permissions, effectiveSelected, query, onlyAuthorized, overrideSet),
    [permissions, effectiveSelected, query, onlyAuthorized, overrideSet]
  );

  const active = findPermissionTreeNode(sections, moduleKey);
  const allowCount = Array.from(overrides.values()).filter(v => v === "allow").length;
  const denyCount = Array.from(overrides.values()).filter(v => v === "deny").length;

  function setState(code: string, state: "inherit" | "allow" | "deny") {
    setOverrides(prev => {
      const next = new Map(prev);
      if (state === "inherit") next.delete(code);
      else next.set(code, state);
      return next;
    });
  }

  async function save(e: FormEvent) {
    e.preventDefault();
    if (saving) return;
    setSaving(true);
    try {
      const payload: UserPermissionOverrideItem[] = Array.from(overrides.entries()).map(([permission_code, effect]) => ({
        permission_code,
        effect,
      }));
      await api.patch(`/api/v1/rbac/users/${user.id}`, { permission_overrides: payload });
      showToast(`已保存「${user.display_name || user.username}」的权限配置`, "success");
      onSaved();
    } catch (err) {
      showToast(err instanceof Error ? err.message : "保存权限失败", "error");
    } finally {
      setSaving(false);
    }
  }

  function renderPermissionRow(p: PermissionDef) {
    const baseAllowed = inherited.has(p.code);
    const state = overrides.get(p.code) ?? "inherit";
    return (
      <div key={p.code} className="flex flex-wrap items-center justify-between gap-2 py-2.5 px-1">
        <div className="min-w-0 flex-1">
          <div className="text-sm font-medium truncate" title={p.code}>{p.name}</div>
          <div className="text-[11px] theme-text-muted">
            默认：{baseAllowed ? <span className="text-[var(--tone-emerald-text)]">已开通</span> : <span>未开通</span>}
          </div>
        </div>
        <div className="inline-flex rounded-lg border border-[var(--border-subtle)] bg-[var(--surface-inset)] p-0.5 text-xs shrink-0">
          {([["inherit", "默认"], ["allow", "允许"], ["deny", "禁止"]] as const).map(([key, label]) => (
            <button key={key} type="button" onClick={() => setState(p.code, key)}
              className={"px-2.5 py-1 rounded-md transition-colors " + (
                state === key
                  ? key === "allow" ? "bg-emerald-600 text-white font-semibold"
                    : key === "deny" ? "bg-rose-600 text-white font-semibold"
                    : "bg-[var(--surface-hover)] text-[var(--text-main)] font-semibold"
                  : "theme-text-muted hover:text-[var(--text-main)]"
              )}>
              {label}
            </button>
          ))}
        </div>
      </div>
    );
  }

  return (
    <Modal open onClose={() => { if (!saving) onClose(); }} maxWidthClass="max-w-3xl"
      title="用户权限">
      <form onSubmit={save} className="space-y-4 [&_button:enabled]:cursor-pointer">
        <div className="rounded-2xl overflow-hidden border border-[var(--border-subtle)]">
          <div className="flex flex-wrap items-center justify-between gap-2 p-3 border-b border-[var(--border-subtle)]">
            <label className="relative flex-1 min-w-0 max-w-64">
              <Search size={15} className="absolute top-2.5 left-3 theme-text-muted" />
              <input type="search" placeholder="搜索模块或权限" className={field + " !pl-9"}
                value={query} onChange={e => setQuery(e.target.value)}
                onKeyDown={e => { if (e.key === "Enter") e.preventDefault(); }} />
            </label>
            <div className="flex items-center gap-3 text-xs">
              <label className="flex items-center gap-1.5 cursor-pointer">
                <input type="checkbox" className="size-4 accent-[var(--accent-1)]" checked={onlyAuthorized} onChange={e => setOnlyAuthorized(e.target.checked)} />
                已授权
              </label>
              {overrides.size > 0 && (
                <button type="button" onClick={() => setOverrides(new Map())}
                  className="inline-flex items-center gap-1 theme-text-muted hover:text-[var(--text-main)]">
                  <RotateCcw size={13} /> 恢复默认
                </button>
              )}
            </div>
          </div>

          {active ? (
            <div className="sm:grid sm:grid-cols-[220px_minmax(0,1fr)] sm:h-[clamp(240px,calc(90dvh_-_290px),400px)]">
              <PermissionModuleTree
                sections={sections}
                activeKey={active.key}
                onSelect={setModuleKey}
                forceExpandAll={Boolean(query.trim())}
              />
              <div className="min-w-0 min-h-0 flex flex-col">
                <PermissionModuleMobileSelect
                  sections={sections}
                  activeKey={active.key}
                  onSelect={setModuleKey}
                />
                <div className="mx-4 py-2.5 border-b border-[var(--border-subtle)] text-sm font-semibold">{active.fullLabel}</div>
                <div className="min-h-0 overflow-y-auto px-3 max-sm:max-h-[clamp(160px,calc(90dvh_-_460px),280px)]">
                  {active.children.length > 0 ? (
                    active.children.map(child => (
                      <div key={child.key} className="mb-1 last:mb-0">
                        <div className="sticky top-0 z-10 bg-[var(--surface)]/95 backdrop-blur-sm px-1 py-1.5 text-xs font-semibold theme-text-muted border-b border-[var(--border-subtle)]">
                          {child.label}
                        </div>
                        <div className="divide-y divide-[var(--border-subtle)]/50">
                          {child.matches.map(renderPermissionRow)}
                        </div>
                      </div>
                    ))
                  ) : (
                    <div className="divide-y divide-[var(--border-subtle)]/50">
                      {active.matches.map(renderPermissionRow)}
                    </div>
                  )}
                </div>
              </div>
            </div>
          ) : (
            <div className="grid place-content-center text-center h-40 text-sm theme-text-muted">
              {query.trim() ? "没有匹配的权限" : onlyAuthorized ? "当前没有已授权的权限" : "暂无可用权限"}
              {(query.trim() || onlyAuthorized) && (
                <button type="button" className="theme-text-accent mt-2"
                  onClick={() => { setQuery(""); setOnlyAuthorized(false); }}>
                  查看全部权限
                </button>
              )}
            </div>
          )}
        </div>

        <ModalActions>
          <span className="text-xs theme-text-muted tabular-nums mr-auto">
            已授权 <strong className="theme-text-main">{effectiveSelected.size}</strong> 项
            {(allowCount > 0 || denyCount > 0) && (
              <>
                {" · "}
                {allowCount > 0 && <span className="text-[var(--tone-emerald-text)] font-semibold">允许 +{allowCount}</span>}
                {allowCount > 0 && denyCount > 0 && " "}
                {denyCount > 0 && <span className="text-[var(--tone-rose-text)] font-semibold">禁止 −{denyCount}</span>}
              </>
            )}
          </span>
          <ModalButton onClick={onClose} disabled={saving}>取消</ModalButton>
          <ModalButton variant="primary" type="submit" disabled={saving}>
            {saving ? "保存中…" : "保存"}
          </ModalButton>
        </ModalActions>
      </form>
    </Modal>
  );
}
