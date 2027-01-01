import { useEffect, useRef, useState } from "react";
import { Pagination } from "@/components/Pagination";
import { DEFAULT_GRID_PAGE_SIZE, DEFAULT_PAGE_SIZE, PAGE_SIZES, pageCount } from "@/lib/pagination";
import { useLocation, useNavigate } from "react-router-dom";
import { useClipUploads } from "@/components/ClipUploadQueue";
import { ImportProgress, SourceImport } from "@/components/clip-lab/SourceImport";
import { ProgressBar, Waiting } from "@/components/clip-lab/ClipProgress";
import { importActive as busy } from "@/lib/clipProgress";
import { clipApi } from "@/lib/clipLab";
import { useCatalogDelete } from "@/components/clip-lab/useCatalogDelete";
import {
  ChevronRight, Copy, Inbox, ListChecks, Play, Trash2, Upload, User, Users, X,
} from "lucide-react";
import { ClipHeader, clipButton as button, clipGrid, useClipBrands } from "@/components/clip-lab/ClipHeader";
import { PersonaRosterModal } from "@/components/clip-lab/PersonaRosterModal";
import { LibraryCategories } from "@/components/clip-lab/LibraryCategories";
import { BrandSpuBadges } from "@/components/BrandSpuBadges";
import { BrandSpuFilterBar } from "@/components/BrandSpuFilterBar";
import { Modal } from "@/components/Modal";
import { useConfirm } from "@/components/ConfirmDialog";
import { useToast } from "@/components/Toast";
import { ClipCardMetrics } from "@/components/clip-lab/ClipCardMetrics";
import { AssetMedia, DownloadAsset, LibraryPlayer, duration } from "@/components/clip-lab/LibraryPlayer";
import { library, type Asset, type LibraryImport, type LibraryImportPage } from "@/lib/clipLibrary";
import { useClipPlatforms } from "@/lib/clipPlatforms";
import { formatDateTime } from "@/lib/format";
import { useAuth } from "@/lib/auth";
import { PERMS } from "@/lib/permissions";
import type { PaginatedResponse } from "@/types/api";

const initial = { brand: null as number | null, spu: null as number | null, platform: "",
  level: "", fw_class: "", sg_function: "", needs_review: false,
  replaceable_only: false, exclude_festival: false,
  source: undefined as number | undefined, name: "", search: "", page: 1 };
const actionable = (row: LibraryImport) => ["pending", "failed", "partial", "cancelled"].includes(row.status);
type ImportStatusTab = "" | "active" | "pending" | "failed" | "ready";

function ImportStatus({ row }: { row: LibraryImport }) {
  if (row.stage === "analysis" && row.status === "processing") {
    const phaseLabel = row.progress >= 78 ? "去字幕清洗中" : "自动拆解中";
    return <span className="inline-flex items-center gap-2 tabular-nums">
      <span className="badge-crimson rounded-md px-2 py-0.5 text-[11px] font-semibold border whitespace-nowrap">
        {phaseLabel} {row.progress}%
      </span>
      <span className="w-24"><ProgressBar label={phaseLabel + "进度"} percent={row.progress} /></span>
    </span>;
  }
  if (row.status === "pending") {
    return <span className="badge-slate rounded-md px-2 py-0.5 text-[11px] font-semibold border whitespace-nowrap">待分析</span>;
  }
  if (row.status === "ready" && row.stage === "catalog") {
    return <span className="badge-emerald rounded-md px-2 py-0.5 text-[11px] font-semibold whitespace-nowrap">已完成</span>;
  }
  if (row.status === "cancelled") {
    return <span className="badge-slate rounded-md px-2 py-0.5 text-[11px] font-semibold whitespace-nowrap">已取消</span>;
  }
  if (row.status === "failed" || row.status === "partial") {
    return <span className="badge-amber rounded-md px-2 py-0.5 text-[11px] font-semibold whitespace-nowrap">
      {row.status === "partial" ? "部分失败" : "分析失败"}
    </span>;
  }
  const label = row.status === "queued" ? "排队中" : "准备入库";
  return <span className="badge-slate rounded-md px-2 py-0.5 text-[11px] font-semibold whitespace-nowrap"><Waiting>{label}</Waiting></span>;
}

