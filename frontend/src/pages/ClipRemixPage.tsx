import { WorkspaceTitle } from "@/components/Layout";
import { useEffect, useMemo, useRef, useState } from "react";
import { Link, useLocation, useNavigate, useParams, useSearchParams } from "react-router-dom";
import { ArrowLeft, CircleHelp, Clapperboard, Download, Minus, Plus, RefreshCw } from "lucide-react";
import { Waiting } from "@/components/clip-lab/ClipProgress";
import { ScriptJobStatus, useScriptJob } from "@/components/clip-lab/ScriptJob";
import { isSpoken } from "@/components/clip-lab/shotScript";
import { useConfirm } from "@/components/ConfirmDialog";
import { Modal } from "@/components/Modal";
import { clock, RemixPlayer } from "@/components/clip-lab/RemixPlayer";
import { cueShot, remixClock } from "@/lib/remixClock";
import { useRemixSpeech } from "@/components/clip-lab/RemixSpeech";
import { ShotManager } from "@/components/clip-lab/ShotManager";
import { useAuth } from "@/lib/auth";
import { PERMS } from "@/lib/permissions";
import { remix, type Position, type RecentMovie, type RemixJob } from "@/lib/clipRemix";
import { percent, remixHint, seconds, selection, studio, type Output, type Pins, type Snapshot } from "@/lib/clipStudio";
import { previewFrames, previewPins, type PinEdit } from "@/lib/shotPins";

const secondary = "theme-btn-secondary inline-flex items-center justify-center gap-2 px-3 h-9 rounded-xl text-sm disabled:opacity-50";
const primary = "theme-btn-primary inline-flex items-center justify-center gap-2 px-4 h-10 rounded-xl font-medium text-sm disabled:opacity-50";
const path = (source: number) => "/clip-lab/remix/" + source;
const message = (e: unknown) => e instanceof Error ? remixHint(e.message) : "请求失败，请重试";

interface PinBatch {
  saved: Pick<Pins, "version" | "pins">;
  edits: PinEdit[];
  plan?: AbortController;
}

// A non-passive listener on the range keeps wheel changes from scrolling the page.
function bindRepeatWheel(input: HTMLInputElement | null) {
  if (!input) return;
  const wheel = (event: WheelEvent) => {
    if (input.disabled || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey ||
        Math.abs(event.deltaY) <= Math.abs(event.deltaX)) return;
    event.preventDefault();
    const before = input.value;
    if (event.deltaY < 0) input.stepUp();
    else input.stepDown();
    if (input.value !== before) input.dispatchEvent(new Event("input", { bubbles: true }));
  };
  input.addEventListener("wheel", wheel, { passive: false });
  return () => input.removeEventListener("wheel", wheel);
}

export function ClipRemixPage() {
  const { sourceId, jobId } = useParams();
  const [params] = useSearchParams();
  const parent = Number(params.get("parent")) || undefined;
  return <Workspace key={[sourceId, jobId, parent].join("/")} source={Number(sourceId)}
    id={Number(jobId) || undefined} parent={parent} />;
}

