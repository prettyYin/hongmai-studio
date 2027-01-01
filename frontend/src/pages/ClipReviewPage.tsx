import { WorkspaceTitle } from "@/components/Layout";
import { useEffect, useMemo, useRef, useState } from "react";
import { ArrowLeft, Check, ChevronLeft, ChevronRight, CheckCircle2, Keyboard, LoaderCircle, PencilLine, Redo2, RotateCcw, Save, Trash2, Undo2 } from "lucide-react";
import { Waiting } from "@/components/clip-lab/ClipProgress";
import { Link, useLocation, useNavigate, useParams } from "react-router-dom";
import { BrandSpuBadges } from "@/components/BrandSpuBadges";
import { GlassCard } from "@/components/GlassCard";
import { Modal } from "@/components/Modal";
import { useConfirm } from "@/components/ConfirmDialog";
import { useToast } from "@/components/Toast";
import { useAuth } from "@/lib/auth";
import { PERMS } from "@/lib/permissions";
import { clipApi, type ClipDetail } from "@/lib/clipLab";
import { ExportAction } from "@/components/clip-lab/ExportAction";
import { FrameworkReview } from "@/components/clip-lab/FrameworkReview";
import { ReviewDeck } from "@/components/clip-lab/ReviewDeck";
import { ReviewTimeline } from "@/components/clip-lab/ReviewTimeline";
import { GroupLabels, useRecommendations } from "@/components/clip-lab/RecommendationList";
import { SourceFrames } from "@/components/clip-lab/SourceFrame";
import { ThumbnailSheets } from "@/components/clip-lab/ShotThumbnail";
import { sameCuts, segmentList } from "@/components/clip-lab/reviewClock";
import { useCutDraft } from "@/components/clip-lab/useCutDraft";
import { usePreview } from "@/components/clip-lab/usePreview";
import "@/components/clip-lab/review.css";

const libraryPath = "/clip-lab/library";

function ShortcutHelp({ close }: { close: () => void }) {
  const keys = [
    ["空格", "播放或暂停，对照时循环播放切点前后各半秒"],
    ["← / →", "逐帧查看，对照时前移或后移切点"],
    ["↑ / ↓", "检查上一个或下一个切点"],
    ["S", "在当前帧前添加切点"],
    ["Delete", "删除选中切点，合并左右两镜"],
    ["Ctrl + Z", "撤销上次操作"],
    ["Ctrl + Shift + Z", "重做"],
    ["Ctrl + S", "保存草稿"],
    ["Esc", "退出切点对照"],
  ];
  return (
    <Modal open onClose={close} title="操作说明" subtitle="帧号从 0 开始，切点表示下一镜的第一帧。">
      <div className="space-y-3">
        {keys.map(([key, action]) => (
          <div key={key} className="flex items-center gap-3 text-sm justify-between">
            <span>{action}</span>
            <kbd className="shrink-0 rounded-lg px-2 py-1 text-xs border border-[var(--border-subtle)] bg-[var(--surface)]">{key}</kbd>
          </div>
        ))}
        <p className="pt-3 text-xs text-[var(--text-muted)] border-t border-[var(--border-subtle)]">
          草稿会自动保存。确认切点后可随时恢复到这次确认的位置。试导出按当前已保存的切点分段，1～3 帧的独立残片连同对应音频自动剔除，原片不受影响。
        </p>
      </div>
    </Modal>
  );
}

