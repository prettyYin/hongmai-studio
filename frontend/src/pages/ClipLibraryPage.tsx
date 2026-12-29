import { useEffect, useRef, useState } from "react";
import { Pagination } from "@/components/Pagination";
import { DEFAULT_PAGE_SIZE, pageCount } from "@/lib/pagination";
import { Link, useLocation, useNavigate } from "react-router-dom";
import { useClipUploads } from "@/components/ClipUploadQueue";
import { ImportProgress, SourceImport } from "@/components/clip-lab/SourceImport";
import { ProgressBar, Waiting } from "@/components/clip-lab/ClipProgress";
import { importActive as busy } from "@/lib/clipProgress";
import { clipApi } from "@/lib/clipLab";
import { useCatalogDelete } from "@/components/clip-lab/useCatalogDelete";
import {
  BookOpenText, Inbox, ListChecks, LoaderCircle, Play, Upload, X,
} from "lucide-react";
import { ClipHeader, clipButton as button, clipGrid, useClipBrands } from "@/components/clip-lab/ClipHeader";
import { IntentDictionaryModal } from "@/components/clip-lab/IntentDictionaryModal";
import { LibraryCategories } from "@/components/clip-lab/LibraryCategories";
import { REPLACE_POLICY_META } from "@/lib/clipFramework";
import { BrandSpuFilterBar } from "@/components/BrandSpuFilterBar";
import { Modal } from "@/components/Modal";
import { useToast } from "@/components/Toast";
import { ClipCardMetrics } from "@/components/clip-lab/ClipCardMetrics";
import { AssetMedia, DownloadAsset, LibraryPlayer, duration } from "@/components/clip-lab/LibraryPlayer";
import { library, type Asset, type LibraryImport, type LibraryImportPage } from "@/lib/clipLibrary";
import { useAuth } from "@/lib/auth";
import { PERMS } from "@/lib/permissions";
import type { PaginatedResponse } from "@/types/api";

const states = { awaiting_review: "待确认切点", queued: "准备入库", processing: "正在入库", partial: "部分镜头入库失败", ready: "已完成", failed: "入库失败" };
const initial = { brand: null as number | null, spu: null as number | null,
  level: "", fw_class: "", sg_function: "", needs_review: false,
  replaceable_only: false, exclude_festival: false,
  source: undefined as number | undefined, name: "", search: "", page: 1 };
const retryable = (row: LibraryImport) => ["failed", "partial"].includes(row.status);

function ImportStatus({ row }: { row: LibraryImport }) {
  if (row.stage === "analysis" && row.status === "processing") {
    return <span className="flex items-center gap-2 tabular-nums">
      自动切割中 {row.progress}%
      <span className="w-20"><ProgressBar label="自动切割进度" percent={row.progress} /></span>
    </span>;
  }
  const label = row.stage === "catalog" ? states[row.status] : row.status === "failed" ? "切割失败"
    : row.status === "ready" ? "准备入库" : "准备切割镜头";
  const style = retryable(row) || row.status === "awaiting_review" ? "badge-amber" : busy(row) ? "badge-slate" : "badge-emerald";
  return <span className={style + " rounded-md px-2 py-1"}>{busy(row) ? <Waiting>{label}</Waiting> : label}</span>;
}

