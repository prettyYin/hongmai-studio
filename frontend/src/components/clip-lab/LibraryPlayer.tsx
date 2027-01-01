import { MediaImage } from "@/components/MediaImage";
import { createContext, useContext, useEffect, useRef, useState } from "react";
import { ArrowLeft, ChevronRight, Download, Film, Layers, LoaderCircle, Play } from "lucide-react";
import { Modal, ModalCloseButton } from "@/components/Modal";
import { UsageCount } from "./ClipCardMetrics";
import type { useCatalogDelete } from "./useCatalogDelete";
import { useToast } from "@/components/Toast";
import { useClipPlayback } from "./useClipPlayback";
import { useAuth } from "@/lib/auth";
import { PERMS } from "@/lib/permissions";
import { library, type Asset, type AssetDetail, type CrossVideoMatches, type Related, type V1AssetMeta } from "@/lib/clipLibrary";

const GENERIC_PERSONA_RE = /通用|多位|多人|单人|女生|男生|素人|主讲|模特|博主|未知|路人|受访/;

function levelLabel(level?: V1AssetMeta["level"]) {
  if (level === "framework") return "整段框架";
  if (level === "group") return "镜头组";
  return "单个镜头";
}

function formatNamedPersona(meta?: V1AssetMeta | null) {
  const persona = meta?.persona?.trim();
  if (!persona) return null;
  if (meta?.persona_role === "GENERIC" || meta?.persona_role === "UGC") return null;
  if (GENERIC_PERSONA_RE.test(persona)) return null;
  return `${persona}${meta?.persona_role_label ? `（${meta.persona_role_label}）` : ""}`;
}

function rowDisplayTitle(item: Asset, preferSummary: boolean) {
  const summary = item.v1_meta?.visual_summary?.trim();
  return preferSummary && summary ? summary : item.display_name;
}

function formatZone(zone?: string) {
  return zone ? zone.replace(/\s*·\s*/g, " ") : "";
}

const SetPreviewOpen = createContext<(open: boolean) => void>(() => {});

export function duration(item: Asset) {
  const sec = item.duration_ms / 1000;
  return sec < 60 ? sec.toFixed(2) + " 秒" : Math.floor(sec / 60) + ":" + (sec % 60).toFixed(2).padStart(5, "0");
}

export function shotLabel(item: Pick<Asset, "first_shot" | "last_shot">) {
  return "第 " + item.first_shot + (item.first_shot === item.last_shot ? "" : "～" + item.last_shot) + " 镜";
}

export function DownloadAsset({ item, compact = false, mediaEdition = "default" }: {
  item: Asset; compact?: boolean; mediaEdition?: "default" | "original";
}) {
  const { can } = useAuth();
  const { showToast } = useToast();
  const [pending, setPending] = useState(false);
  if (!can(PERMS.CLIP_LAB_EXPORT)) return null;
  if (item.kind === "fragment") return <span className="text-xs theme-text-muted">片段过短，仅供预览</span>;
  async function save() {
    setPending(true);
    try { await library.download(item, mediaEdition); }
    catch (e) { showToast(e instanceof Error ? e.message : "导出失败", "error"); }
    finally { setPending(false); }
  }
  return <button type="button" disabled={pending} onClick={save} title={"导出 " + item.display_name}
    aria-label={"导出 " + item.display_name}
    className={"inline-flex items-center justify-center gap-1.5 shrink-0 rounded-xl h-9 text-sm disabled:opacity-50 " +
      (compact ? "theme-btn-secondary w-9" : "theme-btn-primary px-4")}>
    {pending ? <LoaderCircle size={15} className="animate-spin" /> : <Download size={15} />}
    {!compact && (pending ? "导出中" : (mediaEdition === "original" ? "导出原声 MP4" : "导出 MP4"))}
  </button>;
}

function useAssetMedia(item: Asset, part: "preview" | "cover" | "playback", enabled = true, mediaEdition: "default" | "original" = "default") {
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
    library.media(item, edition, controller.signal, mediaEdition).then(file => {
      if (!controller.signal.aborted) {
        src = URL.createObjectURL(file);
        setUrl(src);
      }
    }).catch(e => { if (!controller.signal.aborted) setError(e.message || "加载媒体失败"); });
    return () => { controller.abort(); if (src) URL.revokeObjectURL(src); };
  }, [item.id, item.segment, item.original, edition, mediaEdition, enabled, retry]);
  return { url, error, retry: () => setRetry(n => n + 1), fail: () => setError("无法播放该片段") };
}

