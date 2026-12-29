import { useEffect, useMemo, useState } from "react";
import { GitMerge, LoaderCircle, Pencil, Check, X } from "lucide-react";
import { Modal } from "@/components/Modal";
import { useToast } from "@/components/Toast";
import { library, type IntentTerm } from "@/lib/clipLibrary";
import type { BrandTreeItem } from "@/types/api";

export function IntentDictionaryModal({
  tree,
  initialSpuId,
  onClose,
  onChanged,
}: {
  tree: BrandTreeItem[];
  initialSpuId: number | null;
  onClose: () => void;
  onChanged: () => void;
}) {
  const { showToast } = useToast();
  const allSpus = useMemo(
    () => tree.flatMap(b => b.spus.map(s => ({ id: s.id, label: `${b.name} / ${s.name}` }))),
    [tree],
  );
  const [spuId, setSpuId] = useState<number>(() => initialSpuId ?? allSpus[0]?.id ?? 0);
  const [terms, setTerms] = useState<IntentTerm[]>([]);
  const [loading, setLoading] = useState(false);
  const [selectedIds, setSelectedIds] = useState<number[]>([]);
  const [targetId, setTargetId] = useState<number>(0);
  const [busy, setBusy] = useState(false);
  const [editingId, setEditingId] = useState<number | null>(null);
  const [editText, setEditText] = useState("");

  async function load(id: number) {
    if (!id) return;
    setLoading(true);
    try {
      const list = await library.intents(id);
      setTerms(list);
      setSelectedIds([]);
      setTargetId(0);
    } catch (e) {
      showToast(e instanceof Error ? e.message : "加载意图词典失败", "error");
    } finally {
      setLoading(false);
    }
  }

  useEffect(() => {
    void load(spuId);
  }, [spuId]);

  const grouped = useMemo(() => {
    const map = new Map<string, IntentTerm[]>();
    for (const t of terms) {
      const key = `${t.sg_function_label} · ${t.subject_zone_label}`;
      const arr = map.get(key) ?? [];
      arr.push(t);
      map.set(key, arr);
    }
    return [...map.entries()];
  }, [terms]);

  function toggleSelect(id: number) {
    setSelectedIds(prev => {
      const exists = prev.includes(id);
      const next = exists ? prev.filter(x => x !== id) : [...prev, id];
      if (!next.includes(targetId)) setTargetId(next[0] ?? 0);
      return next;
    });
  }

  async function doMerge() {
    if (selectedIds.length < 2 || !targetId) return;
    setBusy(true);
    try {
      const res = await library.mergeIntents(spuId, selectedIds, targetId);
      showToast(`已合并 ${res.merged_count} 条近义词，并同步更新 ${res.updated_assets} 条历史素材`, "success");
      await load(spuId);
      onChanged();
    } catch (e) {
      showToast(e instanceof Error ? e.message : "合并失败", "error");
    } finally {
      setBusy(false);
    }
  }

  async function saveRename(term: IntentTerm) {
    if (!editText.trim()) return;
    setBusy(true);
    try {
      const res = await library.renameIntent(term.id, editText.trim());
      showToast(`已重命名为「${res.intent_name}」，同步更新 ${res.updated_assets} 条素材`, "success");
      setEditingId(null);
      await load(spuId);
      onChanged();
    } catch (e) {
      showToast(e instanceof Error ? e.message : "重命名失败", "error");
    } finally {
      setBusy(false);
    }
  }

  return (
    <Modal open onClose={onClose} title="SPU 标准意图词典" maxWidthClass="max-w-3xl"
      subtitle="拆新片时 AI 会优先复用本词典的标准词。勾选多条近义词可一键合并，历史原料自动同步更新。">
      <div className="space-y-4">
        <div className="flex flex-wrap items-center gap-3">
          <select className="theme-select h-9 rounded-xl px-3 text-sm" value={spuId}
            onChange={e => setSpuId(Number(e.target.value))}>
            {allSpus.map(s => <option key={s.id} value={s.id}>{s.label}</option>)}
          </select>
          <span className="text-xs theme-text-muted">共沉淀 {terms.length} 个标准意图词</span>

          {selectedIds.length >= 2 && (
            <div className="ml-auto flex flex-wrap items-center gap-2">
              <span className="text-xs theme-text-muted">合并为主词：</span>
              <select className="theme-select h-8 rounded-lg px-2 text-xs" value={targetId}
                onChange={e => setTargetId(Number(e.target.value))}>
                {selectedIds.map(id => {
                  const t = terms.find(x => x.id === id);
                  return t ? <option key={id} value={id}>{t.intent_name}</option> : null;
                })}
              </select>
              <button type="button" disabled={busy} onClick={() => void doMerge()}
                className="theme-btn-primary inline-flex items-center gap-1.5 h-8 px-3 rounded-lg text-xs font-medium disabled:opacity-50">
                <GitMerge size={13} />合并（{selectedIds.length} → 1）
              </button>
            </div>
          )}
        </div>

        {loading ? (
          <div className="py-12 text-center text-sm theme-text-muted">
            <LoaderCircle className="inline animate-spin mr-2" size={16} />加载中…
          </div>
        ) : !terms.length ? (
          <div className="py-12 text-center text-sm theme-text-muted border border-dashed border-[var(--border-subtle)] rounded-2xl">
            该商品尚未沉淀标准意图词，拆解任意一条成片后会自动生长。
          </div>
        ) : (
          <div className="max-h-[55vh] overflow-y-auto space-y-3 pr-1">
            {grouped.map(([groupTitle, list]) => (
              <div key={groupTitle} className="rounded-xl border border-[var(--border-subtle)] bg-[var(--surface-inset)] p-3 space-y-2">
                <div className="text-xs font-semibold theme-text-main">{groupTitle}</div>
                <div className="space-y-1.5">
                  {list.map(term => (
                    <div key={term.id} className="flex flex-wrap items-center gap-2 rounded-lg bg-[var(--surface)] px-2.5 py-2 border border-[var(--border-subtle)]">
                      <input type="checkbox" className="accent-[var(--accent-1)]"
                        checked={selectedIds.includes(term.id)}
                        onChange={() => toggleSelect(term.id)} />
                      {editingId === term.id ? (
                        <div className="flex items-center gap-1.5 flex-1 min-w-[160px]">
                          <input className="theme-input h-7 px-2 text-xs rounded flex-1" value={editText}
                            onChange={e => setEditText(e.target.value)}
                            onKeyDown={e => { if (e.key === "Enter") void saveRename(term); }} />
                          <button type="button" className="p-1 text-emerald-600" onClick={() => void saveRename(term)}><Check size={14} /></button>
                          <button type="button" className="p-1 theme-text-muted" onClick={() => setEditingId(null)}><X size={14} /></button>
                        </div>
                      ) : (
                        <>
                          <span className="text-sm font-medium">{term.intent_name}</span>
                          {term.aliases.length > 0 && (
                            <span className="text-[11px] theme-text-muted">别名：{term.aliases.join("、")}</span>
                          )}
                          <span className="ml-auto text-[11px] px-2 py-0.5 rounded-full bg-[var(--surface-inset)] theme-text-muted tabular-nums">
                            引用 {term.usage_count} 次
                          </span>
                          <button type="button" className="p-1 theme-text-muted hover:text-[var(--accent-1)]"
                            title="重命名" onClick={() => { setEditingId(term.id); setEditText(term.intent_name); }}>
                            <Pencil size={13} />
                          </button>
                        </>
                      )}
                    </div>
                  ))}
                </div>
              </div>
            ))}
          </div>
        )}
      </div>
    </Modal>
  );
}
