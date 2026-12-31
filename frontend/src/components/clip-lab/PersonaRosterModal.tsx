import { useEffect, useRef, useState } from "react";
import { Check, ImagePlus, LoaderCircle, Mic, Pencil, Plus, Trash2, UserRound, X } from "lucide-react";
import { Modal } from "@/components/Modal";
import { useToast } from "@/components/Toast";
import { library, type PersonaItem } from "@/lib/clipLibrary";
import { PERSONA_ROLE_LABELS, type PersonaRole } from "@/lib/clipFramework";
import type { BrandTreeItem } from "@/types/api";

const ROLE_OPTIONS: PersonaRole[] = ["CELEBRITY", "KOL", "KOC", "UGC", "EXPERT"];

const ROLE_BADGE: Record<string, string> = {
  CELEBRITY: "badge-rose",
  KOL: "badge-sky",
  KOC: "badge-emerald",
  UGC: "badge-slate",
  EXPERT: "badge-amber",
};

export function PersonaRosterModal({
  tree,
  initialBrandId,
  onClose,
  onChanged,
}: {
  tree: BrandTreeItem[];
  initialBrandId: number | null;
  onClose: () => void;
  onChanged?: () => void;
}) {
  const { showToast } = useToast();
  const [brandId, setBrandId] = useState<number>(() => initialBrandId ?? tree[0]?.id ?? 0);
  const [items, setItems] = useState<PersonaItem[]>([]);
  const [loading, setLoading] = useState(false);
  const [busy, setBusy] = useState(false);
  const [showAdd, setShowAdd] = useState(false);

  // Add form (minimal: name + role + status + portraits)
  const [name, setName] = useState("");
  const [role, setRole] = useState<PersonaRole>("CELEBRITY");
  const [status, setStatus] = useState<"active" | "expired">("active");
  const [newFiles, setNewFiles] = useState<File[]>([]);
  const [newVoiceFiles, setNewVoiceFiles] = useState<File[]>([]);
  const addFileRef = useRef<HTMLInputElement>(null);
  const addVoiceRef = useRef<HTMLInputElement>(null);
  const rowFileRef = useRef<HTMLInputElement>(null);
  const rowVoiceRef = useRef<HTMLInputElement>(null);
  const [uploadTargetId, setUploadTargetId] = useState<number | null>(null);
  const [voiceTargetId, setVoiceTargetId] = useState<number | null>(null);

  // Inline edit state (minimal: name + role + status)
  const [editingId, setEditingId] = useState<number | null>(null);
  const [editName, setEditName] = useState("");
  const [editRole, setEditRole] = useState<PersonaRole>("KOL");
  const [editStatus, setEditStatus] = useState<"active" | "expired">("active");

  async function load(bid: number) {
    if (!bid) return;
    setLoading(true);
    try {
      setItems(await library.personas(bid));
    } catch (e) {
      showToast(e instanceof Error ? e.message : "加载失败", "error");
    } finally {
      setLoading(false);
    }
  }

  useEffect(() => {
    void load(brandId);
  }, [brandId]);

  function summarizeUpload(added: number, results: { filename: string; ok: boolean; reason: string }[], label = "肖像") {
    const failed = results.filter(r => !r.ok);
    if (added > 0 && failed.length === 0) {
      showToast(`已入库 ${added} ${label === "音色" ? "段" : "张"}${label}`, "success");
    } else if (added > 0) {
      showToast(`入库 ${added} ${label === "音色" ? "段" : "张"}${label}，跳过 ${failed.length} 项（${failed[0].reason}）`, "warning");
    } else {
      showToast(failed[0]?.reason || (label === "音色" ? "未检测到有效清晰人声" : "未检测到清晰正脸"), "error");
    }
  }

  async function handleAdd() {
    if (!brandId || !name.trim()) return;
    setBusy(true);
    try {
      const created = await library.createPersona({
        brand_id: brandId,
        name: name.trim(),
        persona_role: role,
        status,
      });
      if (newFiles.length > 0) {
        const up = await library.uploadPersonaPortraits(created.id, newFiles.slice(0, 5));
        summarizeUpload(up.added_samples, up.results, "肖像");
      }
      if (newVoiceFiles.length > 0) {
        const uv = await library.uploadPersonaVoices(created.id, newVoiceFiles.slice(0, 3));
        summarizeUpload(uv.added_samples, uv.results, "音色");
      }
      if (newFiles.length === 0 && newVoiceFiles.length === 0) {
        showToast("已新增人物", "success");
      }
      setName("");
      setStatus("active");
      setNewFiles([]);
      setNewVoiceFiles([]);
      setShowAdd(false);
      await load(brandId);
      onChanged?.();
    } catch (e) {
      showToast(e instanceof Error ? e.message : "添加失败", "error");
    } finally {
      setBusy(false);
    }
  }

  async function handleRowVoiceUpload(personaId: number, fileList: FileList | null) {
    if (!fileList || fileList.length === 0) return;
    setBusy(true);
    try {
      const uv = await library.uploadPersonaVoices(personaId, Array.from(fileList).slice(0, 3));
      summarizeUpload(uv.added_samples, uv.results, "音色");
      await load(brandId);
      onChanged?.();
    } catch (e) {
      showToast(e instanceof Error ? e.message : "音色上传失败", "error");
    } finally {
      setBusy(false);
      setVoiceTargetId(null);
      if (rowVoiceRef.current) rowVoiceRef.current.value = "";
    }
  }

  async function handleClearVoices(p: PersonaItem) {
    setBusy(true);
    try {
      await library.clearPersonaVoices(p.id);
      showToast(`已清空「${p.name}」音色`, "success");
      await load(brandId);
      onChanged?.();
    } catch (e) {
      showToast(e instanceof Error ? e.message : "清空失败", "error");
    } finally {
      setBusy(false);
    }
  }

  async function handleRowUpload(personaId: number, fileList: FileList | null) {
    if (!fileList || fileList.length === 0) return;
    setBusy(true);
    try {
      const up = await library.uploadPersonaPortraits(personaId, Array.from(fileList).slice(0, 5));
      summarizeUpload(up.added_samples, up.results);
      await load(brandId);
      onChanged?.();
    } catch (e) {
      showToast(e instanceof Error ? e.message : "上传失败", "error");
    } finally {
      setBusy(false);
      setUploadTargetId(null);
      if (rowFileRef.current) rowFileRef.current.value = "";
    }
  }

  async function handleClearPortraits(p: PersonaItem) {
    setBusy(true);
    try {
      await library.clearPersonaPortraits(p.id);
      showToast(`已清空「${p.name}」肖像`, "success");
      await load(brandId);
      onChanged?.();
    } catch (e) {
      showToast(e instanceof Error ? e.message : "清空失败", "error");
    } finally {
      setBusy(false);
    }
  }

  function startEdit(p: PersonaItem) {
    setEditingId(p.id);
    setEditName(p.name);
    setEditRole((p.persona_role === "GENERIC" ? "KOC" : p.persona_role) as PersonaRole);
    setEditStatus(p.status);
  }

  async function saveEdit(id: number) {
    if (!editName.trim()) return;
    setBusy(true);
    try {
      await library.updatePersona(id, {
        name: editName.trim(),
        persona_role: editRole,
        status: editStatus,
      });
      setEditingId(null);
      showToast("已保存", "success");
      await load(brandId);
      onChanged?.();
    } catch (e) {
      showToast(e instanceof Error ? e.message : "保存失败", "error");
    } finally {
      setBusy(false);
    }
  }

  async function remove(p: PersonaItem) {
    setBusy(true);
    try {
      await library.deletePersona(p.id);
      showToast(`已移除「${p.name}」`, "success");
      await load(brandId);
      onChanged?.();
    } catch (e) {
      showToast(e instanceof Error ? e.message : "删除失败", "error");
    } finally {
      setBusy(false);
    }
  }

  return (
    <Modal open onClose={onClose} title="人物花名册" maxWidthClass="max-w-3xl">
      <div className="space-y-4">
        <input ref={rowFileRef} type="file" accept="image/jpeg,image/png,image/webp" multiple className="hidden"
          onChange={e => {
            if (uploadTargetId !== null) void handleRowUpload(uploadTargetId, e.target.files);
          }} />
        <input ref={rowVoiceRef} type="file" accept="audio/*,video/mp4,video/quicktime,.mp3,.wav,.m4a,.mp4,.mov,.aac,.ogg" multiple className="hidden"
          onChange={e => {
            if (voiceTargetId !== null) void handleRowVoiceUpload(voiceTargetId, e.target.files);
          }} />

        {/* Clean top bar */}
        <div className="flex flex-wrap items-center gap-3">
          <select className="theme-select h-9 rounded-xl px-3 text-sm" value={brandId}
            onChange={e => setBrandId(Number(e.target.value))}>
            {tree.map(b => <option key={b.id} value={b.id}>{b.name}</option>)}
          </select>
          <span className="text-xs theme-text-muted tabular-nums">共 {items.length} 人</span>
          <button type="button" onClick={() => setShowAdd(v => !v)}
            className="theme-btn-primary ml-auto h-9 rounded-xl px-3.5 text-sm font-medium inline-flex items-center gap-1.5">
            {showAdd ? <X size={15} /> : <Plus size={15} />}
            {showAdd ? "收起" : "新增人物"}
          </button>
        </div>

        {/* Collapsible minimal add form */}
        {showAdd && (
          <div className="rounded-2xl border border-[var(--border-subtle)] bg-[var(--surface-inset)] p-3.5 space-y-2.5">
            <div className="flex flex-wrap items-center gap-2">
              <input className="theme-input flex-1 min-w-36 h-9 rounded-xl px-3 text-sm" placeholder="姓名（如：肖涵）"
                value={name} onChange={e => setName(e.target.value)} />
              <select className="theme-select h-9 rounded-xl px-2.5 text-sm" value={role}
                onChange={e => setRole(e.target.value as PersonaRole)}>
                {ROLE_OPTIONS.map(r => <option key={r} value={r}>{PERSONA_ROLE_LABELS[r]}</option>)}
              </select>
              <select className="theme-select h-9 rounded-xl px-2.5 text-sm" value={status}
                onChange={e => setStatus(e.target.value as "active" | "expired")}>
                <option value="active">合作中</option>
                <option value="expired">授权到期</option>
              </select>
              <button type="button" onClick={() => addFileRef.current?.click()}
                className="theme-btn-secondary h-9 rounded-xl px-3 text-xs inline-flex items-center gap-1.5">
                <ImagePlus size={14} />{newFiles.length ? `肖像 ${newFiles.length}` : "选肖像"}
              </button>
              <input ref={addFileRef} type="file" accept="image/jpeg,image/png,image/webp" multiple className="hidden"
                onChange={e => {
                  if (e.target.files) setNewFiles(Array.from(e.target.files).slice(0, 5));
                }} />
              <button type="button" onClick={() => addVoiceRef.current?.click()}
                title="上传 1~3 段清晰口播（MP3/WAV/M4A/MP4，建议 8~20 秒）"
                className="theme-btn-secondary h-9 rounded-xl px-3 text-xs inline-flex items-center gap-1.5">
                <Mic size={14} />{newVoiceFiles.length ? `音色 ${newVoiceFiles.length}` : "选音色"}
              </button>
              <input ref={addVoiceRef} type="file" accept="audio/*,video/mp4,video/quicktime,.mp3,.wav,.m4a,.mp4,.mov,.aac,.ogg" multiple className="hidden"
                onChange={e => {
                  if (e.target.files) setNewVoiceFiles(Array.from(e.target.files).slice(0, 3));
                }} />
              <button type="button" disabled={busy || !name.trim() || !brandId} onClick={() => void handleAdd()}
                className="theme-btn-primary h-9 rounded-xl px-4 text-sm font-medium inline-flex items-center gap-1 disabled:opacity-50">
                {busy ? <LoaderCircle size={14} className="animate-spin" /> : <Check size={14} />}保存
              </button>
            </div>
            {(newFiles.length > 0 || newVoiceFiles.length > 0) && (
              <div className="flex flex-wrap gap-1.5">
                {newFiles.map((f, i) => (
                  <span key={"p-" + f.name + i} className="inline-flex items-center gap-1 text-[11px] px-2 py-0.5 rounded-full bg-[var(--surface)] border border-[var(--border-subtle)]">
                    <ImagePlus size={10} />{f.name}
                    <button type="button" onClick={() => setNewFiles(old => old.filter((_, idx) => idx !== i))}
                      className="hover:text-[var(--tone-rose-text)]"><X size={11} /></button>
                  </span>
                ))}
                {newVoiceFiles.map((f, i) => (
                  <span key={"v-" + f.name + i} className="inline-flex items-center gap-1 text-[11px] px-2 py-0.5 rounded-full bg-[var(--surface)] border border-[var(--border-subtle)]">
                    <Mic size={10} />{f.name}
                    <button type="button" onClick={() => setNewVoiceFiles(old => old.filter((_, idx) => idx !== i))}
                      className="hover:text-[var(--tone-rose-text)]"><X size={11} /></button>
                  </span>
                ))}
              </div>
            )}
          </div>
        )}

        {/* Minimal cards */}
        {loading ? (
          <div className="py-12 text-center text-sm theme-text-muted">
            <LoaderCircle className="inline animate-spin mr-2" size={16} />加载中…
          </div>
        ) : !items.length ? (
          <div className="py-12 text-center text-sm theme-text-muted">
            暂无人物，点击右上角「新增人物」即可建档。
          </div>
        ) : (
          <div className="grid gap-3 sm:grid-cols-2 max-h-[54vh] overflow-y-auto pr-1">
            {items.map(p => (
              <div key={p.id} className="rounded-2xl border border-[var(--border-subtle)] bg-[var(--surface)] p-3.5 flex gap-3.5 items-center">
                <button type="button" disabled={busy}
                  title="上传 1~5 张正脸肖像"
                  aria-label={"上传 " + p.name + " 肖像"}
                  onClick={() => {
                    setUploadTargetId(p.id);
                    rowFileRef.current?.click();
                  }}
                  className="group relative size-13 rounded-full shrink-0 focus:outline-none">
                  <span className="size-13 rounded-full overflow-hidden bg-[var(--surface-inset)] border border-[var(--border-subtle)] grid place-items-center">
                    {p.avatar_b64 ? (
                      <img src={p.avatar_b64} alt={p.name} className="size-full object-cover" />
                    ) : (
                      <UserRound size={22} className="theme-text-muted" />
                    )}
                  </span>
                  <span className="absolute -right-0.5 -bottom-0.5 size-5 rounded-full bg-[var(--accent-1)] text-white border-2 border-[var(--surface)] grid place-items-center text-xs font-bold group-hover:scale-110 transition-transform">
                    +
                  </span>
                </button>

                {editingId === p.id ? (
                  <div className="flex-1 min-w-0 space-y-2">
                    <div className="grid grid-cols-2 gap-1.5">
                      <input className="theme-input h-8 rounded-lg px-2 text-xs" value={editName}
                        onChange={e => setEditName(e.target.value)} />
                      <select className="theme-select h-8 rounded-lg px-2 text-xs" value={editRole}
                        onChange={e => setEditRole(e.target.value as PersonaRole)}>
                        {ROLE_OPTIONS.map(r => <option key={r} value={r}>{PERSONA_ROLE_LABELS[r]}</option>)}
                      </select>
                    </div>
                    <div className="flex items-center gap-1.5">
                      <select className="theme-select h-8 rounded-lg px-2 text-xs flex-1" value={editStatus}
                        onChange={e => setEditStatus(e.target.value as "active" | "expired")}>
                        <option value="active">合作中</option>
                        <option value="expired">授权到期</option>
                      </select>
                      {p.sample_count > 0 && (
                        <button type="button" disabled={busy} onClick={() => void handleClearPortraits(p)}
                          className="text-[11px] theme-text-muted hover:text-[var(--tone-rose-text)] px-1 whitespace-nowrap">
                          清空肖像
                        </button>
                      )}
                      {(p.voice_count ?? 0) > 0 && (
                        <button type="button" disabled={busy} onClick={() => void handleClearVoices(p)}
                          className="text-[11px] theme-text-muted hover:text-[var(--tone-rose-text)] px-1 whitespace-nowrap">
                          清空音色
                        </button>
                      )}
                    </div>
                    <div className="flex items-center justify-end gap-1.5">
                      <button type="button" className="theme-btn-secondary h-7 px-2 rounded-lg text-xs inline-flex items-center gap-1"
                        onClick={() => setEditingId(null)}><X size={12} />取消</button>
                      <button type="button" disabled={busy} className="theme-btn-primary h-7 px-2 rounded-lg text-xs inline-flex items-center gap-1"
                        onClick={() => void saveEdit(p.id)}><Check size={12} />保存</button>
                    </div>
                  </div>
                ) : (
                  <div className="flex-1 min-w-0 space-y-1">
                    <div className="flex items-center gap-2 min-w-0">
                      <span className="font-semibold text-[15px] truncate">{p.name}</span>
                      <span className={"text-[11px] px-1.5 py-0.5 rounded shrink-0 " + (ROLE_BADGE[p.persona_role] ?? "badge-slate")}>
                        {p.persona_role_label}
                      </span>
                      {p.status === "expired" && (
                        <span className="text-[10px] px-1.5 py-0.5 rounded badge-amber shrink-0">到期</span>
                      )}
                    </div>
                    <div className="text-xs theme-text-muted tabular-nums">
                      已传 {p.sample_count} 张肖像 · {p.voice_count ?? 0} 段音色
                    </div>
                  </div>
                )}

                {editingId !== p.id && (
                  <div className="flex items-center gap-1 shrink-0">
                    <button type="button" disabled={busy}
                      title="上传 1~3 段音色（支持 MP3/WAV/M4A/MP4，建议 8~20 秒）"
                      aria-label={"上传 " + p.name + " 音色"}
                      onClick={() => {
                        setVoiceTargetId(p.id);
                        rowVoiceRef.current?.click();
                      }}
                      className="size-7 rounded-lg grid place-items-center bg-[var(--surface-inset)] theme-text-muted hover:text-[var(--accent-1)]">
                      <Mic size={13} />
                    </button>
                    <button type="button" aria-label={"编辑 " + p.name} onClick={() => startEdit(p)}
                      className="size-7 rounded-lg grid place-items-center bg-[var(--surface-inset)] theme-text-muted hover:text-[var(--text-main)]">
                      <Pencil size={13} />
                    </button>
                    <button type="button" disabled={busy} aria-label={"删除 " + p.name} onClick={() => void remove(p)}
                      className="size-7 rounded-lg grid place-items-center bg-[var(--surface-inset)] theme-text-muted hover:text-[var(--tone-rose-text)]">
                      <Trash2 size={13} />
                    </button>
                  </div>
                )}
              </div>
            ))}
          </div>
        )}
      </div>
    </Modal>
  );
}