export function AssetMedia({ item, player = false, suspended = false, mediaEdition = "default" }: {
  item: Asset; player?: boolean; suspended?: boolean; mediaEdition?: "default" | "original";
}) {
  const playback = useClipPlayback();
  const { url } = useAssetMedia(item, "cover", !player, mediaEdition);
  const video = useRef<HTMLVideoElement>(null);
  const [videoErr, setVideoErr] = useState("");
  useEffect(() => { setVideoErr(""); }, [item.id, item.segment, mediaEdition]);
  useEffect(() => {
    const el = video.current;
    if (!suspended || !el || el.paused) return;
    el.pause();
    return () => { if (el.isConnected) void el.play().catch(() => {}); };
  }, [suspended]);
  if (player) {
    const qs = new URLSearchParams();
    if (item.segment != null) qs.set("segment", String(item.segment));
    if (mediaEdition === "original") qs.set("edition", "original");
    const streamUrl = playback.base
      ? `${playback.base}/assets/${item.id}${qs.toString() ? "?" + qs.toString() : ""}`
      : "";
    if (playback.error || videoErr) {
      return <button className="text-sm text-white/80 px-6" onClick={() => { setVideoErr(""); playback.retry(); }}>
        {playback.error || videoErr} 重新加载</button>;
    }
    return streamUrl ? (
      <video ref={video} key={streamUrl} className="h-full w-full object-contain"
        controls autoPlay={!suspended} playsInline preload="auto" src={streamUrl}
        onError={() => setVideoErr("无法播放该片段")} />
    ) : (
      <div className="flex items-center gap-2 text-white/75 text-sm"><LoaderCircle size={16} className="animate-spin" />正在准备预览</div>
    );
  }
  return url ? <MediaImage fallback={<Film className="text-white/50" />} alt="" className="absolute inset-0 size-full object-cover object-[center_30%] transition-transform duration-300 group-hover:scale-105" src={url} />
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

  const label = "预览" + (item.has_children ? "组合" : "片段") + " " + item.display_name;
  const close = () => setMode("idle");
  return <>
    <button type="button" ref={button} aria-label={label} aria-haspopup="dialog"
      onPointerMove={e => { if (e.pointerType === "mouse" && mode === "idle") setMode("waiting"); }}
      onPointerLeave={() => setMode(current => current === "open" ? current : "idle")}
      onClick={() => setMode("open")}
      className={"relative grid place-items-center shrink-0 w-11 mr-3 aspect-[9/16] rounded-lg bg-black overflow-hidden " +
        "origin-left transition-transform duration-200 motion-reduce:transition-none focus-visible:outline-2 focus-visible:outline-[var(--accent-1)] " +
        (mode === "hover" ? "z-10 scale-[1.4] shadow-xl ring-1 ring-[var(--accent-1)]" : "")}>
      {cover.url ? <MediaImage fallback={<Film />} alt="" src={cover.url} className="absolute inset-0 size-full object-cover" />
        : <Film className="text-white/50" size={18} />}
      {mode === "hover" && preview.url && !preview.error &&
        <video muted autoPlay loop playsInline src={preview.url} poster={cover.url || undefined}
          className="absolute inset-0 size-full object-cover" onError={preview.fail} />}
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
        {preview.error ? <button className="text-white text-sm" onClick={preview.retry}>{preview.error} 重新加载</button>
          : preview.url ? <video controls autoPlay playsInline src={preview.url} poster={cover.url || undefined}
            onError={preview.fail} className="size-full min-h-0 object-contain" />
          : <LoaderCircle className="animate-spin text-white" aria-label="加载预览" />}
      </div>
    </dialog>}
  </>;
}

function AssetRow({ item, select, matched, source = false, preferSummary = false }: {
  item: Asset; select: (a: Asset) => void; matched?: boolean; source?: boolean; preferSummary?: boolean;
}) {
  return <div className="flex gap-3 items-center py-2.5 border-b border-[var(--border-subtle)] last:border-0">
    <Thumbnail item={item} />
    <button className="text-left flex items-center min-w-0 gap-2 flex-1 hover:text-[var(--accent-1)]"
      onClick={() => select(item)}>
      <span className="flex-1 min-w-0">
        <span className="block text-sm font-medium break-all">
          {matched && <span className="badge-emerald rounded px-1.5 py-0.5 mr-1.5 text-xs">匹配</span>}
          {rowDisplayTitle(item, preferSummary)}
        </span>
        <span className="block text-xs theme-text-muted mt-1.5 tabular-nums">{item.has_children && "组合 "}{duration(item)}</span>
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
          <summary className="text-xs cursor-pointer theme-text-accent">其他剪法 {others.length}</summary>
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
  if (!data || data.blocked_reason) return null;
  const allMatches = [...data.exact_matches, ...data.semantic_matches];
  if (allMatches.length === 0) return null;
  return <section className="space-y-1.5 mt-5 pt-4 border-t border-[var(--border-subtle)]">
    <h3 className="flex items-center gap-2 font-semibold text-sm">
      可互换同类素材
      <span className="rounded-full bg-[var(--surface-inset)] px-2 py-0.5 text-[11px] font-semibold theme-text-muted tabular-nums">
        {allMatches.length}
      </span>
    </h3>
    {allMatches.map(({ item: cand }) => (
      <AssetRow key={cand.id} item={cand} select={select} source />
    ))}
  </section>;
}