function Card({ item, show, filter, check }: { item: Asset; show: () => void; filter: () => void;
  check: ReturnType<typeof useCatalogDelete>["check"] }) {
  const meta = item.v1_meta;
  const levelLabel = item.kind === "framework" ? "L3 框架" : item.kind === "group" ? "L2 镜头组" : item.kind === "shot" ? "L1 单镜" : "";
  const rpMeta = meta?.replace_policy ? REPLACE_POLICY_META[meta.replace_policy] : null;
  return <article className="relative glass-panel glass-panel-hover min-w-0 rounded-2xl overflow-hidden flex flex-col">
    {check(item, item.display_name)}
    <button type="button" aria-label={(item.has_children ? "展开组合 " : "预览 ") + item.display_name} onClick={show}
      className="relative group grid place-items-center w-full overflow-hidden bg-slate-950 aspect-square">
      <AssetMedia item={item} />
      <div className="absolute top-2.5 left-2.5 flex flex-wrap items-center gap-1 max-w-[88%]">
        {levelLabel && <span className={"text-[11px] font-medium rounded-md px-1.5 py-0.5 text-white " +
          (item.kind === "framework" ? "bg-indigo-600/85" : item.kind === "group" ? "bg-sky-600/85" : "bg-slate-700/85")}>
          {levelLabel}
        </span>}
        {rpMeta && item.kind !== "framework" && (
          <span className="text-[11px] font-medium rounded-md px-1.5 py-0.5 bg-black/70 text-white inline-flex items-center gap-1">
            <span className={"size-1.5 rounded-full " + rpMeta.dot} />{rpMeta.short}
          </span>
        )}
        {meta?.has_festival_timing && (
          <span className="text-[11px] font-medium rounded-md px-1.5 py-0.5 bg-orange-500/90 text-white">
            {meta.festival_tag || "节日时效"}
          </span>
        )}
        {meta?.needs_review && <span className="text-[11px] font-medium rounded-md px-1.5 py-0.5 bg-amber-500/90 text-white">待复核</span>}
      </div>
      <span className="absolute bottom-2.5 left-2.5 flex gap-1.5 items-center rounded-md bg-black/65 text-white text-xs px-2 py-1 tabular-nums">
        <Play size={11} fill="currentColor" />{duration(item)}
      </span>
    </button>
    <div className="flex items-start gap-2 px-2.5 pt-2.5 sm:px-4 sm:pt-3.5">
      <div className="min-w-0 flex-1 space-y-1.5">
        <button onClick={show} className="block w-full truncate text-left text-sm font-semibold hover:text-[var(--accent-1)]"
          title={item.display_name}>{item.display_name}</button>
        <div className="flex flex-wrap gap-1">
          {meta?.subject_zone_label && (
            <span className="text-[11px] px-1.5 py-0.5 rounded bg-[var(--surface-inset)] theme-text-main">{meta.subject_zone_label}</span>
          )}
          {meta?.persona_role_label && item.kind === "framework" && (
            <span className="text-[11px] px-1.5 py-0.5 rounded bg-[var(--surface-inset)] theme-text-main">{meta.persona_role_label}</span>
          )}
          {meta?.is_aigc && (
            <span className="text-[11px] px-1.5 py-0.5 rounded badge-amber">AIGC</span>
          )}
          {meta?.action_tags && meta.action_tags.slice(0, 2).map(tag => (
            <span key={tag} className="text-[11px] px-1.5 py-0.5 rounded bg-[var(--surface-inset)] theme-text-muted">{tag}</span>
          ))}
        </div>
        <button title={"按来源筛选 · " + item.original_name} aria-label={"按来源筛选 " + item.original_name} onClick={filter}
          className="block w-full truncate text-left text-xs theme-text-muted hover:underline hover:text-[var(--accent-1)]">
          来源：{item.original_name}
        </button>
      </div>
      <DownloadAsset item={item} compact />
    </div>
    <ClipCardMetrics kind="asset" cost={item.cost_total} usageCount={item.usage_count} />
  </article>;
}

