import { useMemo, useState, type FormEvent } from "react";
import { RotateCcw, Search } from "lucide-react";
import { Modal, ModalActions, ModalButton } from "@/components/Modal";
import { useToast } from "@/components/Toast";
import { api } from "@/lib/api";
import { PERMISSION_MODULE_LABELS } from "@/lib/permissions";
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
  const [onlyOverrides, setOnlyOverrides] = useState(false);
  const [moduleKey, setModuleKey] = useState("");
  const [saving, setSaving] = useState(false);

  const groups = useMemo(() => {
    const kw = query.trim().toLowerCase();
    const byMod = new Map<string, PermissionDef[]>();
    for (const p of permissions) {
      const key = p.module || "other";
      if (!byMod.has(key)) byMod.set(key, []);
      byMod.get(key)!.push(p);
    }
    return Array.from(byMod, ([key, items]) => {
      const label = PERMISSION_MODULE_LABELS[key] || key;
      const matches = items.filter(p =>
        (!onlyOverrides || overrides.has(p.code)) &&
        (!kw || [label, p.name, p.code].some(v => v.toLowerCase().includes(kw)))
      );
      const ovCount = items.filter(p => overrides.has(p.code)).length;
      return { key, label, matches, ovCount, total: items.length };
    }).filter(g => g.matches.length);
  }, [permissions, overrides, query, onlyOverrides]);

  const active = groups.find(g => g.key === moduleKey) ?? groups[0];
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
      showToast(`已保存「${user.display_name || user.username}」的个人权限微调`, "success");
      onSaved();
    } catch (err) {
      showToast(err instanceof Error ? err.message : "保存微调失败", "error");
    } finally {
      setSaving(false);
    }
  }

  return (
    <Modal open onClose={() => { if (!saving) onClose(); }} maxWidthClass="max-w-3xl"
      title={`个人权限微调 · ${user.display_name || user.username}`}>
      <form onSubmit={save} className="space-y-4 [&_button:enabled]:cursor-pointer">
        <p className="text-xs theme-text-muted leading-relaxed">
          公式：<span className="theme-text-main font-medium">（角色权限 ∩ 平台上限 ∩ 品牌上限）∪ 单独允许 − 单独禁止</span>。
          默认保持「继承」即可；仅对该账号做例外放行或收回时再切换。
        </p>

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
                <input type="checkbox" className="size-4 accent-[var(--accent-1)]" checked={onlyOverrides} onChange={e => setOnlyOverrides(e.target.checked)} />
                仅看已微调
              </label>
              {overrides.size > 0 && (
                <button type="button" onClick={() => setOverrides(new Map())}
                  className="inline-flex items-center gap-1 theme-text-muted hover:text-[var(--text-main)]">
                  <RotateCcw size={13} /> 清空微调
                </button>
              )}
            </div>
          </div>

          {active ? (
            <div className="sm:grid sm:grid-cols-[200px_minmax(0,1fr)] sm:h-[clamp(220px,calc(90dvh_-_340px),360px)]">
              <div className="hidden sm:block overflow-y-auto bg-[var(--surface-inset)] border-r border-[var(--border-subtle)] p-2 space-y-1">
                {groups.map(group => (
                  <button key={group.key} type="button" onClick={() => setModuleKey(group.key)}
                    className={"flex w-full items-center gap-1 justify-between rounded-lg py-2 px-2.5 text-left text-[13px] " +
                      (active.key === group.key ? "badge-crimson font-semibold" : "hover:bg-[var(--surface-hover)]")}>
                    <span>{group.label.replace(/^系统配置 · /, "")}</span>
                    {group.ovCount > 0 && <span className="shrink-0 text-[11px] px-1.5 rounded-full bg-amber-500/20 text-amber-300 tabular-nums">{group.ovCount}</span>}
                  </button>
                ))}
              </div>
              <div className="min-w-0 min-h-0 flex flex-col">
                <div className="mx-4 py-2.5 border-b border-[var(--border-subtle)] text-sm font-semibold">{active.label}</div>
                <div className="min-h-0 overflow-y-auto divide-y divide-[var(--border-subtle)]/50 px-3">
                  {active.matches.map(p => {
                    const baseAllowed = inherited.has(p.code);
                    const state = overrides.get(p.code) ?? "inherit";
                    return (
                      <div key={p.code} className="flex flex-wrap items-center justify-between gap-2 py-2.5 px-1">
                        <div className="min-w-0 flex-1">
                          <div className="text-sm font-medium truncate" title={p.code}>{p.name}</div>
                          <div className="text-[11px] theme-text-muted">
                            默认继承：{baseAllowed ? <span className="text-emerald-400">允许</span> : <span>未开放</span>}
                          </div>
                        </div>
                        <div className="inline-flex rounded-lg border border-[var(--border-subtle)] bg-[var(--surface-inset)] p-0.5 text-xs shrink-0">
                          {([["inherit", "继承"], ["allow", "+允许"], ["deny", "−禁止"]] as const).map(([key, label]) => (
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
                  })}
                </div>
              </div>
            </div>
          ) : (
            <div className="grid place-content-center h-40 text-sm theme-text-muted">
              {onlyOverrides ? "该账号暂未设置个人微调" : "没有匹配的权限"}
            </div>
          )}
        </div>

        <ModalActions>
          <span className="text-xs theme-text-muted tabular-nums mr-auto">
            已微调：<span className="text-emerald-400 font-semibold">+{allowCount} 允许</span>
            {" · "}
            <span className="text-rose-400 font-semibold">−{denyCount} 禁止</span>
          </span>
          <ModalButton onClick={onClose} disabled={saving}>取消</ModalButton>
          <ModalButton variant="primary" type="submit" disabled={saving}>
            {saving ? "保存中…" : "保存微调"}
          </ModalButton>
        </ModalActions>
      </form>
    </Modal>
  );
}
