import { createContext, useContext, useEffect, useRef, useState } from "react";
import { ArrowLeft, ChevronRight, Download, Film, Layers, LoaderCircle, Play } from "lucide-react";
import { Modal, ModalActions, ModalCloseButton } from "@/components/Modal";
import { UsageCount } from "./ClipCardMetrics";
import type { useCatalogDelete } from "./useCatalogDelete";
import { useToast } from "@/components/Toast";
import { useAuth } from "@/lib/auth";
import { PERMS } from "@/lib/permissions";
import { library, type Asset, type AssetDetail, type CrossVideoMatches, type Related } from "@/lib/clipLibrary";
import { REPLACE_POLICY_META } from "@/lib/clipFramework";

const SetPreviewOpen = createContext<(open: boolean) => void>(() => {});

export function duration(item: Asset) {
  const sec = item.duration_ms / 1000;
  return sec < 60 ? sec.toFixed(2) + " 秒" : Math.floor(sec / 60) + ":" + (sec % 60).toFixed(2).padStart(5, "0");
}

export function shotLabel(item: Pick<Asset, "first_shot" | "last_shot">) {
  return "第 " + item.first_shot + (item.first_shot === item.last_shot ? "" : "～" + item.last_shot) + " 镜";
}

export function DownloadAsset({ item, compact = false }: { item: Asset; compact?: boolean }) {
  const { can } = useAuth();
  const { showToast } = useToast();
  const [pending, setPending] = useState(false);
  if (!can(PERMS.CLIP_LAB_EXPORT)) return null;
  if (item.kind === "fragment") return <span className="text-xs theme-text-muted">片段过短，仅供预览</span>;
  async function save() {
    setPending(true);
    try { await library.download(item); }
    catch (e) { showToast(e instanceof Error ? e.message : "导出失败", "error"); }
    finally { setPending(false); }
  }
  return <button type="button" disabled={pending} onClick={save} title={"导出 " + item.display_name}
    aria-label={"导出 " + item.display_name}
    className={"inline-flex items-center justify-center gap-1.5 shrink-0 rounded-xl h-9 text-sm disabled:opacity-50 " +
      (compact ? "theme-btn-secondary w-9" : "theme-btn-primary px-4")}>
    {pending ? <LoaderCircle size={15} className="animate-spin" /> : <Download size={15} />}
    {!compact && (pending ? "导出中" : "导出 MP4")}
  </button>;
}

function useAssetMedia(item: Asset, part: "preview" | "cover" | "playback", enabled = true) {
  const { can } = useAuth();
  const edition = part === "playback" && (item.kind === "fragment" || !can(PERMS.CLIP_LAB_EXPORT))
    ? "preview" : part;
  const [url, setUrl] = useState("");
  const [error, setError] = useState("");
  const [retry, setRetry] = useState(0);
  useEffect(() => {
    setUrl("");
    setError("");
    if (!enabled) return;
    const controller = new AbortController();
    let src = "";
    library.media(item, edition, controller.signal).then(file => {
      if (!controller.signal.aborted) {
        src = URL.createObjectURL(file);
        setUrl(src);
      }
    }).catch(e => { if (!controller.signal.aborted) setError(e.message || "加载媒体失败"); });
    return () => { controller.abort(); if (src) URL.revokeObjectURL(src); };
  }, [item.id, item.segment, item.original, edition, enabled, retry]);
  return { url, error, retry: () => setRetry(n => n + 1), fail: () => setError("无法播放该片段") };
}

export function AssetMedia({ item, player = false, suspended = false }: {
  item: Asset; player?: boolean; suspended?: boolean;
}) {
  const { url, error, retry, fail } = useAssetMedia(item, player ? "playback" : "cover");
  const video = useRef<HTMLVideoElement>(null);
  useEffect(() => {
    const el = video.current;
    if (!suspended || !el || el.paused) return;
    el.pause();
    return () => { if (el.isConnected) void el.play().catch(() => {}); };
  }, [suspended]);
  if (player) {
    if (error) return <button className="text-sm text-white/80 px-6" onClick={retry}>
      {error} · 重新加载</button>;
    return url ? <video ref={video} className="h-full w-full object-contain" controls autoPlay={!suspended} playsInline src={url}
      onError={fail} /> :
      <div className="flex items-center gap-2 text-white/75 text-sm"><LoaderCircle size={16} className="animate-spin" />正在载入原速预览</div>;
  }
  return url ? <img alt="" className="absolute inset-0 size-full object-cover object-[center_40%] transition-transform duration-300 group-hover:scale-105" src={url} />
    : <Film className="text-white/50" aria-hidden />;
}

