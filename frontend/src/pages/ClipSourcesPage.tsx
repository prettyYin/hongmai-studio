import { MediaImage } from "@/components/MediaImage";
import { UserAvatar } from "@/components/UserAvatar";
import { formatDateTime } from "@/lib/format";
import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { useClipPlayback } from "@/components/clip-lab/useClipPlayback";
import { ProgressBar, Waiting } from "@/components/clip-lab/ClipProgress";
import { useCatalogDelete } from "@/components/clip-lab/useCatalogDelete";
import {
  Film, Play, Upload,
} from "lucide-react";
import { ClipHeader, clipButton as action, clipField as input, clipGrid, clipSelect, useClipBrands } from "@/components/clip-lab/ClipHeader";
import { BrandSpuBadges } from "@/components/BrandSpuBadges";
import { BrandSpuFilterBar } from "@/components/BrandSpuFilterBar";
import { useClipUploads } from "@/components/ClipUploadQueue";
import { RemixActions, useQuickRemix } from "@/components/clip-lab/QuickRemix";
import { formatBytes, ImportProgress, SourceImport } from "@/components/clip-lab/SourceImport";
import { Pagination } from "@/components/Pagination";
import { DEFAULT_GRID_PAGE_SIZE, PAGE_SIZES } from "@/lib/pagination";
import { Modal, ModalActions } from "@/components/Modal";
import { useToast } from "@/components/Toast";
import { useAuth } from "@/lib/auth";
import { clipApi, type ClipFilters, type ClipSource } from "@/lib/clipLab";
import { useClipPlatforms } from "@/lib/clipPlatforms";
import { PERMS } from "@/lib/permissions";
import type { PaginatedResponse, UserProfile } from "@/types/api";

const states = {
  queued: ["准备分析", "badge-slate"], processing: ["正在分析视频", "badge-amber"],
  ready: ["已完成", "badge-emerald"], failed: ["分析失败", "badge-rose"],
};
const reset = { brand: null as number | null, spu: null as number | null, platform: "", search: "", status: "", from: "", to: "", creator: "", page: 1 };

interface SourceCache {
  page?: { filter: typeof reset; pageSize: number; result: PaginatedResponse<ClipSource>; savedAt: number };
  more: boolean;
  scroll: number;
  covers: Map<string, Blob>;
}

// Scope the last page and its small cover images to this login and permission snapshot.
const pages = new WeakMap<UserProfile, SourceCache>();
function useSourceCache() {
  const { user } = useAuth();
  if (!user) throw new Error("原片库需要登录");
  const current = pages.get(user);
  if (current) return current;
  const cache: SourceCache = { more: false, scroll: 0, covers: new Map() };
  pages.set(user, cache);
  return cache;
}

function duration(ms: number) {
  const n = Math.floor(ms / 1000);
  return String(Math.floor(n / 60)).padStart(2, "0") + ":" + String(n % 60).padStart(2, "0");
}

function Cover({ source }: { source: ClipSource }) {
  const { covers } = useSourceCache();
  const key = source.id + ":" + source.cover_version;
  const [url, setUrl] = useState("");
  useLayoutEffect(() => {
    const controller = new AbortController();
    let objectUrl = "";
    const show = (blob: Blob) => {
      if (controller.signal.aborted) return;
      covers.delete(key);
      covers.set(key, blob);
      if (covers.size > 100) covers.delete(covers.keys().next().value!);
      objectUrl = URL.createObjectURL(blob);
      setUrl(objectUrl);
    };
    const cached = covers.get(key);
    if (cached) show(cached);
    else {
      setUrl("");
      clipApi.cover(source.id, controller.signal).then(show).catch(() => {});
    }
    return () => {
      controller.abort();
      if (objectUrl) URL.revokeObjectURL(objectUrl);
    };
  }, [covers, key, source.id]);
  return url ? <MediaImage fallback={<Film size={18} />} alt="" src={url} className="absolute inset-0 size-full object-cover object-[center_30%] motion-safe:transition-transform duration-300 motion-safe:group-hover:scale-105" /> : <Film size={16} />;
}