function PlayerContent({ item, select, search, deleteAction }: {
  item: Asset; select: (a: Asset) => void; search: string; deleteAction?: React.ReactNode;
}) {
  const [detail, setDetail] = useState<AssetDetail>();
  const [error, setError] = useState("");
  const [previewOpen, setPreviewOpen] = useState(false);
  const [mediaEdition, setMediaEdition] = useState<"default" | "original">("default");
  const hasCleanEdition = !!item.v1_meta?.clean_edition;
  const v1 = item.v1_meta;
  const namedPersona = formatNamedPersona(v1);
  const categoryParts = v1
    ? [levelLabel(v1.level), v1.fw_class_label, v1.sg_function_label].filter(Boolean)
    : Array.from(new Set([item.category, item.subtype, ...item.groups].filter((x): x is string => Boolean(x))));
  const zoneText = formatZone(v1?.subject_zone_label);
  const showAlerts = Boolean(v1?.has_festival_timing || v1?.is_aigc);
  useEffect(() => {
    setMediaEdition("default");
  }, [item.id]);
  useEffect(() => {
    const ctrl = new AbortController();
    library.detail(item, search, ctrl.signal).then(data => {
      if (!ctrl.signal.aborted) setDetail(data);
    }).catch(e => { if (!ctrl.signal.aborted) setError(e.message); });
    return () => ctrl.abort();
  }, [item, search]);
  return <SetPreviewOpen.Provider value={setPreviewOpen}>
    <div className="grid gap-5 max-md:-mb-2 md:grid-cols-[minmax(240px,0.85fr)_minmax(300px,1fr)]">
      <div className="flex flex-col gap-2.5">
        <div className="rounded-2xl bg-black h-[42vh] md:h-[58vh] flex justify-center items-center overflow-hidden">
          <AssetMedia item={item} player suspended={previewOpen} mediaEdition={hasCleanEdition ? mediaEdition : "default"} />
        </div>
        {hasCleanEdition && (
          <div className="flex items-center justify-center gap-1.5 rounded-xl bg-[var(--surface-inset)] p-1 text-xs">
            <button type="button"
              onClick={() => setMediaEdition("default")}
              className={"flex-1 rounded-lg py-1.5 px-2.5 font-medium transition-colors " +
                (mediaEdition === "default" ? "bg-[var(--surface)] text-emerald-600 shadow-sm" : "theme-text-muted hover:text-[var(--text-main)]")}>
              干净无声版（已去字幕）
            </button>
            <button type="button"
              onClick={() => setMediaEdition("original")}
              className={"flex-1 rounded-lg py-1.5 px-2.5 font-medium transition-colors " +
                (mediaEdition === "original" ? "bg-[var(--surface)] theme-text-accent shadow-sm" : "theme-text-muted hover:text-[var(--text-main)]")}>
              回听原声原画
            </button>
          </div>
        )}
      </div>
      <div className="min-w-0 flex flex-col md:h-[62vh]">
        <div className="min-h-0 flex-1 md:overflow-y-auto md:pr-2">
          <div className="flex flex-wrap gap-3 justify-between items-center">
            <span className="text-base font-bold tabular-nums">{duration(item)}</span>
            <DownloadAsset item={item} mediaEdition={hasCleanEdition ? mediaEdition : "default"} />
          </div>
          <div className="mt-3.5 rounded-xl border border-[var(--border-subtle)] bg-[var(--surface-inset)] px-3.5 py-1 text-xs divide-y divide-[var(--border-subtle)]">
            {categoryParts.length > 0 && (
              <div className="flex items-baseline gap-3.5 py-2.5 leading-relaxed">
                <span className="w-9 shrink-0 theme-text-muted">分类</span>
                <span className="min-w-0 theme-text-main [overflow-wrap:anywhere]">{categoryParts.join(" ")}</span>
              </div>
            )}
            {zoneText && (
              <div className="flex items-baseline gap-3.5 py-2.5 leading-relaxed">
                <span className="w-9 shrink-0 theme-text-muted">部位</span>
                <span className="min-w-0 theme-text-main [overflow-wrap:anywhere]">{zoneText}</span>
              </div>
            )}
            {namedPersona && (
              <div className="flex items-baseline gap-3.5 py-2.5 leading-relaxed">
                <span className="w-9 shrink-0 theme-text-muted">人物</span>
                <span className="min-w-0 theme-text-main [overflow-wrap:anywhere]">{namedPersona}</span>
              </div>
            )}
            <div className="flex items-baseline gap-3.5 py-2.5 leading-relaxed">
              <span className="w-9 shrink-0 theme-text-muted">来源</span>
              <span className="min-w-0 theme-text-main [overflow-wrap:anywhere]">{item.original_name}</span>
            </div>
            {showAlerts && (
              <div className="flex items-center gap-3.5 py-2.5 leading-relaxed">
                <span className="w-9 shrink-0 theme-text-muted">提醒</span>
                <div className="flex flex-wrap gap-1.5 min-w-0">
                  {v1?.has_festival_timing && (
                    <span className="badge-amber rounded-md px-2 py-0.5 font-medium">
                      节日时效 {v1.festival_tag || "大促节点"}
                    </span>
                  )}
                  {v1?.is_aigc && (
                    <span className="badge-amber rounded-md px-2 py-0.5 font-medium">含 AIGC</span>
                  )}
                </div>
              </div>
            )}
          </div>
          {error && <p className="text-sm theme-text-muted mt-4">{error}</p>}
          {detail && detail.segments.length > 0 && <section className="mt-5">
            <h3 className="text-sm font-semibold">可独立使用的动作</h3>
            {detail.segments.map(part => <AssetRow key={part.segment} item={part} select={select} />)}
          </section>}
          {detail && detail.children.length > 0 && <section className="mt-5">
            <h3 className="flex items-center gap-2 text-sm font-semibold">
              包含镜头
              <span className="rounded-full bg-[var(--surface-inset)] px-2 py-0.5 text-[11px] font-semibold theme-text-muted tabular-nums">
                {detail.children.length}
              </span>
            </h3>
            {detail.children.map(child => <AssetRow key={child.id} item={child} select={select} preferSummary
              matched={detail.matched_children.includes(child.id)} />)}
          </section>}
          {detail && (detail.visual_variants?.length ?? 0) > 0 && <section className="space-y-1.5 mt-5 pt-4 border-t border-[var(--border-subtle)]">
            <h3 className="flex items-center gap-2 font-semibold text-sm">
              同画面不同时长版本
              <span className="rounded-full bg-[var(--surface-inset)] px-2 py-0.5 text-[11px] font-semibold theme-text-muted tabular-nums">
                {detail.visual_variants!.length}
              </span>
            </h3>
            {detail.visual_variants!.map(variant => (
              <AssetRow key={variant.id} item={variant} select={select} source />
            ))}
          </section>}
          {v1 && <CrossMatches item={item} select={select} />}
          {item.portrait && <Relatives item={item} select={select} />}
        </div>
      </div>
    </div>
    <div className="mt-4 pt-3 border-t border-[var(--border-subtle)] flex flex-wrap items-center gap-4 max-md:sticky max-md:-bottom-6 max-md:z-20 max-md:pb-6 max-md:bg-[var(--modal-bg)]">
      {detail?.parent && <button type="button" title={detail.parent.display_name}
        className="inline-flex items-center gap-1.5 min-w-0 text-sm theme-text-accent hover:underline"
        onClick={() => select(detail.parent!)}>
        <Layers className="shrink-0" size={15} />
        {item.segment == null ? "查看所属组合" : "查看完整单镜"}
      </button>}
      <div className="ml-auto flex items-center gap-4">
        <UsageCount count={detail?.item.usage_count ?? item.usage_count} />
        {deleteAction}
      </div>
    </div>
  </SetPreviewOpen.Provider>;
}

export function LibraryPlayer({ initial, search, close, remove }: { initial: Asset; search: string; close: () => void;
  remove: ReturnType<typeof useCatalogDelete>["single"] }) {
  const [history, setHistory] = useState([initial]);
  const item = history[history.length - 1];
  return <Modal open onClose={close} title={item.display_name} maxWidthClass="max-w-4xl">
    {history.length > 1 && <button className="theme-text-accent inline-flex gap-1 items-center text-sm mb-3"
      onClick={() => setHistory(h => h.slice(0, -1))}><ArrowLeft size={15} />返回上一条</button>}
    <PlayerContent key={item.id + "/" + item.segment} item={item} search={search}
      select={next => setHistory(h => [...h, next])}
      deleteAction={item.segment == null ? remove(item) : null} />
  </Modal>;
}
