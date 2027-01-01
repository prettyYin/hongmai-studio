import { useState, type FormEvent } from "react";
import { Search, ShieldAlert, ShieldCheck } from "lucide-react";
import { Modal, ModalActions, ModalButton } from "@/components/Modal";
import { PermissionModuleMobileSelect, PermissionModuleTree } from "@/components/PermissionModuleTree";
import { useToast } from "@/components/Toast";
import { api } from "@/lib/api";
import { buildPermissionTree, findPermissionTreeNode, setPermissionsChecked } from "@/lib/accessFilters";
import { invalidateClipPlatformsCache } from "@/lib/clipPlatforms";
import type { BrandItem, PermissionDef, PlatformRecord } from "@/types/api";

const PLATFORM_COLORS = ["#fe2c55", "#ff5000", "#ff2442", "#07c160", "#ff0036", "#0ea5e9", "#8b5cf6", "#f59e0b"];
const field = "theme-input w-full h-9 px-3 rounded-xl text-sm";
const checkbox = "size-4 shrink-0 accent-[var(--accent-1)]";

type ScopePolicyEditorProps =
  | {
      mode: "platform";
      platform: PlatformRecord | null;
      permissions: PermissionDef[];
      onClose: () => void;
      onSaved: () => void;
    }
  | {
      mode: "brand";
      brand: BrandItem;
      permissions: PermissionDef[];
      onClose: () => void;
      onSaved: () => void;
    };