function Thumbnail({ item }: { item: Asset }) {
  const button = useRef<HTMLButtonElement>(null);
  const dialog = useRef<HTMLDialogElement>(null);
  const setPreviewOpen = useContext(SetPreviewOpen);
  const [visible, setVisible] = useState(false);
  const [mode, setMode] = useState<"idle" | "waiting" | "hover" | "open">("idle");
  const cover = useAssetMedia(item, "cover", visible);
  const preview = useAssetMedia(item, mode === "open" ? "playback" : "preview", mode === "hover" || mode === "open");
  useEffect(() => {
    const observer = new IntersectionObserver(entries => {
      if (entries.some(entry => entry.isIntersecting)) {
        setVisible(true);
        observer.disconnect();
      }
    }, { rootMargin: "120px" });
    observer.observe(button.current!);
    return () => observer.disconnect();
  }, []);
  useEffect(() => {
    if (mode === "waiting") {
      const timer = window.setTimeout(() => setMode("hover"), 160);
      return () => window.clearTimeout(timer);
    }
    if (mode === "open") {
      const box = dialog.current!;
      setPreviewOpen(true);
      box.showModal();
      return () => { box.close(); setPreviewOpen(false); };
    }
  }, [mode, setPreviewOpen]);

  const label = "预览" + (item.has_children ? "组合" : "片段") + " · " + item.display_name;
  const close = () => setMode("idle");
  return <>
    <button type="button" ref={button} aria-label={label} aria-haspopup="dialog"
      onPointerMove={e => { if (e.pointerType === "mouse" && mode === "idle") setMode("waiting"); }}
      onPointerLeave={() => setMode(current => current === "open" ? current : "idle")}
      onClick={() => setMode("open")}
      className={"relative grid place-items-center shrink-0 w-11 mr-3 aspect-[9/16] rounded-lg bg-black overflow-hidden " +
        "origin-left transition-transform duration-200 motion-reduce:transition-none focus-visible:outline-2 focus-visible:outline-[var(--accent-1)] " +
        (mode === "hover" ? "z-10 scale-[1.4] shadow-xl ring-1 ring-[var(--accent-1)]" : "")}>
      {cover.url ? <img alt="" src={cover.url} className="absolute inset-0 size-full object-contain" />
        : <Film className="text-white/50" size={18} />}
      {mode === "hover" && preview.url && !preview.error &&
        <video muted autoPlay loop playsInline src={preview.url} poster={cover.url || undefined}
          className="absolute inset-0 size-full object-contain" onError={preview.fail} />}
      {mode === "hover" && !preview.url && !preview.error &&
        <LoaderCircle aria-hidden size={16} className="absolute animate-spin text-white drop-shadow" />}
      {mode !== "hover" && <span className="absolute bottom-1 right-1 rounded bg-black/60 text-white p-1">
        {item.has_children ? <Layers size={11} /> : <Play size={11} fill="currentColor" />}
      </span>}
    </button>
    {mode === "open" && <dialog ref={dialog} aria-label={label}
      className="m-auto w-[min(92vw,480px)] rounded-2xl theme-modal shadow-2xl overflow-hidden backdrop:bg-black/65 backdrop:backdrop-blur-sm"
      onKeyDown={e => { if (e.key === "Escape") e.stopPropagation(); }}
      onCancel={e => { e.preventDefault(); close(); }}
      onClick={e => { if (e.target === e.currentTarget) close(); }}>
      <header className="flex gap-3 items-center py-3 px-4">
        <h3 className="font-semibold text-sm truncate">{item.display_name}</h3>
        <span className="text-xs theme-text-muted tabular-nums shrink-0 ml-auto">{duration(item)}</span>
        <ModalCloseButton closeLabel="关闭预览" onClose={close} />
      </header>
      <div className="h-[min(74dvh,800px)] bg-black grid place-items-center">
        {preview.error ? <button className="text-white text-sm" onClick={preview.retry}>{preview.error} · 重新加载</button>
          : preview.url ? <video controls autoPlay playsInline src={preview.url} poster={cover.url || undefined}
            onError={preview.fail} className="size-full min-h-0 object-contain" />
          : <LoaderCircle className="animate-spin text-white" aria-label="加载预览" />}
      </div>
    </dialog>}
  </>;
}

