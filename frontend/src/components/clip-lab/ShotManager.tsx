import { MediaImage } from "@/components/MediaImage";
import { useEffect, useLayoutEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { ChevronDown, ChevronRight, LoaderCircle, LockKeyhole, LockKeyholeOpen, Pause, PencilLine, Play, X } from "lucide-react";
import { SpeechStatus, type VoiceEditor } from "./RemixSpeech";
import { ShotThumbnail, ThumbnailSheets } from "./ShotThumbnail";
import { SourceFrames } from "./SourceFrame";
import { clock } from "./RemixPlayer";
import { UnifiedShotEditModal } from "./UnifiedShotEditModal";
import { useClipPlayback } from "./useClipPlayback";
import { cueTime } from "@/lib/remixClock";
import { shotReplacements } from "@/lib/shotReplacements";
import { SectionTag, typeTint } from "./RecommendationList";
import { seconds, studio, type CustomReplacement, type CustomReplaceLevel, type ShotNode, type Snapshot } from "@/lib/clipStudio";
import type { Plan, Position } from "@/lib/clipRemix";

interface Props {
  sourceId: number;
  editor: VoiceEditor;
  scriptStatus?: ReactNode;
  parent?: number;
  data: Snapshot;
  shotPath: string[];
  plan: Plan;
  result: boolean;
  busy: boolean;
  pendingPins?: Set<string>;
  focus?: Position;
  pin: (key?: string, remove?: boolean) => void;
  onCustomChange?: () => void;
  playingKey?: string;
  readOnly?: boolean;
  jump: (row: Position, play?: string) => void;
}

const icon = "rounded-lg w-7 h-8 grid place-items-center hover:bg-[var(--surface-hover)] shrink-0";
const marks = {
  full: "border-transparent bg-[var(--text-main)] text-[var(--bg-primary)]",
  partial: "border-dashed border-[var(--text-secondary)] text-[var(--text-main)]",
};
const markNames = { full: "全部替换", partial: "部分替换" };

function flatten(tree: ShotNode[]): ShotNode[] {
  return tree.flatMap(node => [node, ...flatten(node.children)]);
}

function shotLevel(n: ShotNode): CustomReplaceLevel {
  if (n.section && n.section !== "narration") return "framework";
  if (n.children.length > 0 || (n.last !== undefined && n.last > n.first)) return "group";
  return "shot";
}

function shotLabelText(n: ShotNode): string {
  return (n.key.includes("/") ? "素材 " : "") + "第 " + n.first + (n.last && n.last !== n.first ? "～"+n.last : "") + " 镜";
}

export function ShotManager({ sourceId, data, shotPath, editor, scriptStatus, parent, plan, busy, pendingPins, result, focus, pin, onCustomChange, jump, playingKey, readOnly }: Props) {
  const playback = useClipPlayback();
  const [modalTarget, setModalTarget] = useState<{ node: ShotNode; tab: "video" | "speech" } | null>(null);
  const [removingSlot, setRemovingSlot] = useState<string | null>(null);
  const [opened, setOpened] = useState<string[]>([]);
  const list = useRef<HTMLDivElement>(null);
  const currentRow = useRef<HTMLDivElement>(null);
  const editing = modalTarget?.node.key;
  const active = shotPath.find(key => !opened.includes(key) || key === editing) ?? shotPath.at(-1);
  const groups = useMemo(() => flatten(data.tree).filter(n => n.children.length), [data.tree]);
  const matches = useMemo(() => shotReplacements(data.tree, plan.positions), [data.tree, plan.positions]);
  const customMap = useMemo(() => {
    const map = new Map<string, CustomReplacement>();
    for (const item of data.custom_replacements ?? []) {
      map.set(item.slot_key, item);
    }
    return map;
  }, [data.custom_replacements]);
  const showReplacements = result && plan.replaced > 0;
  const pins = pendingPins ?? new Set(data.pins.map(p => p.key));
  const disablePins = busy && !pendingPins;
  const showingScriptStatus = !!scriptStatus;
  useEffect(() => {
    if (!focus) return;
    const parents = groups.filter(n => focus.start_ms >= n.start_ms && focus.start_ms < n.end_ms);
    setOpened(old => Array.from(new Set([...old, ...parents.map(n => n.key)])));
  }, [focus]);

  // Keep scrolling inside the shot pane. Scrolling the page would move the player on mobile.
  // Inserting the transcript changes the height of every preceding shot.
  useLayoutEffect(() => {
    const pane = list.current;
    const row = currentRow.current;
    if (!pane || !row) return;
    // A long group's editor may be many screens below its header. Keep the
    // clicked sentence and its caret in view when the seek selects that group.
    const cue = document.activeElement?.closest("[data-cue]");
    if (cue && row.parentElement?.contains(cue)) return;
    const bounds = pane.getBoundingClientRect();
    const rect = row.getBoundingClientRect();
    if (rect.top < bounds.top || rect.height > bounds.height) pane.scrollTop += rect.top - bounds.top;
    else if (rect.bottom > bounds.bottom) pane.scrollTop += rect.bottom - bounds.bottom;
  }, [active, focus, showingScriptStatus]);

  function seekCue(node: ShotNode, key: string) {
    const cue = editor.speech?.cues[key];
    if (!cue) return;
    const at = cueTime(node, cue);
    const row = plan.positions.find(r => r.start_ms <= at && at < r.end_ms);
    if (!row) return;
    editor.stop();
    jump({ ...row, start_ms: at });
  }

  function locateCue(key: string) {
    const rows = flatten(data.tree).filter(n => n.lines?.includes(key));
    const node = rows.find(n => !n.children.length) ?? rows[0];
    if (!node) return;
    seekCue(node, key);
    setOpened(old => Array.from(new Set([...old, ...groups.filter(g =>
      g.start_ms <= node.start_ms && node.end_ms <= g.end_ms).map(g => g.key)])));
    setModalTarget({ node, tab: "speech" });
  }

  async function removeCustomInline(slotKey: string) {
    if (removingSlot || busy) return;
    setRemovingSlot(slotKey);
    try {
      await studio.deleteCustomReplace(sourceId, slotKey, false);
      onCustomChange?.();
    } finally {
      setRemovingSlot(null);
    }
  }

  function display(n: ShotNode, depth = 0, inherited = false, inheritedCustomParent?: string): ReactNode {
    const direct = !readOnly && pins.has(n.key);
    const custom = !readOnly ? customMap.get(n.key) : undefined;
    const lockedByCustomParent = !!inheritedCustomParent;
    const locked = direct || inherited;
    const match = matches.get(n.key);
    if (!match) return null;
    const { row, sources } = match;
    const coverage = showReplacements ? match.coverage : undefined;
    const own = n.key === row.start_frame+"-"+row.end_frame;
    const playing = playingKey === n.key;
    const expand = opened.includes(n.key);
    const label = shotLabelText(n);
    const hasSpeech = !!n.lines?.length && !!editor.speech;
    const speechModified = !lockedByCustomParent && custom?.audio_mode !== "donor" &&
      !!n.lines?.some(k => editor.changes[k] || editor.speech?.edits[k]);
    const canEditCustom = !readOnly && !result && !n.slot;
    const canOpenModal = !lockedByCustomParent && (canEditCustom || hasSpeech);
    const children = expand ? n.children.map(c => display(
      c,
      depth + 1,
      locked || !!custom,
      inheritedCustomParent ?? (custom ? label : undefined),
    )).filter(Boolean) : [];
    const replacementHint = coverage && [
      "成片 " + markNames[coverage],
      ...sources.map(source => [
        source.original_name,
        "第 " + source.first_shot + (source.last_shot !== source.first_shot ? "～" + source.last_shot : "") + " 镜",
        source.whole ? seconds(source.duration_ms/1000) : source.speed.toFixed(2) + "×",
      ].join(" ")),
    ].join("\n");
    const customLockHint = lockedByCustomParent
      ? "已由上级「" + inheritedCustomParent + "」整体替换"
      : custom
        ? "已由自定义替换锁定，请先点击胶囊 × 移除"
        : "";
    const hint = customLockHint || (inherited ? "请先解除整个镜头组的固定" : direct ? "解除固定" : result ? "固定当前成片画面" : "固定原片画面");
    const locate = (play: boolean) => {
      editor.stop();
      jump({ ...row, start_ms: n.start_ms, end_ms: n.end_ms }, play ? n.key : undefined);
    };
    const current = active === n.key;
    const rowTint = lockedByCustomParent ? "opacity-55 bg-[var(--surface)]/40"
      : current ? (n.section ? "" : "bg-[var(--badge-crimson-bg)] ring-1 ring-inset ring-[var(--accent-1)]")
      : custom ? "bg-emerald-500/8 hover:bg-emerald-500/12"
      : inherited ? "bg-[var(--accent-1)]/5"
      : direct ? "bg-[var(--accent-1)]/10" : "hover:bg-[var(--surface)]";
    const lockMark = custom ? "shadow-[inset_3px_0_#10b981]"
      : lockedByCustomParent ? "shadow-[inset_2px_0_rgba(16,185,129,0.35)]"
      : n.section ? ""
      : inherited ? "shadow-[inset_2px_0_var(--badge-crimson-border)]"
      : direct ? "shadow-[inset_3px_0_var(--accent-1)]" : "";
    const lockButton = (custom || lockedByCustomParent || inherited)
      ? "border border-[var(--border-subtle)] text-[var(--text-muted)] opacity-50 cursor-not-allowed"
      : direct ? "bg-[var(--accent-1)] text-[var(--text-on-accent)] hover:brightness-110"
      : "theme-text-muted hover:bg-[var(--surface-hover)]";
    const editBtnStyle = lockedByCustomParent
      ? "theme-text-muted opacity-40 cursor-not-allowed"
      : custom && speechModified
        ? "bg-gradient-to-br from-emerald-500 to-rose-500 text-white shadow-sm hover:brightness-110"
        : custom
          ? "bg-emerald-500/20 text-emerald-400 border border-emerald-500/40 hover:bg-emerald-500/30"
          : speechModified
            ? "bg-rose-500/15 text-rose-400 border border-rose-500/35 hover:bg-rose-500/25"
            : "theme-text-muted hover:bg-[var(--surface-hover)]";
    const [start, end] = n.key.split("/")[0].split("-").map(Number);
    const customCoverUrl = custom && custom.has_cover && playback.base
      ? studio.customMediaUrl(playback.base, sourceId, n.key, "cover", false, custom.updated_at)
      : undefined;
    const isDonorCustom = custom?.audio_mode === "donor";
    const capsuleSpeed = custom && !isDonorCustom && custom.speed && Math.abs(custom.speed - 1) > 0.005
      ? " " + custom.speed.toFixed(2) + "×"
      : "";
    return <div key={n.key} id={"shot-" + n.key} data-tour={depth === 0 && n.key === data.tree[0]?.key ? "clip-remix-shot-row" : undefined} data-replacement={coverage} className="border-b last:border-0 border-[var(--border-subtle)]">
      <div ref={current ? currentRow : undefined}
        data-kind={n.section} data-current={current}
        className={`hm-shot-row ${rowTint} ${lockMark}`}
        style={{ paddingLeft: 10 + depth * 12, ...(n.section ? typeTint[n.section] : {}) }}>
        {n.children.length > 0 ? <button className={"hm-shot-fold " + icon} aria-label={(expand ? "收起" : "展开")+label}
          aria-expanded={expand} onClick={() => { setOpened(old => expand ? old.filter(k => k !== n.key) : [...old, n.key]); }}>
          {expand ? <ChevronDown size={15} /> : <ChevronRight size={15} />}</button>
          : <span className="hm-shot-fold" aria-hidden="true" />}
        <div className="hm-shot-content">
          {!n.slot && <span className="hm-shot-image relative shrink-0 rounded-lg overflow-hidden bg-black/30">
            {customCoverUrl
              ? <MediaImage fallback={<ShotThumbnail frame={start} start={start} end={start + 1} />} src={customCoverUrl} alt={custom!.original_name} className="w-full h-full object-cover object-[center_35%]" />
              : n.children.length || (n.last !== undefined && n.last > n.first)
                ? <ShotThumbnail frame={start} start={start} end={start + 1} />
                : <ShotThumbnail frame={start + Math.floor((end-start-1)/2)} start={start} end={end} timeline />}
            {custom && <>
              <span className="absolute left-0.5 top-0.5 rounded bg-emerald-500 px-1 py-px text-[9px] font-bold leading-tight text-slate-950">
                新
              </span>
              <span className="absolute inset-x-0 bottom-0 bg-black/70 text-center text-[9px] leading-tight py-0.5 text-emerald-300">
                {isDonorCustom ? "原声" : "原片声"}
              </span>
            </>}
          </span>}
          <div className="hm-shot-body">
            <button className="hm-shot-heading flex items-center gap-x-2 gap-y-1 text-xs theme-text-muted flex-wrap tabular-nums after:absolute after:inset-0"
              aria-current={current} title={replacementHint} onClick={() => locate(false)}>
              <span className={coverage ? ("rounded-md border px-1.5 py-0.5 font-semibold whitespace-nowrap " + marks[coverage]) : "font-semibold text-[var(--text-main)] whitespace-nowrap"}>
                {label}
                {coverage && <span className="sr-only">，成片{markNames[coverage]}</span>}
              </span>
              <span title={"从原片 " + clock(n.start_ms) + " 开始"}>{seconds(
                (custom && isDonorCustom ? custom.duration_ms
                  : result && own && (row.replacement?.whole || row.replacement?.custom_audio_mode === "donor")
                    ? row.replacement.duration_ms
                    : n.end_ms-n.start_ms)/1000)}</span>
              {n.section && <SectionTag kind={n.section} />}

            </button>
            {lockedByCustomParent && (
              <span className="block text-xs theme-text-muted mt-1">
                已由上级「{inheritedCustomParent}」整体替换（不可单独编辑）
              </span>
            )}
            {!lockedByCustomParent && (custom || speechModified) && (
              <span className="relative z-10 flex flex-wrap items-center gap-1.5 mt-1">
                {custom && (
                  <span className="inline-flex items-center gap-1 max-w-full rounded-full border border-emerald-500/40 bg-emerald-500/15 px-2 py-0.5 text-[11px] font-medium text-emerald-300">
                    <span className="truncate max-w-[200px]" title={custom.original_name}>
                      自定义 {custom.original_name} {isDonorCustom ? "素材原声" : "原片声"}{capsuleSpeed}
                    </span>
                    <button
                      type="button"
                      disabled={removingSlot === n.key || busy}
                      aria-label={"移除自定义替换 " + label}
                      title="移除自定义替换"
                      onClick={e => {
                        e.stopPropagation();
                        void removeCustomInline(n.key);
                      }}
                      className="shrink-0 rounded-full p-0.5 hover:bg-emerald-500/30 disabled:opacity-50"
                    >
                      {removingSlot === n.key ? <LoaderCircle size={11} className="animate-spin" /> : <X size={11} />}
                    </button>
                  </span>
                )}
                {speechModified && (
                  <span className="inline-flex items-center rounded-md border border-rose-500/35 bg-rose-500/15 px-1.5 py-0.5 text-[10px] font-semibold text-rose-300">
                    口播已改
                  </span>
                )}
              </span>
            )}
            {!lockedByCustomParent && !custom && n.speech && !(expand && children.length) && <span aria-label="口播稿" className="hm-speech">{n.lines?.length && editor.speech ? n.lines.map((k, i) => {
                const c = editor.speech!.cues[k], change = editor.changes[k];
                return <span key={k} data-cue={k} role="button" tabIndex={0} title={"定位到 " + clock(cueTime(n, c))}
                  className={"relative cursor-pointer hover:underline hover:text-[var(--accent-1)] " +
                    (change || editor.speech!.edits[k] ? "theme-text-accent font-medium" : "")}
                  onClick={() => seekCue(n, k)} onKeyDown={e => {
                    if (e.key === "Enter" || e.key === " ") {
                      e.preventDefault();
                      seekCue(n, k);
                    }
                  }}>
                  {i > 0 && !/[，。！？、,.!?]$/.test(editor.speech!.cues[n.lines![i-1]].text) &&
                    (n.separators?.[i] ?? "，")}
                  {change ? change.text ?? c.original : c.text}
                </span>;
              }) : n.speech}</span>}
          </div>
        </div>
        <div className="hm-shot-actions">
          {(canOpenModal || lockedByCustomParent) && <button
            type="button"
            disabled={!canOpenModal || busy}
            className={icon + " " + editBtnStyle}
            aria-label={"编辑" + label}
            title={lockedByCustomParent ? "已由上级整体替换，不可单独编辑" : custom ? "编辑替换画面 / 口播" : hasSpeech ? "替换画面 / 编辑口播" : "替换画面"}
            onClick={() => {
              editor.stop();
              setModalTarget({ node: n, tab: canEditCustom ? "video" : "speech" });
            }}>
            <PencilLine size={15} />
          </button>}
          <button className={icon + (playing ? " theme-btn-primary" : "")} onClick={() => locate(true)}
            aria-pressed={playing} aria-label={(playing ? "暂停" : "播放")+label} title={(playing ? "暂停" : "播放")+label}>
            {playing ? <Pause size={15} fill="currentColor" /> : <Play size={15} />}
          </button>
          {!readOnly && <button className={"rounded-lg size-7 grid place-items-center shrink-0 " + lockButton}
            title={hint} aria-label={hint+label} aria-pressed={locked || !!custom || lockedByCustomParent}
            disabled={inherited || !!custom || lockedByCustomParent || disablePins}
            onClick={() => pin(n.key, direct)}>
            {locked || custom || lockedByCustomParent ? <LockKeyhole size={16} /> : <LockKeyholeOpen size={16} />}
          </button>}
        </div>
      </div>
      {expand && children}
    </div>;
  }

  const tree = data.tree.map(n => display(n)).filter(Boolean);
  return <section data-tour="clip-remix-shots" className="glass-panel rounded-2xl overflow-hidden flex flex-col min-w-0">
    <header className="px-4 py-3 flex flex-wrap gap-x-3 gap-y-2 items-center text-xs border-b border-[var(--border-subtle)]">
      <h2 className="text-sm font-semibold">{result ? "成片镜头" : "本次方案"}
        {pendingPins && <LoaderCircle size={13} className="inline-block ml-1 animate-spin theme-text-muted" role="status" aria-label="正在同步固定状态" />}</h2>
      {showReplacements && <div className="inline-flex gap-2.5 theme-text-muted" title="按原片位置标记换入的素材，悬停镜号可查看来源">
        {(["full", "partial"] as const).map(kind =>
          <span key={kind} className="inline-flex items-center gap-1">
            <span aria-hidden className={"h-2.5 w-3.5 border rounded-[3px] " + marks[kind]} />{markNames[kind]}
          </span>)}
      </div>}
      <div className="flex items-center gap-3 ml-auto">
        {groups.length > 0 && <button className="theme-text-accent" onClick={() => { setOpened(opened.length ? [] : groups.map(n => n.key)); }}>
          {opened.length ? "全部收起" : "全部展开"}</button>}
        {!readOnly && pins.size > 0 && <button className="theme-text-muted disabled:opacity-40" title="解除全部固定"
          disabled={busy} onClick={() => pin(undefined, true)}>解除全部固定</button>}
      </div>
    </header>
    {scriptStatus}
    <SpeechStatus editor={editor} parent={parent} locate={locateCue} />
    <div ref={list} className="hm-shot-list overflow-auto max-h-[60vh] lg:[contain:size] lg:flex-1 lg:max-h-none">
      <SourceFrames sourceId={plan.source_id}>
        <ThumbnailSheets sourceId={plan.source_id}>
          {tree.length ? tree : <p className="p-6 text-sm theme-text-muted">暂无镜头</p>}
        </ThumbnailSheets>
      </SourceFrames>
    </div>
    {modalTarget && (
      <UnifiedShotEditModal
        open
        sourceId={sourceId}
        node={modalTarget.node}
        label={shotLabelText(modalTarget.node)}
        level={shotLevel(modalTarget.node)}
        slotMs={Math.max(1, modalTarget.node.end_ms - modalTarget.node.start_ms)}
        initialTab={modalTarget.tab}
        existing={customMap.get(modalTarget.node.key)}
        playbackBase={playback.base}
        editor={editor}
        hasSpeechTab={!!modalTarget.node.lines?.length && !!editor.speech}
        speechModified={!!modalTarget.node.lines?.some(k => editor.changes[k] || editor.speech?.edits[k])}
        seekCue={key => seekCue(modalTarget.node, key)}
        onClose={() => setModalTarget(null)}
        onSaved={() => onCustomChange?.()}
      />
    )}
  </section>;
}