function Card({ item, show, filter, check, tourAnchor }: { item: Asset; show: () => void; filter: () => void;
  check: ReturnType<typeof useCatalogDelete>["check"]; tourAnchor?: boolean }) {
  const meta = item.v1_meta;
  const isFramework = item.kind === "framework";
  const typeLabel = isFramework ? "整段框架" : "画面镜头";
  const shortTitle = (
    meta?.canonical_intent
    || item.display_name.split("·").slice(-1)[0]?.trim()
    || item.display_name
  );
  const subParts = isFramework
    ? [meta?.fw_class_label || item.category].filter(Boolean)
    : [meta?.sg_function_label || item.category, (meta?.subject_zone_label || "").split("·")[0]].filter(Boolean);
  const subLine = subParts.join(" ");
  return <article data-tour={tourAnchor ? "clip-library-card" : undefined} className="relative glass-panel glass-panel-hover min-w-0 rounded-2xl overflow-hidden flex flex-col">
    {check(item, item.display_name)}
    <button type="button" aria-label={(item.has_children ? "展开组合 " : "预览 ") + item.display_name} onClick={show}
      className="relative group grid place-items-center w-full overflow-hidden bg-slate-950 aspect-square">
      <AssetMedia item={item} />
      <div className="absolute top-2.5 left-2.5 flex flex-wrap items-center gap-1 max-w-[88%]">
        <span className={"text-[11px] font-medium rounded-md px-1.5 py-0.5 text-white " +
          (isFramework ? "bg-violet-600/90" : "bg-sky-600/90")}>
          {typeLabel}
        </span>
        {meta?.clean_edition ? (
          <span className="text-[11px] font-medium rounded-md px-1.5 py-0.5 bg-emerald-600/90 text-white">去字幕静音</span>
        ) : meta && (
          <span className="text-[11px] font-medium rounded-md px-1.5 py-0.5 bg-slate-800/85 text-white/95">含原声</span>
        )}
        {meta?.has_festival_timing && (
          <span className="text-[11px] font-medium rounded-md px-1.5 py-0.5 bg-orange-500/90 text-white">
            {meta.festival_tag || "节日"}
          </span>
        )}
      </div>
      <span className="absolute bottom-2.5 left-2.5 flex gap-1.5 items-center rounded-md bg-black/65 text-white text-xs px-2 py-1 tabular-nums">
        <Play size={11} fill="currentColor" />{duration(item)}
      </span>
      {(item.variant_count ?? 1) > 1 && (
        <span className="absolute bottom-2.5 right-2.5 rounded-md bg-black/65 text-white text-[11px] font-medium px-1.5 py-0.5 tabular-nums">
          含 {item.variant_count} 个时长
        </span>
      )}
    </button>
    <div className="flex items-start gap-2 px-2.5 pt-2.5 sm:px-4 sm:pt-3.5">
      <div className="min-w-0 flex-1 space-y-1">
        <button onClick={show} className="block w-full truncate text-left text-sm font-semibold hover:text-[var(--accent-1)]"
          title={item.display_name}>{shortTitle}</button>
        {item.spu_name && <BrandSpuBadges spu={item.spu_name} size="xs" />}
        {subLine && <p className="truncate text-xs theme-text-secondary" title={subLine}>{subLine}</p>}
        <button title={"按来源筛选 " + item.original_name} aria-label={"按来源筛选 " + item.original_name} onClick={filter}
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
  const [pageSize, setPageSize] = useState(restored?.pageSize && PAGE_SIZES.includes(restored.pageSize) ? restored.pageSize : DEFAULT_GRID_PAGE_SIZE);
  const [filtersOpen, setFiltersOpen] = useState(false);
  const [result, setResult] = useState<PaginatedResponse<Asset>>();
  const [history, setHistory] = useState<LibraryImportPage>();
  const imports = history?.items ?? [];
  const [importsPage, setImportsPage] = useState(restored?.importsPage ?? 1);
  const [importsSize, setImportsSize] = useState(restored?.importsSize ?? DEFAULT_PAGE_SIZE);
  const importsRef = useRef<HTMLDivElement>(null);
  const [error, setError] = useState("");
  const [selected, setSelected] = useState<Asset>();
  const { tree, setTree, scoped } = useClipBrands(filter.brand, filter.spu);
  const platforms = useClipPlatforms();
  const filtered = !!(scoped || filter.platform || filter.level || filter.fw_class || filter.sg_function || filter.needs_review || filter.replaceable_only || filter.exclude_festival || filter.search || filter.source);
  const [panel, setPanel] = useState(!!restored);
  const [importTab, setImportTab] = useState<ImportStatusTab>("");
  const [rosterOpen, setRosterOpen] = useState(false);
  const [expandedErrKey, setExpandedErrKey] = useState<string | null>(null);
  const [refresh, setRefresh] = useState(0);
  const [refreshing, setRefreshing] = useState(false);
  const [retrying, setRetrying] = useState(false);
  const [cancellingSourceId, setCancellingSourceId] = useState<number | null>(null);
  const [deletingSourceId, setDeletingSourceId] = useState<number | null>(null);
  const { showToast } = useToast();
  const confirm = useConfirm();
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
  const pageActionable = imports.filter(actionable);
  const pageHasPending = pageActionable.some(r => r.status === "pending");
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
            platform_code: filter.platform || undefined,
            level: filter.level || undefined, fw_class: filter.fw_class || undefined,
            sg_function: filter.sg_function || undefined, needs_review: filter.needs_review || undefined,
            replaceable_only: filter.replaceable_only || undefined,
            exclude_festival: filter.exclude_festival || undefined }, signal),
          library.imports({
            ...scope,
            page: importsPage,
            page_size: panel ? importsSize : 50,
            batch_id: batchId,
            status_filter: panel && importTab ? importTab : undefined,
          }, signal),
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
  }, [filter, pageSize, importsPage, importsSize, panel, importTab, refresh, uploaded, batchId]);
  async function retry(rows: LibraryImport[]) {
    setRetrying(true);
    try {
      const ids = rows.filter(row => row.stage === "catalog").map(row => row.id);
      let queued = ids.length ? (await library.retry(ids)).queued : 0;
      for (const row of rows) if (row.stage === "analysis") {
        await clipApi.reanalyze(row.source_id);
        queued++;
      }
      showToast("已提交 " + queued + " 条视频，稍后自动拆解入库", "success");
      reload();
    } catch (e) { showToast(e instanceof Error ? e.message : "提交失败", "error"); }
    finally { setRetrying(false); }
  }
  async function cancelImportRow(row: LibraryImport) {
    setCancellingSourceId(row.source_id);
    try {
      await library.cancelImport(row.source_id);
      showToast("已取消排队任务", "success");
      reload();
    } catch (e) { showToast(e instanceof Error ? e.message : "取消失败", "error"); }
    finally { setCancellingSourceId(null); }
  }
  async function removeImportRow(row: LibraryImport) {
    const hasAssets = row.status === "ready" || row.count > 0;
    const ok = await confirm({
      title: `确定删除「${row.original_name}」？`,
      message: hasAssets
        ? `将同时删除该视频拆出的全部原料（共 ${row.count} 条）并永久清理磁盘中的原视频、帧索引与去字幕文件，删除后不可恢复。`
        : "将移除该入库记录并永久清理磁盘中的原视频文件，删除后不可恢复。",
      tone: "danger",
      confirmText: "彻底删除",
    });
    if (!ok) return;
    setDeletingSourceId(row.source_id);
    try {
      await library.deleteImport(row.source_id);
      showToast("已删除入库视频并释放存储空间", "success");
      reload();
    } catch (e) { showToast(e instanceof Error ? e.message : "删除失败", "error"); }
    finally { setDeletingSourceId(null); }
  }

  return <div className="space-y-5 theme-text-main" onDragOver={e => e.preventDefault()} onDrop={e => {
    e.preventDefault();
    if (allowRetry && !uploading && !files && e.dataTransfer.files.length) setFiles(Array.from(e.dataTransfer.files));
  }}>
    <ClipHeader expanded={filtersOpen} onExpand={setFiltersOpen} count={result?.total} placeholder="搜索动作、部位或工具" maxLength={160} search={filter.search}
      onSearch={search => update({ search })} onRefresh={reload} refreshing={refreshing}
      filtered={filtered} onReset={() => { setImportsPage(1); update(initial); }}
      actions={<>
        {deletion.bulk}
        <button data-tour="clip-library-roster" className={button + " hm-roster"} title="人物花名册" aria-label="人物花名册" onClick={() => setRosterOpen(true)}><Users size={16} />人物花名册</button>
        <button data-tour="clip-library-history" className={button + " hm-history"} onClick={() => { setPanel(true); reload(); }}><ListChecks size={16} />入库记录
          {!!history?.active && <Waiting>已完成 {history.completed} / {history.all_total ?? history.total} 条</Waiting>}
          {!!history?.pending && !history?.failed && <span className="badge-slate rounded-md px-1.5 text-xs">{history.pending} 待分析</span>}
          {!!history?.failed && <span className="badge-amber rounded-md px-1.5 text-xs">{history.failed} 失败</span>}
        </button>
        {allowRetry && <button className="theme-btn-primary inline-flex gap-2 items-center font-medium text-sm rounded-xl px-4 h-10 disabled:opacity-50"
          disabled={uploading} onClick={() => setFiles([])}><Upload size={16} />{uploading ? "正在上传" : "导入原料"}</button>}
      </>}
      brandBar={<BrandSpuFilterBar singleRow onTreeLoaded={setTree} brandId={filter.brand} spuId={filter.spu} onChange={(brand, spu) => {
        setImportsPage(1); setHistory(undefined); update({ brand, spu, source: undefined, name: "" });
      }} />}>
        <LibraryCategories value={{ level: filter.level, fw_class: filter.fw_class, sg_function: filter.sg_function, needs_review: filter.needs_review, replaceable_only: filter.replaceable_only, exclude_festival: filter.exclude_festival }}
          onChange={next => update(next)} />
        <select aria-label="来源平台" value={filter.platform} onChange={e => update({ platform: e.target.value })}
          className="theme-select h-8 rounded-full px-3 text-xs shrink-0">
          <option value="">全部平台</option>
          {platforms.map(p => <option key={p.code} value={p.code}>{p.name}</option>)}
        </select>
    </ClipHeader>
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
            <p className="text-sm theme-text-muted mt-2">导入原料后系统会自动拆解、去字幕静音并入库。</p>
          </>}
        </div> :
        <div className={clipGrid}>
          {result.items.map((item, idx) => <Card key={item.id} item={item} tourAnchor={idx === 0} check={deletion.check} show={() => setSelected(item)}
            filter={() => update({ source: item.source_id, name: item.original_name })} />)}
        </div>}
      {result && result.total > 0 && <Pagination name="原料" total={result.total} page={filter.page} pageSize={pageSize}
        loading={refreshing} onChange={(page, size) => {
          setRefreshing(true);
          setPageSize(size);
          setFilter(old => ({ ...old, page }));
        }} />}
    </section>
    {rosterOpen && <PersonaRosterModal tree={tree} initialBrandId={filter.brand}
      onClose={() => setRosterOpen(false)} onChanged={reload} />}
    {selected && <LibraryPlayer initial={selected} search={filter.search} close={() => setSelected(undefined)}
      remove={deletion.single} />}
    {panel && <Modal open maxWidthClass="max-w-2xl"
      onClose={() => { setPanel(false); if (batchId) setHistory(undefined); setBatchId(undefined); setImportTab(""); setImportsPage(1); }}
      title={batchId ? "本批入库记录" : "入库记录"}
      bodyRef={importsRef}
      footer={<Pagination name="入库记录" inline showTotal scrollRef={importsRef}
        page={importsPage} pageSize={importsSize} total={history?.total ?? 0} loading={refreshing}
        onChange={(page, size) => {
          setRefreshing(true);
          setImportsPage(page);
          setImportsSize(size);
        }} />}>
      <div className="flex flex-wrap items-center gap-2 mb-3">
        {([
          { key: "" as ImportStatusTab, label: "全部", count: history?.all_total ?? history?.total ?? 0, show: true },
          { key: "active" as ImportStatusTab, label: "处理中", count: history?.active ?? 0, show: !!(history?.active || importTab === "active") },
          { key: "pending" as ImportStatusTab, label: "待分析", count: history?.pending ?? 0, show: !!(history?.pending || importTab === "pending") },
          { key: "failed" as ImportStatusTab, label: "失败/取消", count: history?.failed ?? 0, show: !!(history?.failed || importTab === "failed") },
          { key: "ready" as ImportStatusTab, label: "已完成", count: history?.completed ?? 0, show: true },
        ]).filter(t => t.show).map(t => (
          <button key={t.key || "all"} type="button"
            onClick={() => { setImportTab(t.key); setImportsPage(1); }}
            className={"px-3 py-1 rounded-full text-xs border transition-colors whitespace-nowrap " +
              (importTab === t.key
                ? "badge-crimson font-semibold"
                : "bg-[var(--surface-inset)] border-[var(--border-subtle)] theme-text-muted hover:text-[var(--text-main)]")}>
            {t.label} <span className="tabular-nums opacity-80 ml-0.5">{t.count}</span>
          </button>
        ))}
        {allowRetry && pageActionable.length > 0 && (
          <button type="button" disabled={retrying} onClick={() => retry(pageActionable)}
            className="ml-auto theme-btn-primary inline-flex items-center gap-1.5 rounded-xl px-3.5 h-8 text-xs font-semibold disabled:opacity-50 whitespace-nowrap">
            {retrying ? <Waiting>提交中</Waiting> : (pageHasPending ? `批量开始分析（${pageActionable.length}）` : `重试失败项（${pageActionable.length}）`)}
          </button>
        )}
      </div>
      {!imports.length && <p className="my-6 text-center text-sm theme-text-muted">{refreshing ? <Waiting>正在加载入库记录</Waiting> : error || "当前分类暂无记录"}</p>}
      <div className="divide-y divide-[var(--border-subtle)]">
        {imports.map((row, idx) => {
          const rowKey = row.stage + row.id;
          const errText = (row.status === "failed" || row.status === "partial") ? (row.errors[0] || "") : "";
          const errExpanded = expandedErrKey === rowKey;
          return (
          <div key={rowKey} className="py-3 space-y-2">
          <div className="flex items-center gap-3">
            <div className="min-w-0 flex-1 space-y-1.5">
              <p className="truncate text-sm font-semibold" title={row.original_name}>{row.original_name}</p>
              <div className="flex flex-wrap items-center gap-2 text-xs theme-text-muted">
                <ImportStatus row={row} />
                {row.creator_name && (
                  <span className="inline-flex items-center gap-1 theme-text-muted whitespace-nowrap tabular-nums">
                    <User size={11} />
                    {row.creator_name}
                    {row.created_at ? ` ${formatDateTime(row.created_at)}` : ""}
                  </span>
                )}
                {row.stage === "catalog" && row.status === "ready" && (
                  <span className="tabular-nums">已入库 {row.count} 条素材</span>
                )}
                {row.status === "pending" && <span>历史迁移视频，点击自动拆解入库</span>}
                {errText && (
                  <span className="group/err relative inline-flex max-w-[380px] min-w-0">
                    <button
                      type="button"
                      onClick={() => setExpandedErrKey(errExpanded ? null : rowKey)}
                      className="truncate text-left text-[var(--tone-amber-text)] hover:opacity-80 underline decoration-dotted underline-offset-2 cursor-pointer"
                    >
                      {errText}
                    </button>
                    <span
                      role="tooltip"
                      className={
                        "pointer-events-none opacity-0 group-hover/err:opacity-100 transition-opacity duration-150 " +
                        "absolute left-0 z-50 w-[440px] max-w-[78vw] rounded-xl border border-[var(--badge-rose-border)] " +
                        "bg-[var(--modal-bg)] p-3 text-xs leading-relaxed text-[var(--tone-rose-text)] shadow-xl whitespace-pre-wrap break-all " +
                        (idx === 0 ? "top-full mt-2" : "bottom-full mb-2")
                      }
                    >
                      {errText}
                      <span className="block mt-1.5 text-[10px] text-[var(--text-muted)]">点击展开完整内容或复制</span>
                    </span>
                  </span>
                )}
                {row.stage === "analysis" && row.status === "processing" && (
                  <span>{row.progress >= 78 ? "正在执行云端去字幕" : "正在提取画面与口播"}</span>
                )}
              </div>
            </div>
            <div className="flex items-center gap-2 shrink-0">
              {row.status === "ready" && row.stage === "catalog" && (
                <button type="button"
                  onClick={() => {
                    setPanel(false);
                    setBatchId(undefined);
                    setImportTab("");
                    update({ source: row.source_id, name: row.original_name });
                  }}
                  className="inline-flex items-center gap-0.5 text-xs font-medium text-[var(--tone-emerald-text)] hover:underline whitespace-nowrap">
                  查看原料 <ChevronRight size={13} />
                </button>
              )}
              {allowRetry && row.status === "pending" && (
                <button type="button" disabled={retrying} onClick={() => retry([row])}
                  className="inline-flex items-center gap-1 text-xs font-semibold theme-text-accent hover:underline whitespace-nowrap disabled:opacity-50">
                  <Play size={11} fill="currentColor" /> 开始分析
                </button>
              )}
              {row.status === "queued" && row.can_cancel && (
                <button type="button" disabled={cancellingSourceId === row.source_id}
                  onClick={() => cancelImportRow(row)}
                  className="theme-btn-secondary rounded-lg px-2.5 h-7 text-xs font-medium whitespace-nowrap disabled:opacity-50">
                  取消排队
                </button>
              )}
              {allowRetry && (row.status === "failed" || row.status === "partial" || row.status === "cancelled") && (
                <button type="button" disabled={retrying} onClick={() => retry([row])}
                  className="theme-btn-secondary rounded-lg px-2.5 h-7 text-xs font-medium whitespace-nowrap disabled:opacity-50">
                  重试
                </button>
              )}
              {allowRetry && !busy(row) && (row.can_delete ?? true) && (
                <button type="button" aria-label={"删除 " + row.original_name} title="删除入库视频"
                  disabled={deletingSourceId === row.source_id}
                  onClick={() => removeImportRow(row)}
                  className="grid place-items-center size-7 rounded-lg theme-text-muted hover:text-rose-400 hover:bg-rose-500/10 transition-colors disabled:opacity-40">
                  <Trash2 size={14} />
                </button>
              )}
            </div>
          </div>
          {errText && errExpanded && (
            <div className="badge-rose flex items-start gap-2 rounded-xl border px-3 py-2 text-xs leading-relaxed">
              <p className="flex-1 min-w-0 whitespace-pre-wrap break-all">{errText}</p>
              <button
                type="button"
                onClick={() => {
                  void navigator.clipboard?.writeText(errText);
                  showToast("已复制完整报错", "success");
                }}
                className="shrink-0 inline-flex items-center gap-1 rounded-lg border border-[var(--badge-rose-border)] px-2 py-1 text-[11px] text-[var(--badge-rose-text)] hover:bg-[var(--surface-hover)] whitespace-nowrap"
              >
                <Copy size={12} /> 复制
              </button>
            </div>
          )}
          </div>
        );})}
      </div>
    </Modal>}
  </div>;
}