function Preview({ source, playback }: { source: ClipSource; playback: ReturnType<typeof useClipPlayback> }) {
  const { base, error, retry } = playback;
  const { covers } = useSourceCache();
  const [poster, setPoster] = useState("");
  useLayoutEffect(() => {
    const image = covers.get(source.id + ":" + source.cover_version);
    if (!image) return;
    const url = URL.createObjectURL(image);
    setPoster(url);
    return () => URL.revokeObjectURL(url);
  }, [covers, source.id, source.cover_version]);
  const [failed, setFailed] = useState(false);
  if (failed || error) return <div className="text-center py-16">
    <button className={action} onClick={() => { setFailed(false); retry(); }}>{error || "预览加载失败"} 重试</button>
  </div>;
  return base ? <video className="w-full rounded-xl bg-black max-h-[66vh]" controls autoPlay playsInline
    style={{ aspectRatio: source.width + " / " + source.height }} poster={poster || undefined}
    src={base + "/sources/" + source.id} onError={() => setFailed(true)} /> :
    <div className="text-center py-16"><Waiting>正在载入视频</Waiting></div>;
}

function SourceAuthor({ source }: { source: ClipSource }) {
  const { user } = useAuth();
  const own = user && user.id === source.created_by;
  const name = own ? user.display_name || user.username : source.creator_name;
  const avatar = own ? user.avatar_url : source.creator_avatar_url;
  return <div className="hm-source-author">
    <div>
      <UserAvatar key={avatar} avatarUrl={avatar} name={name} size="xs" />
      <span>{name}</span>
    </div>
    <time dateTime={source.created_at}>{formatDateTime(source.created_at).replaceAll("/", "-")}</time>
  </div>;
}

function SourceCard({ source: s, check, preview, retry, quick, tourAnchor }: {
  source: ClipSource;
  quick: ReturnType<typeof useQuickRemix>;
  check: ReturnType<typeof useCatalogDelete>["check"];
  preview: () => void;
  retry?: () => void;
  tourAnchor?: boolean;
}) {
  const ready = s.status === "ready";
  const [label, badge] = states[s.status];
  return <article data-tour={tourAnchor ? "clip-sources-card" : undefined} className="hm-source-card relative min-w-0">
    {check(s, s.original_name)}
    <button type="button" className="group relative grid place-items-center overflow-hidden bg-[var(--surface-inset)]"
      onClick={preview} aria-label={"预览 " + s.original_name}>
      {ready ? <>
        <Cover source={s} />
        <span className="absolute bottom-2.5 left-2.5 flex items-center gap-1.5 rounded-md bg-black/65 px-2 py-1 text-xs text-white tabular-nums">
          <Play size={11} fill="currentColor" />{duration(s.duration_ms)}
        </span>
      </> : <Film size={26} className="theme-text-muted opacity-75" />}
    </button>
    <div className="hm-source-info">
      <button type="button" className="text-left font-semibold enabled:hover:text-[var(--accent-1)]"
        onClick={preview} title={s.original_name}>{s.original_name.replace(/\.[^.]+$/, "")}</button>
      <BrandSpuBadges brand={s.brand_name} spu={s.spu_name} size="xs" />
      <SourceAuthor source={s} />
      {s.error && <p role="alert" className="text-xs break-words text-[var(--tone-rose-text)]">{s.error}</p>}
      {ready ? <div className="hm-source-remix flex">
        <RemixActions source={s.id} quick={quick} />
      </div> : s.status === "queued" ? (
        <div className={"mt-auto h-8 px-3 rounded-[9px] border text-xs font-medium flex items-center justify-center whitespace-nowrap " + badge}>
          <Waiting>{label}</Waiting>
        </div>
      ) : s.status === "processing" ? (
        <div className="mt-auto space-y-1.5">
          <div className="flex items-center justify-between gap-2 text-xs">
            <span className={"inline-flex items-center whitespace-nowrap rounded-md px-2 py-0.5 border font-medium " + badge}>
              <Waiting>{label}</Waiting>
            </span>
            <span className="theme-text-muted tabular-nums whitespace-nowrap">{s.progress}%</span>
          </div>
          <ProgressBar label="视频分析进度" percent={s.progress} />
        </div>
      ) : (
        <div className="mt-auto flex items-center justify-between gap-2">
          <span className={"text-xs rounded-lg px-2 py-1 border whitespace-nowrap " + badge}>{label}</span>
          {retry && <button type="button" className={action + " !h-8 !px-3 !text-xs whitespace-nowrap"} onClick={retry}>重新分析</button>}
        </div>
      )}
    </div>
  </article>;
}