function Review({ source, reload }: { source: ClipDetail; reload: () => void }) {
  const confirm = useConfirm();
  const { showToast } = useToast();
  const { can } = useAuth();
  const navigate = useNavigate();
  const { state, search } = useLocation();
  const backLabel = state?.fromSources ? "返回原片库" : state?.importHistory ? "返回入库记录" : "返回原料库";
  const preview = usePreview(source);
  const [framework, setFramework] = useState(() => new URLSearchParams(search).get("framework") === "1");
  const [cut, setCut] = useState<number | null>(null);
  const previousFrame = useRef(0);
  const [help, setHelp] = useState(false);
  const [commit, setCommit] = useState<"batch" | "cuts">();
  const committing = !!commit;
  const draft = useCutDraft(source);
  const { cuts, saved, saving, dirty, problem, conflict } = draft;
  const segments = useMemo(() => segmentList(cuts, source.frame_count), [cuts, source.frame_count]);
  const recommendations = useRecommendations(saved, saving || dirty || committing || conflict, segments);
  const removed = segments.filter((s) => s.excluded).length;
  const current = cut ?? preview.frame;
  const confirmed = saved.confirmed && !dirty && !saving;
  const onBoundary = cuts.includes(current);
  const batch = saved.review_batch ?? [];
  const pending = batch.filter(item => item.source_id === saved.id ? !confirmed : !item.confirmed);

  async function releaseBatch() {
    if (!batch.length || pending.length || saving || dirty || committing || conflict) return;
    preview.pause();
    if (!await confirm({
      title: "确认整批入库",
      message: "按已确认的最新切点处理本批 " + batch.length + " 条视频。入库后，素材可用于智能裂变。",
      confirmText: "整批入库", tone: "primary",
    })) return;
    setCommit("batch");
    try {
      const versions = Object.fromEntries(batch.map(item => [item.source_id, item.version]));
      const { queued } = await clipApi.releaseBatch(saved.id, versions);
      showToast("已提交 " + queued + " 条视频，可在入库记录中查看进度", "success");
      navigate(state?.fromSources ? "/clip-lab/sources" : libraryPath, { replace: true, state });
    } catch (e) {
      showToast(e instanceof Error ? e.message : "提交入库失败", "error");
    } finally {
      setCommit(undefined);
    }
  }

  function inspect(n: number | null) {
    if (n != null && cut == null) previousFrame.current = preview.frame;
    preview.seek(n ?? previousFrame.current);
    setCut(n);
  }

  function visit(next: boolean) {
    const value = next ? cuts.find((n) => n > current) : cuts.filter((n) => n < current).at(-1);
    if (value !== undefined) inspect(value);
  }

  function seek(frame: number) {
    setCut(null);
    preview.seek(frame);
  }

  function add() {
    if (onBoundary || current === 0 || committing) return;
    preview.pause();
    draft.edit([...cuts, current].sort((a, b) => a - b), cut);
  }

  function remove(n: number) {
    if (!cuts.includes(n) || committing) return;
    draft.edit(cuts.filter((p) => p !== n), n);
    seek(n);
  }

  function move(n: number) {
    if (cut == null || n === cut || committing) return;
    const i = cuts.indexOf(cut);
    if (n <= (cuts[i - 1] ?? 0) || n >= (cuts[i + 1] ?? source.frame_count)) return;
    draft.edit(cuts.map((p) => p === cut ? n : p), cut);
    preview.seek(n);
    setCut(n);
  }

  function undo(forward: boolean) {
    if (committing) return;
    const previous = draft.history(forward, cut);
    if (!previous) return;
    if (previous.select != null && previous.cuts.includes(previous.select)) inspect(previous.select);
    else seek(current);
  }

  async function save(freeze: boolean) {
    if (committing || conflict) return;
    if (freeze) {
      preview.pause();
      if (!await confirm({
        title: "确认并保存切点",
        message: "当前共有 " + segments.length + " 个镜头，其中 " + removed + " 个独立残片会在单镜试导出时剔除。带类型标签的整段原料保留完整音画。确认后可继续编辑草稿，或恢复到本次确认的切点。",
        confirmText: "确认切点",
        tone: "warning",
      })) return;
    }
    setCommit(freeze ? "cuts" : undefined);
    try {
      await draft.save(freeze);
      if (freeze) showToast("切点已确认", "success");
    } catch {
      // The persistent message below offers retry or conflict recovery.
    } finally {
      setCommit(undefined);
    }
  }

  async function leave() {
    preview.pause();
    if (dirty || saving) {
      const result = !conflict && await draft.save().catch(() => null);
      if (!result) {
        if (!await confirm({ title: "仍有未保存的切点", message: "离开将丢失本次未保存的修改。", confirmText: "仍然离开" })) return;
      }
    }
    navigate(state?.fromSources ? "/clip-lab/sources" : libraryPath, { replace: true, state });
  }

  function restore(values: number[]) {
    if (committing) return;
    draft.edit(values, cut);
    seek(current);
  }

  useEffect(() => {
    if (framework) return;
    function keydown(event: KeyboardEvent) {
      if (help || committing || event.defaultPrevented || event.altKey || document.querySelector('[aria-modal="true"],.theme-modal')) return;
      const el = event.target instanceof HTMLElement ? event.target : null;
      if (el?.isContentEditable || el?.matches("input:not(.clip-scrub,.clip-position),select,textarea")) return;
      const key = event.key.toLowerCase();
      if (document.fullscreenElement && ![" ", "arrowleft", "arrowright"].includes(key)) return;
      if (event.ctrlKey || event.metaKey) {
        if (key === "s") void save(false);
        else if (key === "z") undo(event.shiftKey);
        else return;
      } else if (key === "escape" && cut != null && !document.fullscreenElement) inspect(null);
      else if (key === " " && (!el?.closest("button,a") || el.closest(".clip-review"))) {
        if (!event.repeat) preview.toggle(cut);
      }
      else if (key === "arrowleft" || key === "arrowright") {
        const n = current + (key === "arrowleft" ? -1 : 1);
        if (cut != null) move(n);
        else seek(n);
      }
      else if (key === "arrowup" || key === "arrowdown") visit(key === "arrowdown");
      else if (key === "s") add();
      else if (key === "delete") remove(current);
      else return;
      event.preventDefault();
    }
    window.addEventListener("keydown", keydown);
    return () => window.removeEventListener("keydown", keydown);
  });

  if (framework) return <FrameworkReview source={saved} close={() => setFramework(false)} reload={reload} />;

  return (
    <section className="clip-review">
      <header data-tour="clip-review-header" className="hm-titlebar flex flex-wrap gap-3 items-center">
        <button type="button" className="clip-icon theme-btn-secondary" aria-label={backLabel} title={backLabel} onClick={() => void leave()}>
          <ArrowLeft size={17} />
        </button>
        <div className="flex-1 min-w-0 basis-48 max-sm:basis-[75%]">
          <WorkspaceTitle>切点校对</WorkspaceTitle>
          <h2 className="text-lg sm:text-xl font-bold text-[var(--text-main)] truncate leading-snug tracking-tight" title={source.original_name}>
            {source.original_name}
          </h2>
          <div className="flex items-center gap-2 flex-wrap mt-1">
            <BrandSpuBadges brand={source.brand_name} spu={source.spu_name} size="xs" />
            <span className="theme-text-muted text-xs tabular-nums" title={[source.brand_name, source.spu_name, source.original_name,
              source.width + " × " + source.height, Number(source.fps.toFixed(2)) + " fps"].join(" ")}>
              {source.width + " × " + source.height} · {Number(source.fps.toFixed(2))} fps
            </span>
          </div>
        </div>
        <div className="flex gap-2 flex-wrap items-center ml-auto">
          {!confirmed && <button type="button" className="clip-save-state" disabled={!!conflict || saving || committing}
            onClick={() => void save(false)} title={"保存草稿（Ctrl+S） " + source.engine + " v" + saved.version}>
            {saving ? <LoaderCircle size={14} className="animate-spin" /> : draft.justSaved ? <Check size={14} /> : <PencilLine size={14} />}
            <span aria-live="polite">{problem ? "未保存" : saving ? "保存中" : draft.justSaved ? "草稿已保存" : "保存草稿"}</span>
          </button>}
          {saved.framework_enabled && <button type="button" className="clip-button theme-btn-secondary"
            disabled={saving || dirty || committing || !!conflict}
            title="使用已保存切点校对框架"
            onClick={() => { preview.pause(); setFramework(true); }}>框架校对</button>}
          {cut == null && <GroupLabels state={recommendations} preview={preview} source={saved} />}
          <button type="button" className="clip-icon" title="快捷键" aria-label="快捷键" onClick={() => { preview.pause(); setHelp(true); }}>
            <Keyboard size={17} />
          </button>
          {can(PERMS.CLIP_LAB_EXPORT) && <ExportAction source={saved} count={segments.length - removed}
            disabled={saving || dirty || committing || conflict} pause={preview.pause} />}
          {confirmed ? <span className="clip-button badge-emerald"><CheckCircle2 size={16} />已确认</span> :
            <button type="button" className="clip-button theme-btn-primary" onClick={() => void save(true)}
              disabled={committing || conflict} title="保存并确认当前切点">
              {commit === "cuts" ? <Waiting>确认中</Waiting> : <><Save size={16} />确认切点</>}
            </button>}
        </div>
      </header>
      {batch.length > 0 && <div className="clip-alert badge-amber flex-wrap" role="status">
        <span>待整批入库 已确认 {batch.length - pending.length} / {batch.length} 条</span>
        {pending.length === 0
          ? <button type="button" className="clip-link" disabled={committing || conflict}
              onClick={() => void releaseBatch()}>{commit === "batch" ? <Waiting>提交中</Waiting> : "整批入库"}</button>
          : confirmed && !conflict
            ? <Link className="clip-link" replace state={state} to={"/clip-lab/review/" + pending[0].source_id}>校对下一条 →</Link>
            : <span>全部视频确认后，点击「整批入库」即可入库</span>}
      </div>}
      {problem && (
        <div role="alert" className="clip-alert badge-rose">
          <span>{problem}</span>
          <button type="button" className="clip-link" onClick={conflict ? reload : () => void save(false)}>
            {conflict ? "重新载入" : "重试保存"}
          </button>
        </div>
      )}
      <ReviewDeck source={saved} unsaved={saving || dirty || committing || conflict}
        segments={segments} preview={preview} cut={cut} recommendations={recommendations}
        onInspect={inspect} moveCut={move} deleteCut={remove} />
      <ReviewTimeline source={source} segments={segments} frame={preview.frame} cut={cut}
        onSeek={seek} onInspect={inspect} onAdd={add}
        recommendations={recommendations}>
        <div className="flex gap-1 items-center">
          <button className="clip-icon" title="上一切点（↑）" aria-label="检查上一切点" type="button"
            disabled={!cuts.some((n) => n < current)} onClick={() => visit(false)}><ChevronLeft size={17} /></button>
          <button className="clip-icon" title="下一切点（↓）" aria-label="检查下一切点" type="button"
            disabled={!cuts.some((n) => n > current)} onClick={() => visit(true)}><ChevronRight size={17} /></button>
        </div>
        {removed > 0 && <span className="clip-badge badge-amber" title="试导出按单镜剔除 1～3 帧残片，带类型标签的整段原料入库时保留完整音画">
          单镜试导出剔除 {removed} 段残片
        </span>}
        <div className="clip-toolbar">
          {cut == null && onBoundary && <button type="button" className="clip-link" onClick={() => remove(current)}>
            <Trash2 size={14} />删除切点
          </button>}
          <button type="button" className="clip-icon" disabled={!draft.canUndo} onClick={() => undo(false)} title="撤销（Ctrl+Z）" aria-label="撤销">
            <Undo2 size={16} />
          </button>
          <button type="button" className="clip-icon" disabled={!draft.canRedo} onClick={() => undo(true)} title="重做（Ctrl+Shift+Z）" aria-label="重做">
            <Redo2 size={16} />
          </button>
          {saved.confirmed_cuts != null && !sameCuts(cuts, saved.confirmed_cuts) && <button type="button" className="clip-link"
            onClick={() => restore(saved.confirmed_cuts!)}><RotateCcw size={14} />恢复已确认的切点</button>}
          {!sameCuts(cuts, source.original_cuts) && <button type="button" className="clip-link"
            title="恢复首次自动识别的切点，可撤销" onClick={() => restore(source.original_cuts)}><RotateCcw size={14} />恢复默认</button>}
        </div>
      </ReviewTimeline>
      {help && <ShortcutHelp close={() => setHelp(false)} />}
    </section>
  );
}

