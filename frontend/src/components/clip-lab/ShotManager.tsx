import { useEffect, useLayoutEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { ChevronDown, ChevronRight, LoaderCircle, LockKeyhole, LockKeyholeOpen, Pause, PencilLine, Play } from "lucide-react";
import { SpeechRows, SpeechStatus, type VoiceEditor } from "./RemixSpeech";
import { ShotThumbnail, ThumbnailSheets } from "./ShotThumbnail";
import { SourceFrames } from "./SourceFrame";
import { clock } from "./RemixPlayer";
import { cueTime } from "@/lib/remixClock";
import { shotReplacements } from "@/lib/shotReplacements";
import { sectionNames, typeTint } from "./RecommendationList";
import { seconds, type ShotNode, type Snapshot } from "@/lib/clipStudio";
import type { Plan, Position } from "@/lib/clipRemix";

interface Props {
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

export function ShotManager({ data, shotPath, editor, scriptStatus, parent, plan, busy, pendingPins, result, focus, pin, jump, playingKey, readOnly }: Props) {
  const [editing, setEditing] = useState<string>();
  const [opened, setOpened] = useState<string[]>([]);
  const list = useRef<HTMLDivElement>(null);
  const currentRow = useRef<HTMLDivElement>(null);
  const active = shotPath.find(key => !opened.includes(key) || key === editing) ?? shotPath.at(-1);
  const groups = useMemo(() => flatten(data.tree).filter(n => n.children.length), [data.tree]);
  const matches = useMemo(() => shotReplacements(data.tree, plan.positions), [data.tree, plan.positions]);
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
    setEditing(node.key);
    requestAnimationFrame(() => document.getElementById("shot-"+node.key)
      ?.querySelector('[data-cue="'+key+'"]')?.scrollIntoView({ block: "center" }));
  }

  function display(n: ShotNode, depth = 0, inherited = false): ReactNode {
    const direct = !readOnly && pins.has(n.key);
    const locked = direct || inherited;
    const match = matches.get(n.key);
    if (!match) return null;
    const { row, sources } = match;
    const coverage = showReplacements ? match.coverage : undefined;
    const own = n.key === row.start_frame+"-"+row.end_frame;
    const playing = playingKey === n.key;
    const expand = opened.includes(n.key);
    const writing = n.key === editing && !!editor.speech;
    const modified = n.lines?.some(k => editor.changes[k] || editor.speech?.edits[k]);
    const children = expand ? n.children.map(c => display(c, depth+1, locked)).filter(Boolean) : [];
    const label = (n.key.includes("/") ? "素材 " : "") + "第 " + n.first + (n.last && n.last !== n.first ? "～"+n.last : "") + " 镜";
    const replacementHint = coverage && [
      "成片 · " + markNames[coverage],
      ...sources.map(source => [
        source.original_name,
        "第 " + source.first_shot + (source.last_shot !== source.first_shot ? "～" + source.last_shot : "") + " 镜",
        source.whole ? seconds(source.duration_ms/1000) : source.speed.toFixed(2) + "×",
      ].join(" · ")),
    ].join("\n");
    const hint = inherited ? "请先解除整个镜头组的固定" : direct ? "解除固定" : result ? "固定当前成片画面" : "固定原片画面";
    const locate = (play: boolean) => {
      editor.stop();
      jump({ ...row, start_ms: n.start_ms, end_ms: n.end_ms }, play ? n.key : undefined);
    };
    const current = active === n.key;
    const rowTint = current ? "bg-[var(--badge-crimson-bg)] ring-1 ring-inset ring-[var(--accent-1)]"
      : inherited ? "bg-[var(--accent-1)]/5"
      : direct ? "bg-[var(--accent-1)]/10" : "hover:bg-[var(--surface)]";
    const lockMark = inherited ? "shadow-[inset_2px_0_var(--badge-crimson-border)]"
      : direct ? "shadow-[inset_3px_0_var(--accent-1)]" : "";
    const lockButton = inherited ? "badge-crimson border cursor-not-allowed"
      : direct ? "bg-[var(--accent-1)] text-[var(--text-on-accent)] hover:brightness-110"
      : "theme-text-muted hover:bg-[var(--surface-hover)]";
    const [start, end] = n.key.split("/")[0].split("-").map(Number);
    return <div key={n.key} id={"shot-" + n.key} data-replacement={coverage} className="border-b last:border-0 border-[var(--border-subtle)]">
      <div ref={current ? currentRow : undefined}
        className={`flex items-center gap-1 pr-2 py-2.5 ${rowTint} ${lockMark}`} style={{ paddingLeft: 6+depth*12 }}>
        {n.children.length > 0 ? <button className={icon} aria-label={(expand ? "收起" : "展开")+label}
          aria-expanded={expand} onClick={() => { setOpened(old => expand ? old.filter(k => k !== n.key) : [...old, n.key]); }}>
          {expand ? <ChevronDown size={15} /> : <ChevronRight size={15} />}</button> :
          <span className="w-7 shrink-0" />}
        <div className="relative min-w-0 flex-1 flex items-center gap-2.5">
          {!n.slot && <span className="shrink-0 w-12 h-12 sm:w-16 rounded-lg overflow-hidden">
            {n.children.length || (n.last !== undefined && n.last > n.first)
              ? <ShotThumbnail frame={start} start={start} end={start + 1} />
              : <ShotThumbnail frame={start + Math.floor((end-start-1)/2)} start={start} end={end} timeline />}
          </span>}
          <span className="min-w-0 flex-1">
            <button className="flex items-center gap-x-2 gap-y-1 text-xs theme-text-muted flex-wrap tabular-nums after:absolute after:inset-0"
              aria-current={current} title={replacementHint} onClick={() => locate(false)}>
              <span className={coverage && ("rounded-md border px-1.5 py-0.5 font-semibold whitespace-nowrap " + marks[coverage])}>
                {label}
                {coverage && <span className="sr-only">，成片{markNames[coverage]}</span>}
              </span>
              <span title={"从原片 " + clock(n.start_ms) + " 开始"}>{seconds(
                (result && own && row.replacement?.whole ? row.replacement.duration_ms : n.end_ms-n.start_ms)/1000)}</span>
              {n.section && <span className="clip-badge clip-group-tag whitespace-nowrap" style={typeTint[n.section]}>
                {sectionNames[n.section]}
              </span>}
            </button>
            {n.speech && !writing && !(expand && children.length) && <span className="block text-sm leading-relaxed mt-1 whitespace-pre-wrap break-words"
              aria-label="口播稿">{n.lines?.length && editor.speech ? n.lines.map((k, i) => {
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
          </span>
        </div>
        {!!n.lines?.length && editor.speech && <button
          className={icon+(writing ? " badge-crimson" : modified ? " theme-text-accent" : " theme-text-muted")}
          aria-label={(writing ? "收起口播编辑" : "编辑口播")+label} title={writing ? "收起口播编辑" : "编辑口播"}
          aria-expanded={writing} onClick={() => { editor.stop(); setEditing(writing ? undefined : n.key); }}>
          <PencilLine size={15} /></button>}
        <button className={icon + (playing ? " theme-btn-primary" : "")} onClick={() => locate(true)}
          aria-pressed={playing} aria-label={(playing ? "暂停" : "播放")+label} title={(playing ? "暂停" : "播放")+label}>
          {playing ? <Pause size={15} fill="currentColor" /> : <Play size={15} />}
        </button>
        {!readOnly && <button className={"rounded-lg size-7 grid place-items-center shrink-0 " + lockButton}
          title={hint} aria-label={hint+label} aria-pressed={locked} disabled={inherited || disablePins} onClick={() => pin(n.key, direct)}>
          {locked ? <LockKeyhole size={16} /> : <LockKeyholeOpen size={16} />}
        </button>}
      </div>
      {writing && n.lines && <SpeechRows keys={n.lines} editor={editor} seek={key => seekCue(n, key)} />}
      {expand && !writing && children}
    </div>;
  }

  const tree = data.tree.map(n => display(n)).filter(Boolean);
  return <section className="glass-panel rounded-2xl overflow-hidden flex flex-col min-w-0">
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
    <div ref={list} className="overflow-auto max-h-[60vh] lg:[contain:size] lg:flex-1 lg:max-h-none">
      <SourceFrames sourceId={plan.source_id}>
        <ThumbnailSheets sourceId={plan.source_id}>
          {tree.length ? tree : <p className="p-6 text-sm theme-text-muted">暂无镜头</p>}
        </ThumbnailSheets>
      </SourceFrames>
    </div>
  </section>;
}