export function ClipLibraryPage() {
  const location = useLocation();
  const navigate = useNavigate();
  const restored = location.state?.importHistory as {
    filter: typeof initial; importsPage: number; batchId?: string; pageSize?: number; importsSize?: number;
  } | undefined;
  const [filter, setFilter] = useState(restored?.filter ?? initial);
  const [pageSize, setPageSize] = useState(restored?.pageSize ?? DEFAULT_PAGE_SIZE);
  const [result, setResult] = useState<PaginatedResponse<Asset>>();
  const [history, setHistory] = useState<LibraryImportPage>();
  const imports = history?.items ?? [];
  const [importsPage, setImportsPage] = useState(restored?.importsPage ?? 1);
  const [importsSize, setImportsSize] = useState(restored?.importsSize ?? DEFAULT_PAGE_SIZE);
  const importsRef = useRef<HTMLDivElement>(null);
  const [error, setError] = useState("");
  const [selected, setSelected] = useState<Asset>();
  const { tree, setTree, scoped } = useClipBrands(filter.brand, filter.spu);
  const filtered = !!(scoped || filter.level || filter.fw_class || filter.sg_function || filter.needs_review || filter.replaceable_only || filter.exclude_festival || filter.search || filter.source);
  const [panel, setPanel] = useState(!!restored);
  const [dictOpen, setDictOpen] = useState(false);
  const [refresh, setRefresh] = useState(0);
  const [refreshing, setRefreshing] = useState(false);
  const [retrying, setRetrying] = useState(false);
  const { showToast } = useToast();
  const { can, user } = useAuth();
  const { batch, busy: uploading } = useClipUploads();
  const uploaded = batch?.destination === "material"
    ? batch.items.filter(item => item.state === "done" || item.state === "duplicate").length : undefined;
  const [files, setFiles] = useState<File[] | null>(null);
  const [batchId, setBatchId] = useState<string | undefined>(restored?.batchId);
  // Keep the library history entry in sync for both the in-page arrow and browser Back.
  useEffect(() => {
    const importHistory = panel ? { filter, importsPage, batchId, pageSize, importsSize } : undefined;
    if (panel || location.state?.importHistory) {
      navigate(".", { replace: true, state: { ...location.state, importHistory } });
    }
  }, [panel, filter, importsPage, batchId, pageSize, importsSize]);
  const allowRetry = can(PERMS.CLIP_LAB_IMPORT);
  const failed = imports.filter(retryable);
  const update = (change: Partial<typeof initial>) => {
    setResult(undefined);
    setFilter(old => ({ ...old, page: 1, ...change }));
  };
  const reload = () => { setRefreshing(true); setRefresh(n => n + 1); };
  const deletion = useCatalogDelete("assets", result?.items, filter, () => {
    setSelected(undefined);
    reload();
  });
  useEffect(() => {
    const ctrl = new AbortController();
    const { signal } = ctrl;
    const scope = { brand_id: filter.brand ?? undefined, spu_id: filter.spu ?? undefined };
    let timer: number;
    async function load() {
      try {
        const [res, records] = await Promise.all([
          library.list({ ...scope, page: filter.page, page_size: pageSize, search: filter.search.trim(), source_id: filter.source,
            level: filter.level || undefined, fw_class: filter.fw_class || undefined,
            sg_function: filter.sg_function || undefined, needs_review: filter.needs_review || undefined,
            replaceable_only: filter.replaceable_only || undefined,
            exclude_festival: filter.exclude_festival || undefined }, signal),
          library.imports({ ...scope, page: importsPage, page_size: panel ? importsSize : 50, batch_id: batchId }, signal),
        ]);
        if (signal.aborted) return;
        if (!res.items.length && filter.page > 1) {
          update({ page: pageCount(res.total, pageSize) });
          return;
        }
        setResult(res);
        setHistory(records);
        setError("");
        timer = window.setTimeout(load, records.active ? 2000 : 15000);
      } catch (e) {
        if (!signal.aborted) setError(e instanceof Error ? e.message : "原料加载失败");
      } finally {
        if (!signal.aborted) setRefreshing(false);
      }
    }
    timer = window.setTimeout(load, filter.search ? 230 : 0);
    return () => { ctrl.abort(); window.clearTimeout(timer); };
  }, [filter, pageSize, importsPage, importsSize, panel, refresh, uploaded, batchId]);
  async function retry(rows: LibraryImport[]) {
    setRetrying(true);
    try {
      const ids = rows.filter(row => row.stage === "catalog").map(row => row.id);
      let queued = ids.length ? (await library.retry(ids)).queued : 0;
      for (const row of rows) if (row.stage === "analysis") {
        await clipApi.reanalyze(row.source_id);
        queued++;
      }
      showToast("已重新提交 " + queued + " 条视频，稍后自动处理", "success");
      reload();
    } catch (e) { showToast(e instanceof Error ? e.message : "重试失败", "error"); }
    finally { setRetrying(false); }
  }

  return <div className="space-y-5 theme-text-main" onDragOver={e => e.preventDefault()} onDrop={e => {
    e.preventDefault();
    if (allowRetry && !uploading && !files && e.dataTransfer.files.length) setFiles(Array.from(e.dataTransfer.files));
  }}>
    <ClipHeader count={result?.total} placeholder="搜索动作、部位或工具" maxLength={160} search={filter.search}
      onSearch={search => update({ search })} onRefresh={reload} refreshing={refreshing}
      filtered={filtered} onReset={() => { setImportsPage(1); update(initial); }}
      actions={<>
        {deletion.bulk}
        <button className={button} onClick={() => setDictOpen(true)}><BookOpenText size={16} />意图词典</button>
        <button className={button} onClick={() => { setPanel(true); reload(); }}><ListChecks size={16} />入库记录
          {!!history?.active && <Waiting>已完成 {history.completed} / {history.total} 条</Waiting>}
          {!!history?.failed && <span className="badge-amber rounded-md px-1.5 text-xs">{history.failed} 异常</span>}
        </button>
        {allowRetry && <button className="theme-btn-primary inline-flex gap-2 items-center font-medium text-sm rounded-xl px-4 h-10 disabled:opacity-50"
          disabled={uploading} onClick={() => setFiles([])}><Upload size={16} />{uploading ? "正在上传" : "导入原料视频"}</button>}
      </>}
      brandBar={<BrandSpuFilterBar singleRow onTreeLoaded={setTree} brandId={filter.brand} spuId={filter.spu} onChange={(brand, spu) => {
        setImportsPage(1); setHistory(undefined); update({ brand, spu, source: undefined, name: "" });
      }}>
        <LibraryCategories value={{ level: filter.level, fw_class: filter.fw_class, sg_function: filter.sg_function, needs_review: filter.needs_review, replaceable_only: filter.replaceable_only, exclude_festival: filter.exclude_festival }}
          onChange={next => update(next)} />
      </BrandSpuFilterBar>} />
    <ImportProgress material onFilter={item => {
      setBatchId(item.id); setImportsPage(1); setHistory(undefined); setPanel(true); reload();
      setFilter({ ...initial, brand: item.brandId, spu: item.spuId });
    }} />
    {files && <SourceImport material tree={tree} initialFiles={files} selectedBrand={filter.brand} selectedSpu={filter.spu}
      memoryKey={"clip-lab:last-material-spu:" + user?.id} onClose={() => setFiles(null)}
      onSubmit={(brand, spu) => {
        setImportsPage(1); setHistory(undefined); setFilter({ ...initial, brand, spu }); setFiles(null);
      }} />}
    {filter.source && <button className={button + " max-w-full"} onClick={() => update({ source: undefined, name: "" })}>
      <span className="truncate">来源：{filter.name}</span><X size={13} /></button>}
    <section aria-label="原料库" className="space-y-4">
      {error ? <div className="glass-panel p-8 rounded-2xl text-center">{error}
        <button onClick={reload} className="ml-3 theme-text-accent">重试</button></div> :
        !result ? <div className="grid place-items-center h-56 text-sm theme-text-muted"><Waiting>正在加载原料</Waiting></div> :
        !result.items.length ? <div className="glass-panel rounded-2xl py-20 px-6 text-center">
          <Inbox size={34} className="mx-auto theme-text-muted mb-4" />
          {filtered || filter.page > 1 ? <>
            <h3 className="font-medium">没有符合条件的原料</h3>
            <button className="theme-text-accent text-sm mt-2" onClick={() => { setImportsPage(1); update(initial); }}>查看全部原料</button>
          </> : <>
            <h3 className="font-medium">暂无可用原料</h3>
            <p className="text-sm theme-text-muted mt-2">导入视频后自动切割并入库，可在入库记录中校对切点。</p>
          </>}
        </div> :
        <div className={clipGrid}>
          {result.items.map(item => <Card key={item.id} item={item} check={deletion.check} show={() => setSelected(item)}
            filter={() => update({ source: item.source_id, name: item.original_name })} />)}
        </div>}
      {result && result.total > 0 && <Pagination name="原料" total={result.total} page={filter.page} pageSize={pageSize}
        loading={refreshing} onChange={(page, size) => {
          setRefreshing(true);
          setPageSize(size);
          setFilter(old => ({ ...old, page }));
        }} />}
    </section>
    {dictOpen && <IntentDictionaryModal tree={tree} initialSpuId={filter.spu}
      onClose={() => setDictOpen(false)} onChanged={reload} />}
    {selected && <LibraryPlayer initial={selected} search={filter.search} close={() => setSelected(undefined)}
      remove={deletion.single} />}
    {panel && <Modal open onClose={() => { setPanel(false); if (batchId) setHistory(undefined); setBatchId(undefined); setImportsPage(1); }} title={batchId ? "本批入库记录" : "入库记录"}
      bodyRef={importsRef}
      footer={<Pagination name="入库记录" inline showTotal scrollRef={importsRef}
        page={importsPage} pageSize={importsSize} total={history?.total ?? 0} loading={refreshing}
        onChange={(page, size) => {
          setRefreshing(true);
          setImportsPage(page);
          setImportsSize(size);
        }} />}
      subtitle={imports.some(row => row.status === "awaiting_review")
        ? "请逐条校对待确认的视频。确认全部切点后，在校对页选择「整批入库」。"
        : "视频切割后自动入库。需要调整时，可校对整条视频的切点，保存后自动更新原料。"}>
      {history && history.completed < history.total && <div className="flex items-center gap-3 flex-wrap text-sm">
        <span role="status" className="font-medium tabular-nums inline-flex gap-2 items-center">
          {!!history.active && <LoaderCircle aria-hidden size={14} className="theme-text-accent motion-safe:animate-spin" />}
          {batchId ? "本批" : ""}已完成 {history.completed} / {history.total} 条
        </span>
        {!!history.failed && <span className="text-xs theme-text-muted">{history.failed} 条异常</span>}
        {allowRetry && failed.length > 0 && <button className={button + " ml-auto"} disabled={retrying}
          onClick={() => retry(failed)}>{retrying ? <Waiting>提交中</Waiting> : "重试本页失败项（" + failed.length + "）"}</button>}
      </div>}
      {!imports.length && <p className="my-5 text-sm theme-text-muted">{refreshing ? <Waiting>正在加载入库记录</Waiting> : error || "暂无入库记录"}</p>}
      {imports.map(row => <div key={row.stage + row.id} className="py-4 border-b border-[var(--border-subtle)] last:border-0">
        <p className="break-all text-sm font-medium">{row.original_name}</p>
        <div className="flex flex-wrap gap-2 items-center mt-2 text-xs">
          <ImportStatus row={row} />
          {row.stage === "catalog" && row.status !== "awaiting_review" && !busy(row) && <span className="theme-text-muted">已入库 {row.count} 条素材（含组内镜头）</span>}
          {row.can_review && <Link className="ml-auto theme-text-accent hover:underline"
            state={{ importHistory: { filter, importsPage, batchId, pageSize, importsSize } }}
            to={"/clip-lab/review/" + row.source_id}>校对切点</Link>}
          {allowRetry && retryable(row) && <button disabled={retrying} className="ml-auto theme-text-accent" onClick={() => retry([row])}>
            {row.stage === "analysis" ? "v1.0 开始分析" : "重试入库"}
          </button>}
        </div>
        {row.errors.map((msg, i) => <p key={i} className="mt-2 text-xs theme-text-muted">{msg}</p>)}
      </div>)}
    </Modal>}
  </div>;
}
