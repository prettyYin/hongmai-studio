import { MediaImage } from "@/components/MediaImage";
import { useEffect, useMemo, useRef, useState } from "react";
import { Link, useLocation, useNavigationType, useSearchParams } from "react-router-dom";
import { ChevronDown, ChevronRight, Columns2, Download, Film, FolderOpen, GitBranch, LayoutGrid, ListChecks, LoaderCircle, Play, Trash2, X } from "lucide-react";
import { Pagination } from "@/components/Pagination";
import { DEFAULT_GRID_PAGE_SIZE, PAGE_SIZES, pageCount } from "@/lib/pagination";
import { BrandSpuBadges } from "@/components/BrandSpuBadges";
import { BrandSpuFilterBar } from "@/components/BrandSpuFilterBar";
import { useConfirm } from "@/components/ConfirmDialog";
import { Modal } from "@/components/Modal";
import { useToast } from "@/components/Toast";
import { useAuth } from "@/lib/auth";
import { PERMS } from "@/lib/permissions";
import { remix } from "@/lib/clipRemix";
import { useClipPlatforms } from "@/lib/clipPlatforms";
import { percent, studio, type Output } from "@/lib/clipStudio";
import {
  pickDownloadDirectory,
  runResilientBatchDownload,
  supportsDirectoryDownload,
  type BatchDownloadProgress,
  type DirectoryHandleLike,
  type DownloadItem,
} from "@/lib/resilientDownload";
import { ClipCardMetrics } from "@/components/clip-lab/ClipCardMetrics";
import { ProgressBar, Waiting } from "@/components/clip-lab/ClipProgress";
import { outputBanner, outputProgress } from "@/lib/clipProgress";
import { ClipHeader, clipGrid, clipButton as button, clipSelect as select, useClipBrands } from "@/components/clip-lab/ClipHeader";
import { DateRangePicker } from "@/components/DateRangePicker";

const states = { ready: "已生成", processing: "生成中", queued: "等待生成", failed: "生成失败", cancelled: "已取消" };
const finished = (row: Output) => !["queued","processing"].includes(row.status);
const failure = (e: unknown) => e instanceof Error ? e.message : "操作失败";
const duration = (seconds: number) => Math.floor(seconds / 60) + ":" + String(Math.floor(seconds % 60)).padStart(2, "0");
const formatMb = (bytes: number) => (bytes / (1024 * 1024)).toFixed(1) + " MB";
const formatSpeed = (bps: number) => bps >= 1024 * 1024 ? (bps / (1024 * 1024)).toFixed(2) + " MB/s" : Math.max(0, Math.round(bps / 1024)) + " KB/s";

function Media({ id, video = false }: { id: number; video?: boolean }) {
  const [url, setUrl] = useState("");
  const [attempt, setAttempt] = useState(0);
  const [error, setError] = useState("");
  const placeholder = useRef<HTMLSpanElement>(null);
  useEffect(() => {
    const ctrl = new AbortController();
    let link = "";
    const load = () => (video ? remix.preview : studio.cover)(id, ctrl.signal).then(blob => {
      if (!ctrl.signal.aborted) { link = URL.createObjectURL(blob); setUrl(link); }
    }).catch(e => { if (!ctrl.signal.aborted) setError(failure(e)); });
    // Cover requests use authenticated fetch, so defer them before creating blob URLs.
    let observer: IntersectionObserver | undefined;
    if (!video && placeholder.current && typeof IntersectionObserver !== "undefined") {
      observer = new IntersectionObserver(([entry]) => {
        if (!entry.isIntersecting) return;
        observer?.disconnect();
        load();
      }, { rootMargin: "320px 0px" });
      observer.observe(placeholder.current);
    } else load();
    return () => { observer?.disconnect(); ctrl.abort(); if (link) URL.revokeObjectURL(link); };
  }, [id, video, attempt]);
  if (error) return video ? <div role="status" className="grid place-items-center gap-3 py-8 text-sm">
    {error}
    <button type="button" className="theme-btn-secondary px-3 py-2 rounded-lg" onClick={() => {
      setUrl("");
      setError("");
      setAttempt(n => n + 1);
    }}>重新加载</button>
  </div> : <Film size={24} className="theme-text-muted" />;
  if (!url) return <span ref={placeholder} className="grid size-full place-items-center">
    {video ? <Waiting>正在载入视频</Waiting> : <LoaderCircle size={18} className="motion-safe:animate-spin" />}
  </span>;
  return video ? <video controls autoPlay playsInline className="w-full max-h-[68vh] bg-black" src={url} onError={() => setError("成片暂时无法播放")} /> :
    <MediaImage fallback={<Film size={18} />} src={url} alt="" className="absolute inset-0 size-full object-cover object-[center_30%] motion-safe:transition-transform duration-300 motion-safe:group-hover:scale-105" />;
}