function Workspace({ source, id, parent }: { source: number; id?: number; parent?: number }) {
  const { can } = useAuth();
  const confirm = useConfirm();
  const navigate = useNavigate();
  const { state } = useLocation();
  const fromOutputs = state?.outputs;
  const backToOutputs = !!(fromOutputs || id || parent);
  const backLabel = backToOutputs ? "返回裂变成片" : "返回原片库";
  const back = backToOutputs
    ? { pathname: "/clip-lab/outputs", search: fromOutputs?.search || "" }
    : "/clip-lab/sources";
  const allowed = can(PERMS.CLIP_LAB_EXPORT);
  const [pins, setPins] = useState<Pins>();
  const [pendingPins, setPendingPins] = useState<Set<string>>();
  const pinBatch = useRef<PinBatch | null>(null);
  const [data, setData] = useState<Snapshot>();
  const [scriptEnabled, setScriptEnabled] = useState(false);
  const [job, setJob] = useState<RemixJob>();
  const [record, setRecord] = useState<Output>();
  const [previous, setPrevious] = useState<number>();
  const [recent, setRecent] = useState<RecentMovie[]>([]);
  const [playingKey, setPlayingKey] = useState<string>();
  const [shotPath, setShotPath] = useState<string[]>([]);
  const [jump, setJump] = useState<{ row: Position; play?: string }>();
  const [focus, setFocus] = useState<Position>();
  const [working, setBusy] = useState(true);
  const [submitting, setSubmitting] = useState(false);
  const busy = working || submitting;
  const editor = useRemixSpeech(source, parent, data, setData, busy);
  const editable = allowed && !id;
  const edited = !!Object.keys(data?.speech?.edits ?? {}).length;
  const voiceErrors = !!Object.keys(data?.speech?.errors ?? {}).length;
  const locked = editor.locked;
  const matching = working || editor.matching;
  const [error, setError] = useState("");
  const [amount, setAmount] = useState("1");
  const [limits, setLimits] = useState(false);
  const [level, setLevel] = useState<number>();
  const [retry, setRetry] = useState(0);
  const sequence = useRef(0);
  const delay = useRef<number | undefined>(undefined);
  const plan = job?.plan || data?.plan;
  // An original can be opened as soon as the cuts are ready. Do not follow
  // live transcription for historical comparisons or frozen iterations.
  const treeHasSpeech = (nodes: Snapshot["tree"]): boolean =>
    nodes.some(node => !!node.speech || treeHasSpeech(node.children));
  const needsScript = useMemo(() => scriptEnabled && !id && !parent && !!data &&
    (data.provisional || data.groups_pending || !(data.speech
    ? Object.keys(data.speech.cues).length > 0
    : treeHasSpeech(data.tree))), [scriptEnabled, id, parent, data]);
  const scriptJob = useScriptJob(source, needsScript);
  const script = needsScript ? scriptJob.data : undefined;
  const [receivedScript, setReceivedScript] = useState<string>();
  const hasLines = !!script?.lines.length;
  const phase = script?.status;
  const scriptStage = script && [source, script.job_id, phase, !!script.groups_pending, hasLines].join("/");
  const replacements = plan?.positions.filter(row => row.replacement) ?? [];
  const selectedFrames = replacements.map(row => row.start_frame);
  const ready = job?.status === "ready";
  const parentName = parent && !id ? recent.find(movie => movie.id === parent)?.filename : undefined;
  const displayName = record?.filename || (parentName && "上版 " + parentName) || plan?.original_name;
  const count = Number(amount);
  const reload = () => setRetry(v => v+1);

  useEffect(() => {
    const ctrl = new AbortController();
    const seq = ++sequence.current;
    let timer = 0;
    setBusy(true);
    setError("");
    setData(undefined);
    setLevel(undefined);
    remix.recent(source, ctrl.signal).then(setRecent).catch(() => {});
    async function load() {
      try {
        const task = id ? await remix.status(id, ctrl.signal) : undefined;
        if (seq !== sequence.current) return;
        if (task && task.plan.source_id !== source) throw new Error("该成片与原片不符");
        setJob(task);
        if (task) {
          setJump({ row: task.plan.positions[0] });
          if (task.status === "processing" || task.status === "queued") {
            timer = window.setTimeout(load, 1800);
            return;
          }
          if (task.status !== "ready") throw new Error(task.error || "任务已取消");
          const current = (await studio.outputs({ mine: false, job_id: id })).items[0];
          if (seq !== sequence.current) return;
          setRecord(current);
        }
        const next = await studio.plan(source, { parent, editor: editable }, id, ctrl.signal);
        if (seq !== sequence.current) return;
        setPins(next);
        setData(next);
        // A comparison already has its timeline from the job. Matching may
        // finish after the user has navigated to another shot.
        if (!task && parent) setJump({ row: next.plan.positions[0] });
      } catch (e) {
        if (seq !== sequence.current) return;
        setError(message(e));
        // A successful plan already includes pins. On failure, fetch them for recovery.
        if (!id) studio.pins(source).then(state => {
          if (seq === sequence.current) setPins(state);
        }).catch(() => {});
      } finally {
        if (seq === sequence.current) setBusy(false);
      }
    }
    load();
    return () => {
      ++sequence.current;
      ctrl.abort();
      pinBatch.current?.plan?.abort();
      pinBatch.current = null;
      clearTimeout(timer);
      clearTimeout(delay.current);
    };
  }, [source, id, parent, retry]);

  async function refresh(body: object) {
    const seq = ++sequence.current;
    setBusy(true);
    setError("");
    try {
      const next = await studio.plan(source, { parent, editor: editable, ...body }, id);
      if (seq !== sequence.current) return;
      setData(next);
    } catch (e) {
      if (seq === sequence.current) setError(message(e));
    }
    finally { if (seq === sequence.current) { setLevel(undefined); setBusy(false); } }
  }

  useEffect(() => {
    if (!data || locked || !scriptStage || scriptStage === receivedScript) return;
    if (phase !== "ready" && !(phase === "processing" && hasLines && !data.provisional)) return;
    if (!hasLines && !data.groups_pending && !data.provisional) return;
    // Keep the player interactive. Edits, navigation and manual rematches cancel this read.
    const ctrl = new AbortController();
    const selected = selection(data.plan);
    const body = data.reuse ? { reuse: data.reuse } : data.plan.replaced
      ? { prefer: selected, target: data.repeat } : { selection: selected };
    studio.plan(source, { parent, editor: editable, ...body }, id, ctrl.signal).then(next => {
      if (ctrl.signal.aborted) return;
      setReceivedScript(scriptStage);
      setData(next);
    }).catch(e => {
      if (ctrl.signal.aborted) return;
      setReceivedScript(scriptStage);
      setError(message(e));
    });
    return () => ctrl.abort();
  }, [scriptStage, phase, hasLines, data, locked, receivedScript, source, parent, editable, id]);

  async function savePin(edit: PinEdit, version: number, seq: number) {
    const request = { ...edit, job: id, version, confirm: !edit.key };
    try {
      return await studio.pin(source, request);
    } catch (e) {
      if (seq !== sequence.current) return;
      if (!message(e).includes("确认覆盖")) throw e;
      const overwrite = await confirm({
        title: "覆盖已固定的镜头？", message: message(e), tone: "warning", confirmText: "确认覆盖",
      });
      if (overwrite && seq === sequence.current) return studio.pin(source, { ...request, confirm: true });
    }
  }

  async function pin(key?: string, remove = false) {
    if (!pins || (busy && !pinBatch.current)) return;
    if (!key && !await confirm({
      title: "解除这条原片的全部固定？",
      message: "所有批次和迭代将使用新的固定状态。",
      tone: "warning", confirmText: "解除全部固定",
    })) return;
    const batch: PinBatch = pinBatch.current ?? { saved: data ?? pins, edits: [] };
    batch.edits.push({ key, remove });
    setPendingPins(previewPins(batch.saved.pins, batch.edits));
    if (pinBatch.current) {
      // Only the read can be interrupted. Writes must use the preceding saved version.
      pinBatch.current.plan?.abort();
      return;
    }
    pinBatch.current = batch;
    const seq = ++sequence.current;
    setBusy(true);
    setError("");
    setFocus(undefined);
    try {
      while (batch.edits.length) {
        try {
          const saved = await savePin(batch.edits[0], batch.saved.version, seq);
          if (saved) batch.saved = saved;
          batch.edits.shift();
        } catch (e) {
          if (seq !== sequence.current) return;
          // The remaining edits depend on a version that was never confirmed.
          batch.edits.length = 0;
          setError(message(e));
        }
        if (seq !== sequence.current) return;
        const keys = previewPins(batch.saved.pins, batch.edits);
        setPendingPins(prev => prev && prev.size === keys.size && [...keys].every(k => prev.has(k)) ? prev : keys);
        if (batch.edits.length) continue;
        setPins({ ...pins, version: batch.saved.version, pins: batch.saved.pins });
        if (!data) {
          if (batch.saved.version !== pins.version) reload();
          return;
        }
        if (batch.saved.version === data.version) return;
        const ctrl = new AbortController();
        batch.plan = ctrl;
        try {
          const next = await studio.plan(source, { parent, editor: editable }, id, ctrl.signal);
          if (!ctrl.signal.aborted && seq === sequence.current) setData(next);
        } catch (e) {
          if (!ctrl.signal.aborted) throw e;
        }
      }
    } catch (e) {
      if (seq !== sequence.current) return;
      // Never generate from an old plan after a successful save and a failed replan.
      if (batch.saved.version !== data?.version) setData(undefined);
      setError(message(e));
    } finally {
      if (seq === sequence.current) {
        pinBatch.current = null;
        setPendingPins(undefined);
        setBusy(false);
      }
    }
  }

  const levels = data?.capacity.slice() || [];
  const repeat = record && data ? record.repeat*data.total : data?.repeat || 0;
  const pinnedOnly = data ? Object.fromEntries(Object.entries(selection(data.plan)).filter(([k]) =>
    data.pinned.includes(Number(k.split("/")[0])) && !data.siblings.includes(k))) : {};
  const retaining = !!data && Object.keys(selection(data.plan)).every(k => k in pinnedOnly);
  if (data && !Object.keys(pinnedOnly).length && !levels.some(([n]) => n === data.total)) levels.push([data.total, 0]);
  if (data && !levels.some(([n]) => n === repeat)) levels.push([repeat, 0]);
  levels.sort((a, b) => a[0]-b[0]);
  const index = level ?? Math.max(0, levels.findIndex(([n]) => n === repeat));
  const [value, capacity] = levels[index] || [0, 0];
  const canGenerate = !!data && !voiceErrors && (!!plan?.replaced || edited) && !data.taken && capacity > 0 && Number.isSafeInteger(count) && count > 0;
  function slide(i: number) {
    if (!data) return;
    clearTimeout(delay.current);
    ++sequence.current;
    setLevel(i);
    setBusy(true);
    const [target, usable] = levels[i];
    delay.current = window.setTimeout(() => refresh(usable ? { target } : { selection: pinnedOnly }), 140);
  }
  async function generate(n = count) {
    if (!data || !canGenerate || locked || n > capacity) return;
    const checks = Object.entries(data.speech?.checks ?? {});
    if (checks.length && !await confirm({
      title: "请核对口播与画面",
      message: checks.map(([key, why]) =>
        "第 "+(cueShot(data.tree, key) ?? data.speech!.edits[key].shot)+" 镜「"+data.speech!.edits[key].text+"」"+why
      ).join("\n"),
      tone: "warning", confirmText: "已核对，继续生成",
    })) return;
    editor.stop();
    if (data.conflict && !await confirm({
      title: "按当前固定镜头生成？",
      message: "上版有画面与当前固定不同，将用当前固定的镜头覆盖这些位置。",
      tone: "warning", confirmText: "覆盖并生成",
    })) return;
    setSubmitting(true);
    setError("");
    try {
      const interval: [number, number] | undefined = !data.reuse && levels.length ? [levels[0][0], value] : undefined;
      const res = await studio.generate(source, { trial: false, parent, count: n, version: data.version,
        editor: editable, reuse: data.reuse, draft_version: data.speech?.version, confirm_speech: !!checks.length,
        token: data.plan.token, confirm_pins: data.conflict, selection: selection(data.plan), interval });
      navigate("/clip-lab/outputs?batch=" + res.batch, { state: { submittedBatch: res.batch } });
    } catch (e) { setError(message(e)); }
    finally { setSubmitting(false); }
  }
  return <div className="space-y-2.5 theme-text-main">
    <header data-tour="clip-remix-header" className="hm-titlebar !pt-2.5 !mb-0 flex flex-wrap items-center gap-2.5">
      <Link className={secondary + " w-9 !px-0"} to={back} state={state} replace aria-label={backLabel} title={backLabel}><ArrowLeft size={17} /></Link>
      <div className="min-w-0 flex-1 basis-48 max-sm:basis-[75%]">
        <WorkspaceTitle>{id ? "成片对照" : parent ? "迭代成片" : "智能裂变"}</WorkspaceTitle>
        <div className="flex items-center gap-2 min-w-0">
          <h2 className="text-lg sm:text-xl font-bold text-[var(--text-main)] truncate leading-snug tracking-tight" title={displayName}>
            {displayName}
          </h2>
          {plan && ready && (
            <span className="shrink-0 rounded-full border border-[var(--border-subtle)] bg-[var(--surface-inset)] px-2 py-0.5 text-xs font-medium theme-text-muted tabular-nums">
              成片 {clock(remixClock(plan).duration)}
            </span>
          )}
        </div>
      </div>
      <Link className={secondary} to="/clip-lab/outputs"><Clapperboard size={15} />裂变成片</Link>
      {recent.length > 0 && <select className="theme-select max-w-[min(80vw,18rem)] text-sm rounded-xl px-2 h-9" value={id || 0}
        aria-label="最近生成" onChange={e => navigate(path(source) + (e.target.value === "0" ? "" : "/" + e.target.value), { state })}>
        <option value={0}>{id ? "回到原片" : "最近生成"}</option>
        {id && !recent.some(movie => movie.id === id) && <option value={id}>{record?.filename || "当前成片"}</option>}
        {recent.map(movie => <option key={movie.id} value={movie.id}>
          {movie.filename || movie.description + " " + movie.created}
        </option>)}
      </select>}
      {!id && <button className={secondary} disabled={locked} onClick={reload} title="重新匹配" aria-label="重新匹配"><RefreshCw size={15} /><span className="max-sm:hidden">重新匹配</span></button>}
      {ready && allowed && id && <>
        {!!record && <Link className={secondary} to={path(source)+"?parent="+id} state={state}>继续迭代</Link>}
        <button className={primary} onClick={() => remix.download(id).catch(e => setError(message(e)))}><Download size={16} />下载成片</button>
      </>}
    </header>
    {error && <div className="badge-amber rounded-xl p-3 text-sm flex items-center flex-wrap gap-3">{error}
      {id || parent ? <Link className={secondary} to={path(source)} state={state}>回到原片</Link> :
        <button className={secondary} disabled={locked} onClick={reload}>重新匹配</button>}
      {!id && !data && pins?.pins.map(p => <button key={p.key} className={secondary} disabled={busy} onClick={() => pin(p.key, true)}>解除固定 {p.name} {p.key}</button>)}
    </div>}
    {!error && !data && (busy || job?.status === "queued" || job?.status === "processing") &&
      <p className="theme-text-muted text-sm"><Waiting>
        {!id ? "正在匹配可替换的画面" : job?.status === "queued" ? "正在准备生成成片"
          : job?.status === "processing" ? "正在生成成片" : "正在加载对照画面"}
      </Waiting></p>}
    {data && plan && <section data-tour="clip-remix-controls" className="glass-panel rounded-2xl px-3.5 py-2 space-y-1.5">
      <div className="flex flex-wrap gap-x-3 xl:gap-x-5 gap-y-3 items-center">
        {id && !record ? <span className="text-sm theme-text-muted">历史试片</span> :
          <div className="flex items-center gap-2 text-sm">
            <span className="theme-text-muted">{id ? "画面重复度" : "画面重复度上限"}</span>
            <strong className="tabular-nums text-xl" title={seconds(value/data.scale)}>{id ? percent(value/data.total) : "≤ " + percent(value/data.total)}</strong>
            {!id && <button className="theme-text-muted p-1" aria-label="查看重复度限制" title="查看重复度限制" onClick={() => setLimits(true)}>
              <CircleHelp size={16} />
            </button>}
          </div>}
        {!id && <div className="flex-1 basis-48 lg:basis-32">
          <input ref={bindRepeatWheel} type="range" min="0" max={Math.max(0, levels.length-1)} value={index} aria-label="画面重复度上限"
            title="滚轮向上调高重复度上限，向下调低" aria-valuetext={"≤ " + percent(value/data.total)}
            className="block h-5 w-full accent-[var(--accent-1)] enabled:cursor-pointer"
            disabled={!!data.reuse || !data.capacity.length || levels.length < 2 || (locked && level === undefined)}
            onChange={e => slide(e.target.valueAsNumber)} />
          <div className="text-xs theme-text-muted flex justify-between mt-1">
            <span>最低 {percent(levels[0][0]/data.total)}</span>
            {data.reuse && <button className="theme-text-accent" disabled={locked} onClick={() => refresh({})}>重新选画面</button>}
            {!data.reuse && parent && editable && <button disabled={locked} onClick={() => {
              setAmount("1"); void refresh({ reuse: "parent" });
            }} className="theme-text-accent">沿用上版画面</button>}
            {data.reuse === "parent" && <span>已沿用上版画面</span>}
            <button disabled={locked || retaining || data.reuse === "original"} onClick={() => {
              setAmount("1"); void refresh(editable && !Object.keys(pinnedOnly).length ? { reuse: "original" } : { selection: pinnedOnly });
            }}
              className="hover:underline disabled:no-underline">{Object.keys(pinnedOnly).length ? "保留其余原画面" : "全部保留"}</button>
          </div>
        </div>}
        {!id && allowed && <span className="inline-grid min-w-36 text-xs theme-text-muted">
          <span
            className={"col-start-1 row-start-1 self-center" + (matching ? " invisible" : "")}
            title="成片间可替换画面两两重合 ≤ 40%（含本原片历史未删除成片）"
          >
            最多可生成 {capacity.toLocaleString()} 条
          </span>
          {matching && <span className="col-start-1 row-start-1 justify-self-center text-sm theme-text-accent [&_svg]:size-[18px]"><Waiting>正在匹配画面</Waiting></span>}
        </span>}
        {record?.parent_available && <button className={secondary} onClick={() => setPrevious(previous ? undefined : record.parent || undefined)}>
          {previous ? "对照最初原片" : "对照上版"}</button>}
        {!id && allowed && <div className="flex items-center gap-2 ml-auto">
          <div className="flex items-center h-10 border border-[var(--border-strong)] rounded-xl">
            <button aria-label="减少数量" className="p-2" onClick={() => setAmount(String(Math.max(1,count-1)))}><Minus size={14} /></button>
            <input aria-label="生成数量" className="text-center w-12 text-sm bg-transparent" inputMode="numeric"
              value={amount} onChange={e => { if (/^\d*$/.test(e.target.value)) setAmount(e.target.value); }}
              onBlur={() => { if (!Number.isSafeInteger(count) || count < 1) setAmount("1"); }} />
            <button aria-label="增加数量" className="p-2" onClick={() => setAmount(String(count+1))}><Plus size={14} /></button>
          </div>
          <button className={primary} disabled={locked || !canGenerate || count > capacity} onClick={() => generate()}>
            {submitting ? <Waiting>提交中</Waiting> : "生成 "+(amount || 1)+" 条"}</button>
        </div>}
      </div>
      {!id && (data.excess || data.conflict) &&
        <div className="flex flex-wrap gap-x-4 gap-y-1 text-xs theme-text-muted items-center">
          {data.excess && <span>原片中已重复出现的画面将保留，不再额外使用。</span>}
          {data.conflict && <span>部分固定镜头与上版不同，生成前请确认</span>}
        </div>}
      {limits && <Modal open title="重复度限制" onClose={() => setLimits(false)}>
        <div className="space-y-3 text-sm">
          <p>当前重复 {seconds(value/data.scale)} 原片 {seconds(data.total/data.scale)} 每条约 {(data.estimate/1048576).toFixed(0)} MB</p>
          <p>整段推荐、一镜到底、街头采访和福利促销按素材原时长播放，保留原声与字幕。重复度以最初原片时长为分母。</p>
          <p>批内成片及同原片历史未删除成片之间，可替换画面两两重合度均控制在 ≤ 40%。</p>
          <p>用户自定义替换的槽位计为已替换（0% 重复），并豁免批内与历史 40% 重合度门禁。</p>
          <p className="theme-text-muted">最低重复度 {percent(levels[0][0]/data.total)}，受以下条件限制</p>
          {Object.entries(data.limits).map(([reason, ticks]) => <p key={reason} className="flex justify-between gap-2">
            <span>{remixHint(reason)}</span><span className="shrink-0 tabular-nums">{seconds(ticks/data.scale)}</span>
          </p>)}
        </div>
      </Modal>}
      {!id && !matching && (!data.capacity.length || !canGenerate || count > capacity) && <p className="text-xs badge-amber p-2 rounded-lg">
        {voiceErrors ? "请先检查镜头列表中需要调整的口播内容。" :
          data.reuse && !edited ? "已保留画面，修改口播后即可生成。" :
          data.reuse && data.taken ? "相同画面和口播的成片已提交，请修改口播内容。" :
          !data.capacity.length ? (editable ? "没有新画面组合，仍可修改口播并保留原画面。" : "暂无新组合，请调整固定镜头或补充原料。") :
          data.taken ? "当前重复度上限下可用组合与历史已生成成片重合度超过 40%，请调高重复度上限、删除不用的旧成片或补充原料。" : !plan.replaced ? "当前没有替换画面，请降低重复度上限或解除部分镜头固定。" :
          "当前重复度上限最多可生成 "+capacity+" 条不雷同成片（成片间可替换画面重合 ≤ 40%），请减少数量、调高重复度上限或补充原料。"}
      </p>}
    </section>}
    {(!id || ready) && <div className="grid gap-3 lg:grid-cols-[minmax(0,1fr)_minmax(370px,1fr)] lg:items-stretch">
      <RemixPlayer sourceId={source} onScriptEnabled={setScriptEnabled} plan={plan} tree={data?.tree} onShot={setShotPath}
        ready={ready ? id : parent} iteration={!!parent && !id} previous={previous} jump={jump} onPlayback={(key, playing) => {
        if (playing) editor.stop();
        setPlayingKey(key);
      }}
        pinned={id && !record ? [] : pendingPins && plan ? previewFrames(plan.positions, pendingPins) : data?.pinned}
        selection={new Set(selectedFrames)}
        choose={row => { setJump({ row }); setFocus({ ...row }); }} />
      {data && plan && <ShotManager sourceId={source} data={data} shotPath={shotPath} editor={editor} parent={parent} plan={plan} result={!!id} busy={locked} pendingPins={pendingPins} focus={focus} pin={pin}
        onCustomChange={() => void refresh({})}
        scriptStatus={needsScript && (script?.status !== "ready" ?
          <ScriptJobStatus job={scriptJob} canRetry={can(PERMS.CLIP_LAB_ANNOTATE)} hint="可先调整镜头，完成后自动显示" /> :
          !script.lines.some(isSpoken) ? <p className="clip-group-message">这条原片未识别到口播</p> :
          !error && (working || receivedScript !== scriptStage) &&
            <div className="clip-group-message"><Waiting>正在载入口播稿</Waiting></div>)}
        playingKey={playingKey} readOnly={!!id && !record} jump={(row, play) => setJump({ row, play })} />}
    </div>}
  </div>;
}