export function ClipReviewPage() {
  const { state, search, pathname } = useLocation();
  const navigate = useNavigate();
  const { sourceId } = useParams();
  const [source, setSource] = useState<ClipDetail>();
  const [error, setError] = useState("");
  const [generation, setGeneration] = useState(0);
  const reload = () => setGeneration((old) => old + 1);
  useEffect(() => {
    let active = true;
    setSource(undefined);
    setError("");
    const id = Number(sourceId);
    if (!Number.isSafeInteger(id) || id <= 0) {
      setError("无效的视频编号");
      return;
    }
    clipApi.detail(id)
      .then((result) => {
        if (!active) return;
        if (!result.can_review) {
          setError("当前账号无法校对此视频。");
        } else if (result.status !== "ready") {
          setError(result.error || "视频仍在分析中，请稍后重试");
        } else if (!result.frame_count || result.frame_times_ms.length !== result.frame_count || !result.duration_ms) {
          setError("镜头信息读取失败，请重新分析视频");
        } else setSource(result);
      })
      .catch((err: Error) => { if (active) setError(err.message || "视频读取失败"); });
    return () => { active = false; };
  }, [sourceId, generation]);
  if (!source || source.id !== Number(sourceId)) {
    return <GlassCard className="p-10 text-sm flex flex-col gap-4 items-center">
      {error ? <>
        <p role="alert">{error}</p>
        <div className="flex items-center gap-3">
          <Link className="theme-btn-secondary rounded-xl px-4 py-2" replace state={state} to={libraryPath}>{state?.fromSources ? "返回原片库" : state?.importHistory ? "返回入库记录" : "返回原料库"}</Link>
          <button type="button" className="theme-btn-primary rounded-xl px-4 py-2 cursor-pointer" onClick={reload}>重新加载</button>
        </div>
      </> : <><LoaderCircle className="animate-spin" />正在加载视频和镜头信息…</>}
    </GlassCard>;
  }
  if (source.framework_enabled && new URLSearchParams(search).get("framework") === "1") {
    return <FrameworkReview key={source.id} source={source} reload={reload}
      home={() => navigate("/clip-lab/sources", { replace:true })}
      close={() => navigate(pathname, {replace:true, state:{...state,fromSources:true}})} />;
  }
  return <SourceFrames key={source.id} sourceId={source.id}>
    <ThumbnailSheets sourceId={source.id}>
      <Review source={source} reload={reload} />
    </ThumbnailSheets>
  </SourceFrames>;
}