export function ClipOutputsPage() {
  const [params, setParams] = useSearchParams();
  const { search, state } = useLocation();
  const navigation = useNavigationType();
  const { batch = "", brandId, productId, scope, page: requestedPage, pageSize: requestedSize, view, filters, ...savedFilters } = Object.fromEntries(params);
  const pageSize = PAGE_SIZES.find(size => size === Number(requestedSize)) ?? DEFAULT_GRID_PAGE_SIZE;
  const brand = Number(brandId) || null;
  const product = Number(productId) || null;
  const mine = scope ? scope === "mine" : undefined;
  const flat = view !== "batch";
  const more = filters === "open";
  const { can } = useAuth();
  const platforms = useClipPlatforms();
  const confirm = useConfirm();
  const { showToast } = useToast();
  const allowed = can(PERMS.CLIP_LAB_EXPORT);
  const [admin, setAdmin] = useState(false);
  const [items, setItems] = useState<Output[]>([]);
  const batches = useMemo(() => outputProgress(items), [items]);
  const batchLabels = useMemo(() => {
    const map = new Map<string, string>();
    for (const o of items) {
      if (map.has(o.batch)) continue;
      const count = batches.get(o.batch)?.total ?? 1;
      const ts = o.time.slice(5, 16).replace("T", " ").replace("-", "/");
      map.set(o.batch, `${ts} ${o.product || o.name} ${count} 条`);
    }
    return map;
  }, [items, batches]);
  const currentId = savedFilters.group || batch;
  const currentBatch = batches.get(currentId);
  const banner = outputBanner(currentBatch);
  // A quick look at failed jobs should never overwrite the user's filters.
  const [failureBatch, setFailureBatch] = useState("");
  const showingFailures = !!currentBatch?.failed && failureBatch === currentId;
  const filter: Record<string, string> = showingFailures ? { group: currentId, status: "failed" } : savedFilters;
  // A new submission may finish before the first poll. Back and reload also
  // restore location state, but must never replay an old success notification.
  const watched = useRef(new Set<string>(navigation === "PUSH" && batch && state?.submittedBatch === batch ? [batch] : []));
  const [opened, setOpened] = useState<string[]>(state?.outputs?.opened ?? (batch ? [batch] : []));
  const returnId = useRef<number | undefined>(state?.outputs?.id);
  const [preview, setPreview] = useState<Output>();
  const [selecting, setSelecting] = useState(false);
  const [selected, setSelected] = useState<number[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [operation, setOperation] = useState<{ label: string; id?: number }>();
  const busy = !!operation;
  const [batchDl, setBatchDl] = useState<BatchDownloadProgress>();
  const batchDlCtrl = useRef<AbortController | null>(null);
  const resumeBatchRef = useRef<{ dirHandle: DirectoryHandleLike; items: DownloadItem[]; nextIndex: number } | null>(null);
  const batchDlActive = batchDl?.status === "downloading" || batchDl?.status === "retrying";
  const [retry, setRetry] = useState(0);
  useEffect(() => {
    if (!batchDlActive) return;
    const onBeforeUnload = (e: BeforeUnloadEvent) => {
      e.preventDefault();
      e.returnValue = "";
    };
    window.addEventListener("beforeunload", onBeforeUnload);
    return () => window.removeEventListener("beforeunload", onBeforeUnload);
  }, [batchDlActive]);
  useEffect(() => () => { batchDlCtrl.current?.abort(); }, []);
  async function startResilientBatch(dirHandle: DirectoryHandleLike, items: DownloadItem[], startIndex = 0) {
    const ctrl = new AbortController();
    batchDlCtrl.current = ctrl;
    resumeBatchRef.current = { dirHandle, items, nextIndex: startIndex };
    const initialCompletedBytes = items
      .slice(0, startIndex)
      .reduce((sum, item) => sum + Math.max(0, item.size_bytes || 0), 0);
    try {
      const res = await runResilientBatchDownload(dirHandle, items, {
        startIndex,
        initialCompletedBytes,
        onProgress: progress => {
          if (resumeBatchRef.current && progress.completedFiles > resumeBatchRef.current.nextIndex) {
            resumeBatchRef.current.nextIndex = progress.completedFiles;
          }
          setBatchDl(progress);
        },
        signal: ctrl.signal,
      });
      if (!res.cancelled) {
        resumeBatchRef.current = null;
        showToast(`已将 ${res.completed} 条成片全部保存到所选文件夹`, "success", 5000);
      }
    } catch (e) {
      showToast(failure(e), "error", 6000);
    } finally {
      if (batchDlCtrl.current === ctrl) batchDlCtrl.current = null;
    }
  }
  function update(values: Record<string, string | number | null>, resetPage = true) {
    const next = new URLSearchParams(params);
    if (resetPage) {
      next.delete("page");
      setSelected([]);
      setFailureBatch("");
    }
    for (const [key, value] of Object.entries(values)) {
      if (value === null || value === "") next.delete(key);
      else next.set(key, String(value));
    }
    setParams(next, { replace: true });
  }
  const change = (name: string, value: string) => update({ [name]: value });
  useEffect(() => {
    let active = true, timer = 0;
    setLoading(true);
    setError("");
    async function load() {
      try {
        // The submission link identifies a progress summary. Only the explicit
        // group filter should narrow the user's list to a single batch.
        const result = await studio.outputs({ mine, brand_id: brand || undefined, spu_id: product || undefined });
        if (!active) return;
        setItems(result.items);
        setAdmin(result.admin);
        if (result.items.some(o => !finished(o))) timer = window.setTimeout(load, 2000);
      } catch (e) { if (active) setError(failure(e)); }
      finally { if (active) setLoading(false); }
    }
    load();
    return () => { active = false; clearTimeout(timer); };
  }, [mine, batch, brand, product, retry]);
  useEffect(() => {
    if (loading || !returnId.current) return;
    document.getElementById("output-" + returnId.current)?.scrollIntoView({ block: "nearest" });
    returnId.current = undefined;
  }, [loading]);

  async function action(label: string, work: () => Promise<unknown>, refresh = false, id?: number) {
    setOperation({ label, id });
    try {
      await work();
      if (refresh) { setSelected([]); setRetry(r => r+1); }
    } catch (e) { showToast(failure(e), "error"); }
    finally { setOperation(undefined); }
  }
  async function remove(ids: number[]) {
    if (busy || !ids.length) return;
    if (!await confirm({
      title: selecting ? "确定删除选中的 " + ids.length + " 条成片？" : "确定删除该成片？",
      message: "将永久删除磁盘中的成片视频、预览和封面文件，删除后不可恢复，不影响后续裂变生成。",
      tone: "danger",
      confirmText: "删除",
    })) return;
    await action("正在删除成片", async () => {
      const { deleted } = await studio.remove(ids);
      showToast("已删除 " + deleted + " 条成片", "success");
    }, true, selecting ? undefined : ids[0]);
  }
  const visible = items.filter(o => {
    const date = o.time.slice(0,10);
    return (!filter.text || [o.filename,o.name,"#"+o.id,o.author,o.batch,o.product,o.brand].join(" ").toLowerCase().includes(filter.text.trim().toLowerCase()))
      && (!filter.author || o.user_id === Number(filter.author))
      && (!filter.from || date >= filter.from) && (!filter.to || date <= filter.to)
      && (!filter.source || o.source === Number(filter.source))
      && (!filter.group || o.batch === filter.group)
      && (!filter.kind || !!o.parent === (filter.kind === "iteration"))
      && (!filter.platform || (o.platform_code || "kuaishou") === filter.platform)
      && (!filter.status || o.status === filter.status);
  });
  const { setTree, scoped } = useClipBrands(brand, product);
  useEffect(() => {
    if (!currentBatch?.failed) setFailureBatch("");
    if (currentBatch?.pending || currentBatch?.paused) watched.current.add(currentId);
    for (const id of watched.current) {
      const counts = batches.get(id);
      if (!counts || counts.pending || counts.paused) continue;
      watched.current.delete(id);
      if (counts.completed === counts.total) showToast(`已生成 ${counts.completed} 条成片`, "success");
    }
  }, [batches, currentBatch, currentId, showToast]);

  function manage(row: Output, kind: "retry" | "cancel") {
    return action(kind === "cancel" ? "正在取消生成" : "正在重新提交", async () => {
      await studio.manage(row.id, kind);
      if (kind === "cancel") showToast("已取消生成", "info");
      else watched.current.add(row.batch);
    }, true, row.id);
  }
  const filtered = scoped || (mine !== undefined && mine !== !admin) ||
    ["text", "author", "from", "to", "source", "group", "kind", "platform", "status"].some(key => filter[key]);
  function reset() {
    setSelected([]);
    setFailureBatch("");
    setParams({
      ...(!flat && { view: "batch" }),
      ...(more && { filters: "open" }),
      ...(pageSize !== DEFAULT_GRID_PAGE_SIZE && { pageSize: String(pageSize) }),
    }, { replace: true });
  }
  const pages = pageCount(visible.length, pageSize);
  const page = Math.max(1, Math.min(pages, Math.floor(Number(requestedPage)) || 1));
  const pageItems = flat ? visible.slice((page - 1) * pageSize, page * pageSize) : visible;
  function turnPage(next: number, size: number) {
    update({ page: next === 1 ? null : next, pageSize: size === DEFAULT_GRID_PAGE_SIZE ? null : size }, false);
  }
  const chosen = visible.filter(o => selected.includes(o.id));
  const grouped = new Map<string,Output[]>();
  if (!flat) visible.forEach(o => {
    if (!grouped.has(o.batch)) grouped.set(o.batch,[]);
    grouped.get(o.batch)!.push(o);
  });
  const selectAll = (rows: Output[], add: boolean) => {
    const ids = rows.map(o => o.id);
    setSelected(old => add ? Array.from(new Set([...old,...ids])) : old.filter(id => !ids.includes(id)));
  };
  function list(rows: Output[]) {
    return <div data-tour="clip-outputs-grid" className={clipGrid}>
      {rows.map((o, idx) => {
        const ready = o.status === "ready";
        const jobAction = o.status === "queued" ? "cancel" : o.status === "failed" ? "retry" : null;
        const title = o.filename || o.product || o.name;
        const origin = { outputs: { search, opened, id: o.id } };
        const date = o.time.replace("T"," ").slice(0,16);
        const details = [o.brand, o.product, o.parent && "迭代自 #" + o.parent, o.name, o.author, date].filter(Boolean).join(" ");
        const selectedHere = selecting && selected.includes(o.id);
        const link = "flex flex-1 items-center justify-center gap-1 hover:bg-[var(--surface-hover)]";
        return <article key={o.id} id={"output-" + o.id} data-tour={idx === 0 ? "clip-outputs-card" : undefined}
          className="relative min-w-0 glass-panel glass-panel-hover rounded-xl overflow-hidden scroll-mt-16">
          {selecting && <label className={"absolute inset-0 z-10 rounded-xl cursor-pointer " +
            (selectedHere ? "ring-2 ring-inset ring-[var(--accent-1)]" : "")}>
            <input type="checkbox" aria-label={"选择成片 #" + o.id} checked={selectedHere} disabled={busy}
              className="absolute top-3 right-3 size-5 accent-[var(--accent-1)]" onChange={e => selectAll([o],e.target.checked)} />
          </label>}
          <div inert={selecting}>
            <div className="relative aspect-square rounded-xl overflow-hidden bg-[var(--surface-inset)]">
              {ready ? <button type="button" className="group absolute inset-0 grid size-full place-items-center"
                aria-label={"预览成片 #" + o.id} onClick={() => setPreview(o)}>
                <Media id={o.id} />
                <span className="absolute bottom-2 left-2 flex items-center gap-1 rounded-md bg-black/65 px-1.5 py-0.5 text-xs text-white tabular-nums">
                  <Play size={11} fill="currentColor" />{duration(o.seconds)}
                </span>
              </button> : <div className={"absolute inset-x-2 bottom-2 flex flex-col items-center justify-center gap-3 text-center " +
                (o.error || o.trial ? "top-10" : "top-2")}>
                {!o.error && <Film size={28} className="theme-text-muted" />}
                <span className={"shrink-0 whitespace-nowrap text-xs rounded-full px-2 py-1 border " + (o.status === "failed" ? "badge-rose" : "badge-slate")}>
                  {o.paused ? "存储空间不足，已暂停生成" : o.status === "queued" ? <Waiting>准备生成</Waiting> : states[o.status]}
                </span>
                {o.error && <p className="overflow-y-auto wrap-anywhere text-xs text-[var(--tone-rose-text)]">{o.error}</p>}
              </div>}
              {o.trial && <span className="pointer-events-none absolute top-2 left-2 text-[11px] text-white bg-black/65 px-1.5 py-0.5 rounded-md">开发对照</span>}
              {operation?.id === o.id && <div className="absolute inset-0 grid place-items-center bg-black/65 text-white text-xs">
                <Waiting>{operation.label}</Waiting>
              </div>}
            </div>
            {o.manageable && allowed && finished(o) && !selecting &&
              <button title="删除" aria-label={"删除成片 #" + o.id}
                className="absolute top-2 right-2 grid place-items-center size-7 rounded-lg bg-black/55 text-white hover:bg-rose-600"
                disabled={busy} onClick={() => remove([o.id])}><Trash2 size={15} /></button>}
            <div className="@container flex flex-col gap-1 p-2.5">
              <button type="button" className="flex items-start text-left text-sm leading-[20px] font-semibold enabled:hover:text-[var(--accent-1)]"
                title={title} disabled={!ready} onClick={() => setPreview(o)}>
                <span className="line-clamp-2 wrap-anywhere text-balance">{title}</span>
              </button>
              {(o.brand || (o.product && title !== o.product)) && (
                <div title={details}>
                  <BrandSpuBadges brand={o.brand} spu={o.product} size="xs" />
                </div>
              )}
              <div className="flex items-center gap-1.5 text-xs theme-text-muted tabular-nums" title={details}>
                <span className="truncate flex-1">{o.author}<span className="hidden @min-[175px]:inline"> {date.slice(5,10)}</span></span>
                <span className="shrink-0">原片重复度 <strong className="theme-text-accent font-semibold">{percent(o.repeat)}</strong></span>
              </div>
              <div className="mt-1 flex h-8 items-center gap-1.5">
                {ready && <>
                  <div className="@container flex flex-1 h-8 overflow-hidden rounded-lg badge-crimson text-xs font-medium">
                    <Link className={link} to={"/clip-lab/remix/"+o.source+"/"+o.id} state={origin}>
                      <Columns2 size={15} className="hidden @min-[128px]:block" />对照</Link>
                    {allowed && <Link className={link + " border-l border-current/20"} to={"/clip-lab/remix/"+o.source+"?parent="+o.id} state={origin}>
                      <GitBranch size={15} className="hidden @min-[128px]:block" />迭代</Link>}
                  </div>
                  {allowed && <button className={button + " !h-8 w-8 !rounded-lg !px-0"} title="下载" aria-label={"下载成片 #" + o.id}
                    disabled={busy} onClick={() => action("正在准备下载", async () => {
                      await remix.download(o.id);
                      showToast("已开始下载成片，请在浏览器下载栏查看进度", "success");
                    }, false, o.id)}><Download size={16} /></button>}
                </>}
                {o.status === "processing" && !o.paused && <>
                  <ProgressBar label="生成进度" percent={o.progress} />
                  <span className="text-xs tabular-nums theme-text-accent">{o.progress}%</span>
                </>}
                {o.manageable && allowed && jobAction && <button className={button + " !h-8 w-full !rounded-lg !text-xs"} disabled={busy}
                  onClick={() => manage(o, jobAction)}>{jobAction === "cancel" ? "取消生成" : "重试"}</button>}
              </div>
            </div>
            <ClipCardMetrics kind="output" cost={o.cost_total} />
          </div>
        </article>;
      })}
    </div>;
  }
  const pick = (key: string, label: string, values: Map<string|number,string>) =>
    <select className={select} aria-label={label} value={filter[key] || ""} onChange={e => change(key,e.target.value)}>
      <option value="">{label}</option>
      {Array.from(values).map(([v,label]) => <option key={v} value={v}>{label}</option>)}
    </select>;
  return <div className="space-y-5 theme-text-main">
    <ClipHeader search={filter.text || ""} placeholder="搜索成片、原片或编号" count={loading ? undefined : visible.length}
      onSearch={value => change("text",value)} expanded={more} onExpand={open => update({ filters: open ? "open" : null }, false)} filtered={filtered}
      onReset={reset} onRefresh={() => setRetry(v => v+1)} refreshing={loading}
      actions={!!items.length && <>
        <button className={button + " max-sm:w-10 max-sm:!px-0"} title={flat ? "按批次" : "卡片"}
          onClick={() => update({ view: flat ? "batch" : null }, false)}>
          {flat ? <FolderOpen size={15} /> : <LayoutGrid size={15} />}<span className="max-sm:sr-only">{flat ? "按批次" : "卡片"}</span>
        </button>
        {allowed && <button className={button + " max-[365px]:w-10 max-[365px]:!px-0"} disabled={busy} aria-pressed={selecting} title={selecting ? "取消选择" : "批量选择"}
          onClick={() => { setSelecting(!selecting); setSelected([]); }}>
          <ListChecks size={15} /><span className="max-[365px]:sr-only">{selecting ? "取消选择" : "批量选择"}</span>
        </button>}
      </>}
      tools={<select aria-label="生成范围" className={select} value={(mine ?? !admin) ? "mine" : "all"} onChange={e => change("scope",e.target.value)}>
        <option value="mine">我生成的</option><option value="all">全部成片</option>
      </select>}
      brandBar={<BrandSpuFilterBar singleRow onTreeLoaded={setTree} brandId={brand} spuId={product}
        onChange={(b,p) => update({ brandId: b, productId: p })} />}>
      <div className="flex flex-wrap gap-2 items-center text-sm">
        {pick("author","全部用户",new Map(items.map(o => [o.user_id,o.author])))}
        <DateRangePicker
          startDate={filter.from || ""}
          endDate={filter.to || ""}
          onChange={(from, to) => update({ from, to })}
          maxDays={null}
          prefix="生成时间"
          placeholder="生成时间：全部"
          className="min-w-0 max-w-full"
        />
      </div>
      <div className="flex gap-2 flex-wrap items-center">
        {pick("source","全部原片",new Map(items.map(o => [o.source,o.name])))}
        {pick("group","全部批次",batchLabels)}
        {pick("kind","全部类型",new Map([["new","裂变"],["iteration","迭代"]]))}
        {pick("platform","全部平台",new Map(platforms.map(p => [p.code, p.name])))}
        {pick("status","全部状态",new Map(Object.entries(states)))}
      </div>
    </ClipHeader>
    {banner && currentBatch &&
      <div className={(currentBatch.failed || currentBatch.paused ? "badge-amber" : "badge-crimson") +
        " rounded-xl p-3 text-sm flex flex-wrap items-center gap-x-5 gap-y-2"}>
        <span role="status" className="tabular-nums">
          {currentBatch.pending > 0 && <LoaderCircle aria-hidden size={14} className="inline mr-2 motion-safe:animate-spin" />}
          {banner}
        </span>
        {!!currentBatch.failed && <button className="underline" onClick={() => {
          update({ view: null });
          if (!showingFailures) setFailureBatch(currentId);
        }}>
          {showingFailures ? "返回列表" : "查看失败项"}
        </button>}
        {!showingFailures && <button className="underline" onClick={() => update({ group: filter.group ? null : batch })}>
          {filter.group ? "查看全部批次" : "只看本批"}
        </button>}
      </div>}
    {!banner && filter.group && <button type="button" title={filter.group} aria-label="清除批次筛选"
      className="badge-sky inline-flex items-center gap-2 px-2 py-1 rounded-lg text-xs"
      onClick={() => change("group", "")}>{batchLabels.get(filter.group) || "所选批次"}<X size={13} /></button>}
    {allowed && selecting && visible.length > 0 && <div className="flex items-center gap-3 flex-wrap text-sm">
      <label className="flex items-center gap-2 min-h-9"><input type="checkbox" className="accent-[var(--accent-1)]"
        checked={pageItems.every(o => selected.includes(o.id))} onChange={e => selectAll(pageItems,e.target.checked)} />{flat ? "全选本页" : "全选"}</label>
      {chosen.length > 0 && <>
        <span className="theme-text-muted mr-auto text-xs">
          {operation && !operation.id ? <Waiting>{operation.label}</Waiting> : "已选 " + chosen.length + " 条"}
        </span>
        <button className={button} disabled={busy || batchDlActive || chosen.some(o => o.status !== "ready")}
          onClick={async () => {
            const ids = chosen.map(o => o.id);
            if (ids.length === 1) {
              await action("正在准备下载", async () => {
                await remix.download(ids[0]);
                showToast("已开始下载成片，请在浏览器下载栏查看进度", "success");
              }, false, ids[0]);
              return;
            }
            if (supportsDirectoryDownload()) {
              // Must call showDirectoryPicker directly inside user gesture before any fetch.
              const picked = await pickDownloadDirectory();
              if ("cancelled" in picked) return;
              if ("handle" in picked) {
                setOperation({ label: "正在准备下载" });
                let ticketRes: Awaited<ReturnType<typeof studio.downloadTickets>>;
                try {
                  ticketRes = await studio.downloadTickets(ids);
                } catch (e) {
                  showToast(failure(e), "error");
                  setOperation(undefined);
                  return;
                }
                setOperation(undefined);
                await startResilientBatch(picked.handle, ticketRes.items, 0);
                return;
              }
            }
            await action("正在准备下载", async () => {
              const res = await studio.downloadBatch(ids);
              if (res.count > 1) {
                showToast(`已依次发起 ${res.count} 条成片下载，若浏览器提示「允许下载多个文件」请点击允许`, "success", 6000);
              } else {
                showToast("已开始下载成片，请在浏览器下载栏查看进度", "success");
              }
            });
          }}><Download size={14} />批量下载</button>
        <button className={button} disabled={busy || chosen.some(o => !o.manageable || !finished(o))}
          onClick={() => remove(chosen.map(o => o.id))}><Trash2 size={14} />删除</button>
      </>}
    </div>}
    {error && <p className="badge-amber text-sm rounded-xl p-3">{error}</p>}
    {!visible.length && !error && <section className="glass-panel py-20 text-center rounded-2xl">
      <Film className="mx-auto theme-text-muted mb-4" size={32} />
      <p className="font-medium">{loading ? <Waiting>正在加载成片</Waiting> : filtered ? "没有符合条件的成片" : "暂无裂变成片"}</p>
      {!loading && (filtered ? <button className="text-sm theme-text-accent mt-3" onClick={reset}>清空筛选</button> :
        <Link className="theme-btn-primary rounded-xl px-4 py-2 text-sm mt-4 inline-block" to="/clip-lab/sources">选择原片</Link>)}
    </section>}
    {flat ? <div>
      {list(pageItems)}
      {visible.length > 0 && <Pagination name="成片" page={page} pageSize={pageSize} total={visible.length}
        loading={loading} onChange={turnPage} />}
    </div> : Array.from(grouped).map(([key,rows]) => <section key={key} className="space-y-3">
      <div className="glass-panel px-4 py-3 flex gap-3 items-center rounded-xl text-sm">
        {allowed && selecting && <input type="checkbox" aria-label="全选本批" className="accent-[var(--accent-1)]" checked={rows.every(o => selected.includes(o.id))}
          onChange={e => selectAll(rows,e.target.checked)} />}
        <button aria-expanded={opened.includes(key)} className="flex flex-1 min-w-0 gap-3 items-center flex-wrap" onClick={() => setOpened(old => old.includes(key) ? old.filter(k => k !== key) : [...old,key])}>
          {opened.includes(key) ? <ChevronDown size={16} /> : <ChevronRight size={16} />}
          <strong className="truncate" title={rows[0].name}>{rows[0].name}</strong>
          <span className="theme-text-muted text-xs" title={key}>{rows[0].author} {rows[0].time.replace("T"," ").slice(0,16)}</span>
          <span className="theme-text-accent ml-auto tabular-nums">已生成 {batches.get(key)?.completed} / {batches.get(key)?.total} 条</span>
        </button>
      </div>
      {opened.includes(key) && list(rows)}
    </section>)}
    {preview && <Modal open title={preview.filename || "预览成片"} onClose={() => setPreview(undefined)}>
      <Media id={preview.id} video />
      <p className="mt-3 text-xs theme-text-muted break-all">
        {preview.parent && "迭代自 #" + preview.parent + " "}原片 {preview.name} {preview.author} {preview.time.replace("T"," ").slice(0,16)}
      </p>
    </Modal>}
    {batchDl && <div role="status" aria-live="polite"
      className="fixed bottom-4 right-4 z-40 w-[min(360px,calc(100vw-2rem))] glass-panel rounded-2xl p-3.5 shadow-xl border border-[var(--border-main)] space-y-2.5 text-sm">
      <div className="flex items-center justify-between gap-2">
        <div className="flex items-center gap-2 min-w-0 font-medium">
          {batchDlActive ? <LoaderCircle size={15} className="shrink-0 theme-text-accent motion-safe:animate-spin" /> : <Download size={15} className="shrink-0 theme-text-accent" />}
          <span className="truncate">
            {batchDl.status === "done"
              ? `批量下载完成（${batchDl.completedFiles}/${batchDl.totalFiles}）`
              : batchDl.status === "cancelled"
                ? "已取消批量下载"
                : batchDl.status === "error"
                  ? "批量下载中断"
                  : `正在下载 ${Math.min(batchDl.completedFiles + 1, batchDl.totalFiles)} / ${batchDl.totalFiles}`}
          </span>
        </div>
        {batchDlActive ? (
          <button type="button" className="text-xs theme-text-muted hover:text-[var(--tone-rose-text)] shrink-0"
            onClick={() => batchDlCtrl.current?.abort()}>取消</button>
        ) : (
          <div className="flex items-center gap-2 shrink-0">
            {(batchDl.status === "error" || batchDl.status === "cancelled") &&
              resumeBatchRef.current &&
              resumeBatchRef.current.nextIndex < resumeBatchRef.current.items.length && (
                <button
                  type="button"
                  className="text-xs font-medium theme-text-accent hover:underline"
                  onClick={() => {
                    const ref = resumeBatchRef.current;
                    if (ref) void startResilientBatch(ref.dirHandle, ref.items, ref.nextIndex);
                  }}
                >
                  继续剩余 ({resumeBatchRef.current.items.length - resumeBatchRef.current.nextIndex})
                </button>
              )}
            <button type="button" aria-label="关闭下载进度" className="theme-text-muted hover:text-[var(--text-main)] shrink-0"
              onClick={() => {
                resumeBatchRef.current = null;
                setBatchDl(undefined);
              }}><X size={15} /></button>
          </div>
        )}
      </div>
      {batchDl.status !== "done" && batchDl.currentFilename && (
        <div className="space-y-0.5">
          <p className="text-xs theme-text-muted truncate" title={batchDl.currentFilename}>{batchDl.currentFilename}</p>
          {batchDl.fileTotal > 0 && (
            <p className="text-[11px] theme-text-muted tabular-nums">
              当前文件 {formatMb(batchDl.fileLoaded)} / {formatMb(batchDl.fileTotal)}
            </p>
          )}
        </div>
      )}
      {batchDl.status === "retrying" && (
        <p className="badge-amber rounded-lg px-2 py-1 text-xs">
          网络波动，正在断点自动续传（第 {batchDl.retryAttempt}/{batchDl.maxRetries} 次）…
        </p>
      )}
      {batchDl.status === "error" && batchDl.errorMessage && (
        <p className="badge-rose rounded-lg px-2 py-1 text-xs break-words">{batchDl.errorMessage}</p>
      )}
      {(batchDlActive || batchDl.status === "done") && (
        <ProgressBar
          label="批量下载进度"
          percent={batchDl.status === "done" ? 100 : batchDl.totalBytes > 0 ? Math.min(99, Math.round((batchDl.totalLoaded / batchDl.totalBytes) * 100)) : 0}
        />
      )}
      <div className="flex items-center justify-between text-xs theme-text-muted tabular-nums">
        <span>
          {batchDl.status === "done"
            ? `已保存 ${formatMb(batchDl.totalBytes)}`
            : `总计 ${formatMb(batchDl.totalLoaded)} / ${batchDl.totalBytes > 0 ? formatMb(batchDl.totalBytes) : "计算中"}`}
        </span>
        {batchDlActive && batchDl.speedBps > 0 && <span>{formatSpeed(batchDl.speedBps)}</span>}
      </div>
    </div>}
  </div>;
}