export function ScopePolicyEditor(props: ScopePolicyEditorProps) {
  const { permissions, onClose, onSaved } = props;
  const { showToast } = useToast();
  const isPlatform = props.mode === "platform";
  const editingPlatform = isPlatform ? props.platform : null;
  const editingBrand = !isPlatform ? props.brand : null;

  const [code, setCode] = useState(editingPlatform?.code ?? "");
  const [name, setName] = useState(editingPlatform?.name ?? "");
  const [color, setColor] = useState(editingPlatform?.accent_color || PLATFORM_COLORS[0]);
  const [isActive, setIsActive] = useState(editingPlatform?.is_active ?? true);

  const initialRestrict = isPlatform
    ? (editingPlatform ? editingPlatform.restrict_permissions : true)
    : Boolean(editingBrand?.restrict_permissions);
  const initialAllowed = isPlatform
    ? (editingPlatform ? editingPlatform.allowed_permissions : permissions.filter(p => p.code.startsWith("clip_lab:") || p.code.endsWith(":read") || p.code.endsWith(":read_all")).map(p => p.code))
    : (editingBrand?.allowed_permissions ?? []);

  const [restrict, setRestrict] = useState(initialRestrict);
  const [selected, setSelected] = useState(() => new Set<string>(initialAllowed));
  const [query, setQuery] = useState("");
  const [onlySelected, setOnlySelected] = useState(false);
  const [moduleKey, setModuleKey] = useState("");
  const [saving, setSaving] = useState(false);

  const sections = buildPermissionTree(permissions, selected, query, onlySelected);
  const active = findPermissionTreeNode(sections, moduleKey);
  const allChecked = active?.matches.every(p => selected.has(p.code));
  const limited = active && active.matches.length < active.total;

  function applyPreset(kind: "clip_plus_read" | "read_only" | "all" | "clear") {
    if (kind === "clip_plus_read") {
      setSelected(new Set(permissions.filter(p => p.code.startsWith("clip_lab:") || p.code.endsWith(":read") || p.code.endsWith(":read_all")).map(p => p.code)));
    } else if (kind === "read_only") {
      setSelected(new Set(permissions.filter(p => p.code.endsWith(":read") || p.code.endsWith(":read_all")).map(p => p.code)));
    } else if (kind === "all") {
      setSelected(new Set(permissions.map(p => p.code)));
    } else {
      setSelected(new Set());
    }
  }

  async function save(e: FormEvent) {
    e.preventDefault();
    if (saving) return;
    setSaving(true);
    try {
      if (isPlatform) {
        if (!name.trim() || (!editingPlatform && code.trim().length < 2)) {
          showToast(!name.trim() ? "请填写平台名称" : "平台编码至少需要 2 个字符", "warning");
          setSaving(false);
          return;
        }
        const payload = {
          name: name.trim(),
          accent_color: color,
          is_active: isActive,
          restrict_permissions: restrict,
          allowed_permissions: restrict ? Array.from(selected) : [],
        };
        if (editingPlatform) {
          await api.patch(`/api/v1/platforms/${editingPlatform.id}`, payload);
        } else {
          await api.post("/api/v1/platforms", { ...payload, code: code.trim().toLowerCase() });
        }
        invalidateClipPlatformsCache();
        showToast(editingPlatform ? "平台权限已更新" : "已新增平台", "success");
      } else if (editingBrand) {
        await api.patch(`/api/v1/brands/${editingBrand.id}`, {
          restrict_permissions: restrict,
          allowed_permissions: restrict ? Array.from(selected) : [],
        });
        showToast(`已更新品牌「${editingBrand.name}」的权限范围`, "success");
      }
      onSaved();
    } catch (err) {
      showToast(err instanceof Error ? err.message : "保存失败", "error");
    } finally {
      setSaving(false);
    }
  }

  function renderCheckboxRow(p: PermissionDef) {
    return (
      <label key={p.code} title={p.code} className="flex gap-3 px-2 py-2 text-sm items-center rounded-lg hover:bg-[var(--surface-hover)] cursor-pointer">
        <input type="checkbox" className={checkbox} checked={selected.has(p.code)} disabled={saving}
          onChange={e => setSelected(prev => setPermissionsChecked(prev, [p], e.target.checked))} />
        {p.name}
      </label>
    );
  }

  const title = isPlatform
    ? (editingPlatform ? "平台权限" : "新增平台")
    : "品牌权限";

  return (
    <Modal open onClose={() => { if (!saving) onClose(); }} maxWidthClass="max-w-3xl" title={title}>
      <form onSubmit={save} className="space-y-4 [&_button:enabled]:cursor-pointer">
        {isPlatform && (
          <div className="grid gap-3 sm:grid-cols-3">
            <label className="min-w-0">
              <span className="block text-xs theme-text-muted mb-1.5">平台名称 *</span>
              <input className={field} value={name} maxLength={100} required placeholder="如：哔哩哔哩" onChange={e => setName(e.target.value)} />
            </label>
            {!editingPlatform ? (
              <label className="min-w-0">
                <span className="block text-xs theme-text-muted mb-1.5">平台编码 *</span>
                <input className={field} value={code} minLength={2} maxLength={64} required placeholder="如：bilibili" onChange={e => setCode(e.target.value)} />
              </label>
            ) : (
              <div className="min-w-0">
                <span className="block text-xs theme-text-muted mb-1.5">平台编码</span>
                <div className="h-9 px-3 rounded-xl bg-[var(--surface-inset)] border border-[var(--border-subtle)] flex items-center text-sm theme-text-muted font-mono">
                  {editingPlatform.code}
                </div>
              </div>
            )}
            <div className="min-w-0">
              <span className="block text-xs theme-text-muted mb-1.5">标识色</span>
              <div className="flex items-center gap-1.5 h-9">
                {PLATFORM_COLORS.map(c => (
                  <button key={c} type="button" onClick={() => setColor(c)} aria-label={"颜色 " + c}
                    className={"size-6 rounded-full border-2 transition-transform " + (color === c ? "border-white scale-110" : "border-transparent")}
                    style={{ backgroundColor: c }} />
                ))}
              </div>
            </div>
          </div>
        )}

        <div className="flex flex-wrap items-center justify-between gap-3 rounded-2xl border border-[var(--border-subtle)] bg-[var(--surface-inset)] px-4 py-3">
          <label className="flex items-center gap-2.5 cursor-pointer">
            <input type="checkbox" className={checkbox} checked={restrict} onChange={e => setRestrict(e.target.checked)} />
            <span className="text-sm font-semibold inline-flex items-center gap-1.5">
              {restrict ? <ShieldAlert size={15} className="text-[var(--tone-amber-text)]" /> : <ShieldCheck size={15} className="text-[var(--tone-emerald-text)]" />}
              限制可用权限
            </span>
          </label>
          {isPlatform && (
            <label className="flex items-center gap-2 text-xs cursor-pointer shrink-0">
              <input type="checkbox" className={checkbox} checked={isActive} onChange={e => setIsActive(e.target.checked)} />
              启用该平台
            </label>
          )}
        </div>

        {restrict && (
          <>
            <div className="flex flex-wrap items-center gap-2 text-xs">
              <span className="theme-text-muted">快捷模板：</span>
              <button type="button" onClick={() => applyPreset("clip_plus_read")} className="px-2.5 py-1 rounded-lg badge-crimson hover:brightness-110">
                剪辑全开 + 其余只读
              </button>
              <button type="button" onClick={() => applyPreset("read_only")} className="px-2.5 py-1 rounded-lg theme-btn-secondary">
                全站仅查看
              </button>
              <button type="button" onClick={() => applyPreset("all")} className="px-2.5 py-1 rounded-lg theme-btn-secondary">
                全选
              </button>
              <button type="button" onClick={() => applyPreset("clear")} className="px-2.5 py-1 rounded-lg theme-btn-secondary">
                清空
              </button>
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
                  <input type="checkbox" className={checkbox} checked={onlySelected} onChange={e => setOnlySelected(e.target.checked)} />
                  仅看已选
                </label>
              </div>
              {active ? (
                <div className="sm:grid sm:grid-cols-[220px_minmax(0,1fr)] sm:h-[clamp(220px,calc(90dvh_-_360px),360px)]">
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
                    <div className="flex items-center justify-between gap-2 mx-4 py-2.5 border-b border-[var(--border-subtle)]">
                      <h4 className="hidden sm:block text-sm font-semibold">{active.fullLabel}</h4>
                      <span className="sm:hidden text-xs theme-text-muted">{active.matches.length} 项权限</span>
                      <button type="button" disabled={saving} className="shrink-0 text-xs font-medium theme-text-accent hover:underline"
                        onClick={() => setSelected(prev => setPermissionsChecked(prev, active.matches, !allChecked))}>
                        {limited
                          ? (allChecked ? "取消这 " : "全选这 ") + active.matches.length + " 项"
                          : active.children.length > 0
                            ? allChecked ? "清空本组" : "全选本组"
                            : allChecked ? "清空本模块" : "全选本模块"}
                      </button>
                    </div>
                    <div className="min-h-0 overflow-y-auto px-2 py-0.5 max-sm:max-h-[clamp(140px,calc(90dvh_-_480px),260px)]">
                      {active.children.length > 0 ? (
                        active.children.map(child => (
                          <div key={child.key} className="mb-1 last:mb-0">
                            <div className="sticky top-0 z-10 bg-[var(--surface)]/95 backdrop-blur-sm px-2 py-1.5 text-xs font-semibold theme-text-muted border-b border-[var(--border-subtle)]">
                              {child.label}
                            </div>
                            {child.matches.map(renderCheckboxRow)}
                          </div>
                        ))
                      ) : (
                        active.matches.map(renderCheckboxRow)
                      )}
                    </div>
                  </div>
                </div>
              ) : (
                <div className="grid place-content-center h-40 text-sm theme-text-muted">没有匹配的权限</div>
              )}
            </div>
          </>
        )}

        <ModalActions>
          <span className="text-xs theme-text-muted tabular-nums mr-auto">
            {restrict ? <>已开放 <strong className="theme-text-main">{selected.size}</strong> / {permissions.length} 项</> : "不限制权限"}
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