export function ClipSourcesPage() {
  const { can, user } = useAuth();
  const playback = useClipPlayback();
  const cache = useSourceCache();
  const [initial] = useState(() => cache.page && Date.now() - cache.page.savedAt < 15 * 60_000 ? cache.page : undefined);
  const root = useRef<HTMLDivElement>(null);
  useLayoutEffect(() => {
    const viewport = root.current?.closest(".page-scroll");
    if (!viewport) return;
    viewport.scrollTop = initial ? cache.scroll : 0;
    return () => {
      cache.scroll = viewport.scrollTop;
      viewport.scrollTop = 0;
    };
  }, [cache, initial]);
  const quick = useQuickRemix();
  const { showToast } = useToast();
  const { batches, busy } = useClipUploads();
  const allowImport = can(PERMS.CLIP_LAB_IMPORT);
  const platforms = useClipPlatforms();
  const [files, setFiles] = useState<File[] | null>(null);
  const [preview, setPreview] = useState<ClipSource | null>(null);
  const [filter, setFilter] = useState(initial?.filter ?? reset);
  const [pageSize, setPageSize] = useState(initial?.pageSize && PAGE_SIZES.includes(initial.pageSize) ? initial.pageSize : DEFAULT_GRID_PAGE_SIZE);
  const [more, setMore] = useState(cache.more);
  const [options, setOptions] = useState<ClipFilters>({ creators: [], batches: [] });
  const [error, setError] = useState("");
  const [result, setResult] = useState(initial?.result);
  const [revision, setRevision] = useState(0);
  const [refreshing, setRefreshing] = useState(false);
  const refresh = () => { setRefreshing(true); setRevision(n => n + 1); };
  const imported = batches.reduce(
    (sum, b) => sum + b.items.filter(item => item.state === "done" || item.state === "duplicate").length,
    0,
  );
  const update = (change: Partial<typeof reset>) => setFilter(prev => ({ ...prev, page: 1, ...change }));
  const { tree, setTree, scoped } = useClipBrands(filter.brand, filter.spu);
  const filtered = filter.search || filter.status || filter.platform || filter.from || filter.to || filter.creator || scoped;
  const noUpload = !allowImport;
  const deletion = useCatalogDelete("sources", result?.items, filter, count => {
    cache.page = undefined;
    setPreview(null);
    if (result && (result.total - count) <= (filter.page - 1) * pageSize && filter.page > 1) update({ page: filter.page - 1 });
    refresh();
  });

  useEffect(() => {
    cache.more = more;
    if (!more) return;
    const controller = new AbortController();
    clipApi.filters(controller.signal).then(setOptions).catch(() => {
      if (!controller.signal.aborted) showToast("未能加载导入记录，请重新打开筛选", "warning");
    });
    return () => controller.abort();
  }, [cache, more, imported, revision, showToast]);

  useEffect(() => {
    const controller = new AbortController();
    let timer: number;
    const load = async () => {
      try {
        const response = await clipApi.list({
          page: filter.page, page_size: pageSize, search: filter.search.trim(), status: filter.status,
          platform_code: filter.platform || undefined,
          brand_id: filter.brand ?? undefined, spu_id: filter.spu ?? undefined, created_by: filter.creator,
          date_from: filter.from, date_to: filter.to,
        }, controller.signal);
        if (controller.signal.aborted) return;
        cache.page = { filter, pageSize, result: response, savedAt: Date.now() };
        setResult(response);
        setError("");
        if (response.items.some(s => ["queued", "processing"].includes(s.status)) || busy ||
          ["processing", "queued"].includes(filter.status)) timer = window.setTimeout(load, 1600);
      } catch (e) {
        if (!controller.signal.aborted) {
          cache.page = undefined;
          cache.covers.clear();
          setError(e instanceof Error ? e.message : "原片加载失败，请重试");
        }
      } finally {
        if (!controller.signal.aborted) setRefreshing(false);
      }
    };
    timer = window.setTimeout(load, filter.search ? 250 : 0);
    return () => { controller.abort(); clearTimeout(timer); };
  }, [cache, filter, pageSize, revision, busy, imported, user?.id]);

  async function retry(id: number) {
    try {
      await clipApi.reanalyze(id);
      showToast("已提交至红脉工坊 v1.0 多模态分析队列", "success");
      refresh();
    } catch (e) { showToast(e instanceof Error ? e.message : "提交分析失败", "error"); }
  }

  return <div ref={root} className="space-y-5 theme-text-main" onDragOver={e => e.preventDefault()}
    onDrop={e => {
      e.preventDefault();
      if (files) return;
      if (!noUpload && e.dataTransfer.files.length) setFiles(Array.from(e.dataTransfer.files));
    }}>
    <ClipHeader count={result?.total} search={filter.search} placeholder="搜索文件名" onSearch={search => update({ search })}
      expanded={more} onExpand={setMore} onRefresh={refresh} refreshing={refreshing} filtered={Boolean(filtered)} onReset={() => setFilter(reset)}
      actions={<>
        {deletion.bulk}
        {allowImport && <button className="theme-btn-primary inline-flex gap-2 items-center font-medium text-sm rounded-xl px-4 h-10"
          onClick={() => setFiles([])}><Upload size={16} />{busy ? "继续导入" : "导入原片"}</button>}
      </>}
      brandBar={<BrandSpuFilterBar singleRow brandId={filter.brand} spuId={filter.spu} onTreeLoaded={setTree}
        onChange={(brand, spu) => update({ brand, spu })} />}>
      <div className="text-sm flex flex-wrap items-center gap-2">
        <select aria-label="来源平台" className={clipSelect} value={filter.platform} onChange={e => update({ platform: e.target.value })}>
          <option value="">全部平台</option>
          {platforms.map(p => <option key={p.code} value={p.code}>{p.name}</option>)}
        </select>
        <select aria-label="处理状态" className={clipSelect} value={filter.status} onChange={e => update({ status: e.target.value })}>
          <option value="">全部状态</option>
          {Object.entries(states).map(([key, [label]]) => <option key={key} value={key}>{label}</option>)}
        </select>
        导入时间
        <input className={input} aria-label="开始日期" type="date" value={filter.from} max={filter.to} onChange={e => update({ from: e.target.value })} />
        至
        <input className={input} aria-label="结束日期" type="date" value={filter.to} min={filter.from} onChange={e => update({ to: e.target.value })} />
        <select className={clipSelect} aria-label="导入人" value={filter.creator} onChange={e => update({ creator: e.target.value })}>
          <option value="">全部导入人</option>
          {options.creators.map(c => <option key={c.id} value={c.id}>{c.name}{user?.id === c.id ? "（我）" : ""}</option>)}
        </select>
      </div>
    </ClipHeader>
    <ImportProgress />
    <section data-tour="clip-sources-grid" aria-label="原片库">
      {error ? <div className="text-center p-12 text-sm">{error} <button onClick={refresh} className="theme-text-accent">重新加载</button></div> :
        !result ? <div className="p-16 text-center theme-text-muted text-sm"><Waiting>正在加载原片</Waiting></div> :
        !result.items.length ? <div className="glass-panel rounded-2xl p-4 text-center">
          {filtered || busy || !allowImport ? <div className="py-16 space-y-3">
            {filtered ? <><p>没有找到原片</p>
              <button className="text-sm theme-text-accent" onClick={() => setFilter(reset)}>清空筛选</button></> :
              <p>{busy ? "文件正在上传" : "暂无原片"}</p>}
          </div> : <button onClick={() => setFiles([])}
            className="w-full rounded-xl border border-dashed border-[var(--border-strong)] flex flex-col items-center justify-center py-20 gap-2 hover:bg-[var(--surface-hover)]">
            <span className="p-3.5 badge-crimson rounded-2xl mb-2"><Upload size={25} /></span>
            <span className="font-semibold">拖入视频，或点击选择文件</span>
            <span className="text-sm theme-text-muted">导入原片，分析后可一键裂变</span>
          </button>}
        </div> : <div className={clipGrid + " hm-sources"}>
          {result.items.map((s, idx) => <SourceCard key={s.id} source={s} tourAnchor={idx === 0} check={deletion.check} quick={quick} preview={() => setPreview(s)}
            retry={allowImport ? () => retry(s.id) : undefined} />)}
        </div>}
      {result && result.total > 0 && <Pagination name="原片" page={filter.page} pageSize={pageSize} total={result.total}
        loading={refreshing} onChange={(page, size) => { setRefreshing(true); setPageSize(size); update({ page }); }} />}
    </section>
    {files && <SourceImport tree={tree} initialFiles={files} selectedBrand={filter.brand} selectedSpu={filter.spu}
      memoryKey={"clip-lab:last-spu:" + user?.id} onClose={() => setFiles(null)}
      onSubmit={(brand, spu) => { setFilter({ ...reset, brand, spu }); setFiles(null); }} />}
    {preview && <Modal title={preview.original_name} subtitle={[preview.brand_name, preview.spu_name, preview.width && preview.width + " × " + preview.height, preview.frame_count && preview.frame_count + " 帧", formatBytes(preview.size_bytes)].filter(Boolean).join(" ")}
      open onClose={() => setPreview(null)}>
      {preview.status === "ready" ? <Preview source={preview} playback={playback} /> : <p>{preview.error || states[preview.status][0]}</p>}
      <ModalActions className="mt-4">
        <div className="mr-auto"><SourceAuthor source={preview} /></div>
        {deletion.single(preview)}
        {preview.status === "ready" && <div className="w-40"><RemixActions source={preview.id} quick={quick} /></div>}
      </ModalActions>
    </Modal>}
  </div>;
}