function AssetRow({ item, select, matched, source = false }: {
  item: Asset; select: (a: Asset) => void; matched?: boolean; source?: boolean;
}) {
  return <div className="flex gap-3 items-center py-2.5 border-b border-[var(--border-subtle)] last:border-0">
    <Thumbnail item={item} />
    <button className="text-left flex items-center min-w-0 gap-2 flex-1 hover:text-[var(--accent-1)]"
      onClick={() => select(item)}>
      <span className="flex-1 min-w-0">
        <span className="block text-sm font-medium break-all">
          {matched && <span className="badge-emerald rounded px-1.5 py-0.5 mr-1.5 text-xs">匹配</span>}
          {item.display_name}
        </span>
        <span className="block text-xs theme-text-muted mt-1.5 tabular-nums">{item.has_children && "组合 · "}{duration(item)}</span>
        {source && <span className="block text-xs theme-text-muted truncate mt-1" title={item.original_name}>来源：{item.original_name}</span>}
      </span>
      <ChevronRight className="shrink-0" size={16} />
    </button>
    <DownloadAsset item={item} compact />
  </div>;
}

function Relatives({ item, select }: { item: Asset; select: (a: Asset) => void }) {
  const [data, setData] = useState<Related>();
  const [error, setError] = useState("");
  useEffect(() => {
    const ctrl = new AbortController();
    setData(undefined);
    setError("");
    library.related(item.id, ctrl.signal).then(res => {
      if (!ctrl.signal.aborted) setData(res);
    }).catch(e => { if (!ctrl.signal.aborted) setError(e.message); });
    return () => ctrl.abort();
  }, [item.id]);
  return <section className="space-y-3 mt-5">
    <h3 className="font-semibold text-sm">同类素材</h3>
    {error && <p className="text-xs theme-text-muted">{error}</p>}
    {data && <>
      {!data.alternatives.length && <p className="text-xs theme-text-muted">暂无其他来源的同类素材</p>}
      {data.alternatives.map(([first, ...others]) => <div key={first.id}>
        <AssetRow item={first} select={select} source />
        {others.length > 0 && <details className="pl-4">
          <summary className="text-xs cursor-pointer theme-text-accent">其他剪法 · {others.length}</summary>
          {others.map(a => <AssetRow item={a} key={a.id} select={select} source />)}
        </details>}
      </div>)}
      <h3 className="font-semibold text-sm">同源素材</h3>
      {!data.same_origin.length && <p className="text-xs theme-text-muted">暂无该素材的其他剪辑版本</p>}
      {data.same_origin.map(a => <AssetRow key={a.id} item={a} select={select} source />)}
    </>}
  </section>;
}

function CrossMatches({ item, select }: { item: Asset; select: (a: Asset) => void }) {
  const [data, setData] = useState<CrossVideoMatches>();
  useEffect(() => {
    const ctrl = new AbortController();
    setData(undefined);
    library.matches(item.id, ctrl.signal).then(res => {
      if (!ctrl.signal.aborted) setData(res);
    }).catch(() => {});
    return () => ctrl.abort();
  }, [item.id]);
  if (!data) return null;
  return <section className="space-y-2 mt-5 pt-3 border-t border-[var(--border-subtle)]">
    <h3 className="font-semibold text-sm">跨成片可精准互换素材</h3>
    {data.blocked_reason ? (
      <p className="text-xs text-[var(--tone-rose-text)]">{data.blocked_reason}</p>
    ) : (
      <>
        {data.exact_matches.length > 0 && (
          <div className="space-y-1">
            <div className="text-[11px] font-medium text-emerald-600">完全同指纹匹配（{data.exact_matches.length} 条）</div>
            {data.exact_matches.map(({ item: cand }) => (
              <AssetRow key={cand.id} item={cand} select={select} matched source />
            ))}
          </div>
        )}
        {data.semantic_matches.length > 0 && (
          <div className="space-y-1 pt-1">
            <div className="text-[11px] font-medium theme-text-muted">同部位语义兜底（{data.semantic_matches.length} 条）</div>
            {data.semantic_matches.map(({ item: cand, score }) => (
              <div key={cand.id}>
                <div className="text-[10px] theme-text-muted tabular-nums">相似度 {Math.round(score * 100)}%</div>
                <AssetRow item={cand} select={select} source />
              </div>
            ))}
          </div>
        )}
        {!data.exact_matches.length && !data.semantic_matches.length && (
          <p className="text-xs theme-text-muted">暂无其他成片中可互换的同类素材，继续拆解更多成片后会自动归集。</p>
        )}
      </>
    )}
  </section>;
}

