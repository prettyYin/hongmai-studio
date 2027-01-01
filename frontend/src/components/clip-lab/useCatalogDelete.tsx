import { useEffect, useState } from "react";
import { ListChecks, Trash2 } from "lucide-react";
import { useConfirm } from "@/components/ConfirmDialog";
import { useToast } from "@/components/Toast";
import { useAuth } from "@/lib/auth";
import { api } from "@/lib/api";
import { PERMS } from "@/lib/permissions";
import { Waiting } from "./ClipProgress";

type Item = { id: number; created_by: number };

export function useCatalogDelete(kind: "sources" | "assets", items: Item[] | undefined,
  filter: object, onDone: (count: number) => void) {
  const { user, can } = useAuth();
  const confirm = useConfirm();
  const { showToast } = useToast();
  const [busy, setBusy] = useState(false);
  const [selection, setSelection] = useState<number[]>();
  useEffect(() => setSelection(undefined), [filter]);
  const allowed = (item: Item) => can(PERMS.CLIP_LAB_IMPORT) &&
    (user?.id === item.created_by || user?.roles?.some(r => r === "admin" || r === "super_admin"));
  const page = (items || []).filter(allowed).map(item => item.id);
  const ids = page.filter(id => selection?.includes(id));
  const label = kind === "sources" ? "原片" : "原料";
  async function remove(item?: Item) {
    const keys = item ? [item.id] : ids;
    if (busy || !keys.length) return;
    if (!await confirm({
      title: item ? "确定删除该" + label + "？" : "确定删除选中的 " + keys.length + " 条" + label + "？",
      message: kind === "sources"
        ? "将同时清理磁盘中的原片视频与分析缓存，删除后不可恢复（需重新上传分析），不影响已生成的成片。"
        : "删除后不再参与匹配并释放对应缓存；若该原料视频下的素材全部删光，将同步清理底层原视频。不影响原片库和已有成片。",
      tone: "danger",
      confirmText: "删除",
    })) return;
    setBusy(true);
    try {
      const { deleted } = await api.post<{ deleted: number }>("/api/v1/clip-lab/" + kind + "/delete", { ids: keys });
      showToast("已删除 " + deleted + " 条" + label, "success");
      setSelection(undefined);
      onDone(deleted);
    } catch (e) {
      showToast(e instanceof Error ? e.message : "删除失败，请刷新重试", "error");
    } finally {
      setBusy(false);
    }
  }
  const danger = "inline-flex items-center justify-center gap-1.5 text-sm rounded-xl px-3 h-9 text-[var(--tone-rose-text)] hover:bg-[var(--surface-hover)] disabled:opacity-50";
  const bulk = page.length > 0 && (selection ?
    <div className="inline-flex gap-2 items-center text-sm flex-wrap">
      <label className="flex items-center gap-1"><input type="checkbox" checked={ids.length === page.length}
        onChange={e => setSelection(e.target.checked ? page : [])} />全选本页</label>
      <button className={danger} disabled={busy || !ids.length} onClick={() => remove()}>
        {busy ? <Waiting>删除中</Waiting> : <><Trash2 size={15} />删除已选（{ids.length}）</>}</button>
      <button disabled={busy} onClick={() => setSelection(undefined)}>取消</button>
    </div> :
    <button className="inline-flex items-center gap-1.5 text-sm h-10 px-3 rounded-xl theme-btn-secondary"
      aria-label="批量选择" title="批量选择" onClick={() => setSelection([])}><ListChecks size={16} />批量选择</button>);
  const check = (item: Item, name: string) => selection && allowed(item) &&
    <label className="absolute inset-0 z-10 cursor-pointer rounded-2xl has-[:checked]:ring-2 ring-inset ring-[var(--accent-1)]">
      <input type="checkbox" className="absolute top-3 right-3 size-5 accent-[var(--accent-1)]"
        checked={ids.includes(item.id)} aria-label={"选择" + name} disabled={busy}
        onChange={e => setSelection(e.target.checked ? [...ids, item.id] : ids.filter(id => id !== item.id))} />
    </label>;
  const single = (item: Item) => allowed(item) &&
    <button className={danger} disabled={busy} onClick={() => remove(item)}>
      {busy ? <Waiting>删除中</Waiting> : <><Trash2 size={15} />删除</>}</button>;
  return { bulk, check, single };
}