function PlayerContent({ item, select, search }: { item: Asset; select: (a: Asset) => void; search: string }) {
  const [detail, setDetail] = useState<AssetDetail>();
  const [error, setError] = useState("");
  const [previewOpen, setPreviewOpen] = useState(false);
  useEffect(() => {
    const ctrl = new AbortController();
    library.detail(item, search, ctrl.signal).then(data => {
      if (!ctrl.signal.aborted) setDetail(data);
    }).catch(e => { if (!ctrl.signal.aborted) setError(e.message); });
    return () => ctrl.abort();
  }, [item, search]);
  return <SetPreviewOpen.Provider value={setPreviewOpen}>
    <div className="grid gap-5 max-md:-mb-6 md:grid-cols-[minmax(240px,0.85fr)_minmax(300px,1fr)]">
      <div className="rounded-2xl bg-black h-[42vh] md:h-[62vh] flex justify-center items-center overflow-hidden">
        <AssetMedia item={item} player suspended={previewOpen} />
      </div>
      <div className="min-w-0 flex flex-col gap-3 md:h-[62vh]">
        <div className="min-h-0 flex-1 md:overflow-y-auto md:pr-2">
          <div className="flex flex-wrap gap-3 justify-between items-center">
            <span className="text-sm font-semibold tabular-nums">{duration(item)}</span>
            <DownloadAsset item={item} />
          </div>
          <p className="mt-3 text-xs leading-relaxed theme-text-muted [overflow-wrap:anywhere] max-md:text-balance">来源：{item.original_name}</p>
          {item.v1_meta && (
            <div className="mt-3 rounded-xl border border-[var(--border-subtle)] bg-[var(--surface-inset)] p-3 space-y-2 text-xs">
              <div className="flex flex-wrap gap-1.5 items-center">
                <span className="badge-emerald px-2 py-0.5 rounded font-medium">
                  {item.v1_meta.level === "framework" ? "L3 框架" : item.v1_meta.level === "group" ? "L2 镜头组" : "L1 单镜"}
                </span>
                {item.v1_meta.fw_class_label && <span className="badge-sky px-2 py-0.5 rounded">{item.v1_meta.fw_class_label}{item.v1_meta.fw_subform_label ? ` / ${item.v1_meta.fw_subform_label}` : ""}</span>}
                {item.v1_meta.sg_function_label && <span className="badge-slate px-2 py-0.5 rounded">{item.v1_meta.sg_function_label}</span>}
                {item.v1_meta.replace_policy && REPLACE_POLICY_META[item.v1_meta.replace_policy] && (
                  <span className={"px-2 py-0.5 rounded border inline-flex items-center gap-1 " + REPLACE_POLICY_META[item.v1_meta.replace_policy].badge}>
                    <span className={"size-1.5 rounded-full " + REPLACE_POLICY_META[item.v1_meta.replace_policy].dot} />
                    {REPLACE_POLICY_META[item.v1_meta.replace_policy].label}
                  </span>
                )}
                {typeof item.v1_meta.confidence === "number" && (
                  <span className={"px-2 py-0.5 rounded border tabular-nums " + (item.v1_meta.needs_review ? "badge-amber" : "badge-emerald")}>
                    置信度 {Math.round(item.v1_meta.confidence * 100)}%
                  </span>
                )}
              </div>
              {item.v1_meta.slot_key && (
                <div className="rounded-lg bg-[var(--surface)] border border-[var(--border-subtle)] px-2.5 py-1.5 text-[11px] font-mono break-all">
                  标准替换指纹：{item.v1_meta.sg_function_label} | {item.v1_meta.subject_zone_label} | {item.v1_meta.canonical_intent}
                </div>
              )}
              <div className="flex flex-wrap gap-x-3 gap-y-1 theme-text-muted">
                {item.v1_meta.persona && <span>人设：{item.v1_meta.persona}{item.v1_meta.persona_role_label ? `（${item.v1_meta.persona_role_label}）` : ""}</span>}
                {item.v1_meta.audio_mode_label && <span>音轨：{item.v1_meta.audio_mode_label}</span>}
                {item.v1_meta.has_festival_timing && <span className="text-orange-600 font-medium">节日时效：{item.v1_meta.festival_tag || "大促节点"}</span>}
                {item.v1_meta.context_dependent && <span className="text-amber-600">依赖前文语境</span>}
                {item.v1_meta.is_aigc && <span className="text-amber-600">含 AIGC</span>}
                {item.v1_meta.trimmable_label && <span>裁剪：{item.v1_meta.trimmable_label}</span>}
              </div>
              {item.v1_meta.action_tags && item.v1_meta.action_tags.length > 0 && (
                <div className="flex flex-wrap gap-1 pt-1">
                  {item.v1_meta.action_tags.map(tag => (
                    <span key={tag} className="px-2 py-0.5 rounded-full border border-[var(--border-subtle)] bg-[var(--surface)]">{tag}</span>
                  ))}
                </div>
              )}
              {item.v1_meta.visual_summary && <p className="theme-text-main leading-relaxed">{item.v1_meta.visual_summary}</p>}
              {item.v1_meta.doubts && item.v1_meta.doubts.length > 0 && (
                <p className="text-[var(--tone-amber-text)]">复核提示：{item.v1_meta.doubts.join("；")}</p>
              )}
              {item.v1_meta.semantic_markers && item.v1_meta.semantic_markers.length > 0 && (
                <div className="pt-1 border-t border-[var(--border-subtle)] space-y-1">
                  <div className="font-medium theme-text-main">长镜软转折点</div>
                  {item.v1_meta.semantic_markers.map((mk, idx) => (
                    <div key={idx} className="theme-text-muted tabular-nums">
                      {mk.time_sec.toFixed(2)}s · {mk.desc}
                    </div>
                  ))}
                </div>
              )}
            </div>
          )}
          {!item.v1_meta && item.groups.length > 0 && <div className="flex flex-wrap gap-2 text-xs mt-3">
            {item.groups.map(group => <span key={group} className="badge-slate px-2 py-1 rounded-lg">{group}</span>)}
          </div>}
          {error && <p className="text-sm theme-text-muted mt-4">{error}</p>}
          {detail && detail.segments.length > 0 && <section className="mt-5">
            <h3 className="text-sm font-semibold">可独立使用的动作</h3>
            {detail.segments.map(part => <AssetRow key={part.segment} item={part} select={select} />)}
          </section>}
          {detail && detail.children.length > 0 && <section className="mt-5">
            <h3 className="text-sm font-semibold">组合内容</h3>
            {detail.children.map(child => <AssetRow key={child.id} item={child} select={select}
              matched={detail.matched_children.includes(child.id)} />)}
          </section>}
          {item.v1_meta && <CrossMatches item={item} select={select} />}
          {item.portrait && <Relatives item={item} select={select} />}
        </div>
        <div className="flex items-center gap-3 pt-3 border-t border-[var(--border-subtle)] max-md:sticky max-md:-bottom-6 max-md:z-20 max-md:pb-6 max-md:bg-[var(--modal-bg)]">
          {detail?.parent && <button type="button" title={detail.parent.display_name}
            className="inline-flex items-center gap-1.5 min-w-0 text-sm theme-text-accent hover:underline"
            onClick={() => select(detail.parent!)}>
            <Layers className="shrink-0" size={15} />
            {item.segment == null ? "查看所属组合" : "查看完整单镜"}
          </button>}
          <UsageCount count={detail?.item.usage_count ?? item.usage_count} />
        </div>
      </div>
    </div>
  </SetPreviewOpen.Provider>;
}

export function LibraryPlayer({ initial, search, close, remove }: { initial: Asset; search: string; close: () => void;
  remove: ReturnType<typeof useCatalogDelete>["single"] }) {
  const [history, setHistory] = useState([initial]);
  const item = history[history.length - 1];
  return <Modal open onClose={close} title={item.display_name} subtitle={[item.category, item.subtype, item.person].filter(v => v && v !== item.display_name).join(" · ")}
    maxWidthClass="max-w-4xl">
    {history.length > 1 && <button className="theme-text-accent inline-flex gap-1 items-center text-sm mb-3"
      onClick={() => setHistory(h => h.slice(0, -1))}><ArrowLeft size={15} />返回上一条</button>}
    <PlayerContent key={item.id + "/" + item.segment} item={item} search={search} select={next => setHistory(h => [...h, next])} />
    <ModalActions className="mt-4 max-md:mt-8 empty:hidden">
      {item.segment == null && remove(item)}
    </ModalActions>
  </Modal>;
}
