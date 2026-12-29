import { useEffect, useRef, useState } from "react";
import { AudioLines, Check, Headphones, LoaderCircle, RotateCcw, Square } from "lucide-react";
import { useConfirm } from "@/components/ConfirmDialog";
import { ApiError } from "@/lib/api";
import { selection, studio, type Cue, type Snapshot, type SpeechChange } from "@/lib/clipStudio";
import { useSaveFeedback } from "./useSaveFeedback";

type Changes = Record<string, SpeechChange>;
type Mode = "original" | "voice" | "context";

export function useRemixSpeech(source: number, parent: number | undefined, data: Snapshot | undefined,
  setData: (next: Snapshot) => void, busy: boolean) {
  const confirm = useConfirm();
  const [changes, setChanges] = useState<Changes>({});
  const [phase, setPhase] = useState<"saving" | "matching" | "unmatched">();
  const saving = phase === "saving";
  const matching = phase === "matching";
  const [error, setError] = useState("");
  const [conflict, setConflict] = useState(false);
  const [saveNote, setSaveNote] = useState("");
  const { justSaved, markSaved, clearSaved } = useSaveFeedback();
  const [listening, setListening] = useState("");
  const [loading, setLoading] = useState("");
  const [failed, setFailed] = useState("");
  const [failedKey, setFailedKey] = useState("");
  const active = useRef<{ url: string; audio: HTMLAudioElement } | null>(null);
  const version = useRef(0);
  const request = useRef(0);
  const pending = useRef<Changes>({});
  // Keep the edited text on screen until its new plan arrives. A failed plan
  // request must not cause a second write of an already committed draft.
  const committed = useRef<Changes | undefined>(undefined);
  const flight = useRef(false);
  const needsReview = useRef(false);
  const mounted = useRef(true);
  const speech = data?.speech;
  const dirty = !!Object.keys(changes).length;
  const invalid = Object.values(changes).some(c => c.text !== null && !c.text.trim());
  const stop = () => {
    ++request.current;
    if (active.current) {
      active.current.audio.pause();
      URL.revokeObjectURL(active.current.url);
      active.current = null;
    }
    setListening("");
    setLoading("");
  };
  const update = (value: Changes) => {
    pending.current = value;
    setChanges(value);
  };
  useEffect(() => {
    if (speech && !flight.current) version.current = speech.version;
  }, [speech]);

  const save = async (reset?: "initial" | "original") => {
    if (!speech || !data || flight.current || busy || invalid) return;
    const batch = pending.current;
    const resume = !reset && committed.current === batch;
    if (!resume && !reset && !Object.keys(batch).length) return;
    flight.current = true;
    setPhase(resume ? "matching" : "saving");
    setError("");
    clearSaved();
    setSaveNote("");
    try {
      if (!resume) {
        const result = await studio.writeSpeech(source, { parent, version: version.current,
          reset, changes: reset ? [] : Object.values(batch) });
        version.current = result.version;
        committed.current = batch;
        if (batch === pending.current) markSaved();
        setPhase("matching");
      }
      let next: Snapshot;
      let note = "";
      try {
        next = await studio.plan(source, { parent, editor: true, reuse: data.reuse,
          prefer: selection(data.plan), target: data.repeat });
      } catch (e) {
        if (!data.reuse || !(e instanceof ApiError) || e.status !== 409) throw e;
        next = await studio.plan(source, { parent, editor: true });
        note = "修改后的口播与原画面不符，请检查新匹配的画面";
      }
      if (next.speech?.version !== version.current) {
        throw new ApiError(409, "其他窗口已再次修改草稿，请核对");
      }
      setData(next);
      committed.current = undefined;
      setConflict(false);
      const remaining = Object.fromEntries(Object.entries(pending.current).filter(([k,v]) => batch[k] !== v));
      update(remaining);
      if (!note && data.repeat !== next.repeat) note = "重复度已调整为 "+Math.round(next.repeat*1000/next.total)/10+"%";
      setSaveNote(note);
    } catch (e) {
      clearSaved();
      setError(committed.current === batch ? "口播稿已保存，画面匹配失败" : e instanceof Error ? e.message : "保存失败");
      if (e instanceof ApiError && e.status === 409) {
        committed.current = undefined;
        setError(e.message);
        needsReview.current = true;
        setConflict(true);
        try {
          const latest = await studio.plan(source, { parent, editor: true });
          version.current = latest.speech!.version;
          setData(latest);
        } catch { setError("无法获取最新草稿，本次改动仍保留在编辑框中"); }
      }
    } finally {
      flight.current = false;
      setPhase(committed.current === pending.current ? "unmatched" : undefined);
      if (!mounted.current) flush();
    }
  };

  useEffect(() => {
    if (!dirty || busy || phase || invalid || conflict || error) return;
    const timer = window.setTimeout(() => void save(), 450);
    return () => window.clearTimeout(timer);
  }, [changes, busy, phase, invalid, conflict, error, data]);
  const flush = () => {
    const batch = Object.values(pending.current).filter(c => committed.current?.[c.key] !== c);
    if (!needsReview.current && !flight.current && batch.length && !batch.some(c => c.text !== null && !c.text.trim())) {
      void studio.writeSpeech(source, { parent, version: version.current, changes: batch }).catch(() => {});
    }
  };
  useEffect(() => {
    mounted.current = true;
    window.addEventListener("pagehide", flush);
    return () => { mounted.current = false; window.removeEventListener("pagehide", flush); stop(); flush(); };
  }, [source, parent]);

  const change = (cue: Cue, text: string | null, reference: number | null = cue.reference) => {
    stop();
    setFailed("");
    clearSaved();
    setSaveNote("");
    if (phase === "unmatched") setPhase(undefined);
    if (!conflict) setError("");
    update({ ...pending.current, [cue.key]: { key: cue.key, token: cue.token, text, reference } });
  };
  const listen = async (cue: Cue, mode: Mode) => {
    const key = cue.key+mode;
    stop();
    setFailed("");
    if (key === listening || !speech) return;
    const id = request.current;
    setLoading(key);
    try {
      document.querySelectorAll("video,audio").forEach(v => (v as HTMLMediaElement).pause());
      const blob = await studio.listen(source, { parent, version: speech.version, mode, key: cue.key, token: cue.token });
      if (id !== request.current) return;
      const url = URL.createObjectURL(blob);
      const audio = new Audio(url);
      active.current = { audio, url };
      audio.onended = () => { if (id === request.current) stop(); };
      await audio.play();
      if (id === request.current) setListening(key);
    } catch (e) {
      if (id === request.current) {
        stop();
        setFailedKey(cue.key);
        setFailed(e instanceof Error ? e.message : "无法播放配音");
      }
    } finally { if (id === request.current) setLoading(""); }
  };
  const retry = () => {
    if (conflict && speech) {
      const applied: Changes = {};
      for (const [key, c] of Object.entries(changes)) {
        if (speech.cues[key]) applied[key] = { ...c, token: speech.cues[key].token };
        else { setError("原句已不在方案中，请先保留改稿文字，再核对画面"); return; }
      }
      needsReview.current = false;
      update(applied);
    }
    setConflict(false);
    setError("");
    void save();
  };
  const status = saving ? "正在保存口播稿" : justSaved ? "口播稿已保存"
    : dirty && !phase && !error && !invalid ? "待保存" : "";
  return { speech, changes, change, stop, listen, loading, listening, failed, failedKey, conflict, saving, matching,
    locked: busy || dirty || !!phase, dirty, retry, error: invalid ? "口播不能留空" : error,
    status, justSaved,
    unmatched: phase === "unmatched",
    saveNote,
    discard: () => { needsReview.current = false; update({}); setError(""); setConflict(false); },
    reset: async (mode: "initial" | "original") => {
      if (!await confirm({
        title: mode === "original" ? "全部恢复为初始原稿？" : "恢复进入本次编辑时的全部口播？",
        message: "当前的口播修改将被覆盖。",
        tone: "warning", confirmText: "确认恢复",
      }) || !mounted.current) return;
      stop();
      await save(mode);
    } };
}

export type VoiceEditor = ReturnType<typeof useRemixSpeech>;

const time = (ms: number) => new Date(ms).toISOString().slice(14, 23);
const count = (text: string) => Array.from(text.replace(/[\s，。！？、,.!?；;：:]/gu, "")).length;
const modes = [["original", "原声"], ["voice", "新配音"], ["context", "连贯试听"]] as const;

export function SpeechRows({ editor, keys, seek }: { editor: VoiceEditor; keys: string[]; seek: (key: string) => void }) {
  const { speech, changes, locked, listen, change } = editor;
  if (!speech) return null;
  return <div className="mx-3 mb-3 rounded-xl border border-[var(--border-subtle)] bg-[var(--surface)] divide-y divide-[var(--border-subtle)]">
    {keys.map(key => {
      const cue = speech.cues[key];
      if (!cue) return null;
      const edit = changes[key];
      const value = edit ? edit.text ?? cue.original : cue.text;
      const reference = edit ? edit.reference : cue.reference;
      const duration = (cue.end_ms-cue.start_ms)/1000;
      const size = count(value);
      const rate = Math.max(1, count(cue.original))/duration;
      const long = size/rate > duration*1.15;
      const changed = value !== cue.original;
      const issue = speech.errors[key] || speech.checks[key] || cue.blocked;
      return <div key={key} className="space-y-2 p-3 text-xs" data-cue={key}>
        <div className="flex flex-wrap items-center gap-1.5 theme-text-muted tabular-nums">
          <button type="button" className="inline-flex items-center gap-1.5 hover:underline hover:text-[var(--accent-1)]"
            title="定位到这句口播" onClick={() => seek(key)}>
            <AudioLines size={14} />{time(cue.start_ms)} – {time(cue.end_ms)}
          </button>
          {changed && <span className="theme-text-accent">已改</span>}
          <span className="truncate max-w-36 ml-auto" title={cue.name}>{cue.place === "main" ? "原片声源" : cue.name}</span>
        </div>
        {(changed || editor.conflict) && <p className="theme-text-muted break-words">原句　{cue.original}</p>}
        {editor.conflict && edit && <p className="badge-amber">其他窗口　{cue.text}</p>}
        <textarea className="theme-input block w-full resize-y min-h-16 py-2 px-3 rounded-lg text-sm leading-6"
          aria-label={"编辑口播 "+time(cue.start_ms)} rows={2} maxLength={500} value={value} readOnly={!!cue.blocked}
          onClick={() => seek(key)}
          onChange={e => change(cue, e.target.value, reference)} />
        <div className={long ? "text-amber-600" : "theme-text-muted"}>
          {size} 字 · 预计 {(size/rate).toFixed(1)} 秒 · 建议 {Math.floor(duration*rate*1.15)} 字以内{long && "，可能超时"}
        </div>
        {issue && <p className="badge-amber rounded-lg px-2 py-1">{issue}</p>}
        {speech.errors[key] && !cue.blocked && <div>
          <p>旧稿　{speech.edits[key]?.text}</p>
          <button className="theme-text-accent" onClick={() => change(cue, speech.edits[key].text)}>确认沿用改稿</button>
        </div>}
        <div className="flex gap-x-3 gap-y-1 flex-wrap items-center">
          {modes.map(([mode, title]) => {
            const play = editor.listening === key+mode;
            const wait = editor.loading === key+mode;
            const Icon = wait ? LoaderCircle : play ? Square : Headphones;
            return <button key={mode} className="flex items-center gap-1 theme-text-accent disabled:opacity-40 py-1"
              disabled={locked || wait || (mode !== "original" && (!changed || !!speech.errors[key]))}
              onClick={() => void listen(cue, mode)}><Icon className={wait ? "animate-spin" : ""} size={13} />
              {play ? "停止" : title}</button>;
          })}
          {value !== cue.initial && <button className="ml-auto theme-text-muted" onClick={() => change(cue, cue.initial, null)}>
            {cue.initial === cue.original ? "恢复原稿" : "恢复上版"}</button>}
          {(cue.initial !== cue.original || speech.errors[key]) && <button className="theme-text-muted"
            onClick={() => change(cue, null)}>恢复原稿</button>}
        </div>
        {editor.failed && editor.failedKey === key && <p role="alert" className="text-xs badge-amber p-2">{editor.failed}</p>}
        {changed && <details>
          <summary className="theme-text-muted cursor-pointer">说话人有误？核对参考声</summary>
          <div className="flex gap-2 items-center mt-2">
            <select className="theme-select w-0 flex-1 h-8 rounded-lg" aria-label="参考声" value={reference ?? ""}
              onChange={e => change(cue, value, e.target.value === "" ? null : Number(e.target.value))}>
              <option value="">自动选择同一说话人</option>
              {Object.values(speech.cues).filter(c => c.place === cue.place).map(c =>
                <option key={c.key} value={c.index}>{time(c.start_ms)}　{c.original}</option>)}
            </select>
            <button className="theme-text-accent" disabled={locked} onClick={() => void listen(
              speech.cues[cue.place+":"+(reference ?? cue.index)], "original")}>试听参考</button>
          </div>
        </details>}
      </div>;
    })}
  </div>;
}

export function SpeechStatus({ editor, parent, locate }: {
  editor: VoiceEditor; parent?: number; locate: (key: string) => void;
}) {
  const { speech, error, locked, changes } = editor;
  if (!speech) return null;
  const modified = new Set(Object.keys(speech.edits));
  for (const [key, change] of Object.entries(changes)) {
    if (change.text === null || change.text === speech.cues[key]?.original) modified.delete(key);
    else modified.add(key);
  }
  const total = modified.size;
  return <div className="shrink-0 max-h-[25dvh] overflow-y-auto wrap-anywhere">
    {(total > 0 || speech.has_initial || editor.status || editor.saveNote) && <div className="flex gap-2 flex-wrap items-center text-xs px-4 py-2 theme-text-muted border-b border-[var(--border-subtle)]">
      <AudioLines size={14} /><span>已改 {total} 句</span>
      {editor.status && <span key={editor.status} role="status" className={"flex gap-1.5 items-center ml-1 text-[var(--text-secondary)]" +
        (editor.justSaved ? " motion-safe:animate-[clipSaved_2s_ease-in_forwards]" : "")}>
        {editor.saving ? <LoaderCircle size={14} className="theme-text-accent motion-safe:animate-spin" /> :
          editor.justSaved && <Check className="theme-text-accent" size={16}/>}
        {editor.status}
      </span>}
      {editor.saveNote && <span role="status">{editor.saveNote}</span>}
      <button className="ml-auto inline-flex items-center gap-1 disabled:opacity-50" disabled={locked}
        onClick={() => editor.reset("initial")}><RotateCcw size={12} />{parent ? "全部恢复上版" : "全部恢复"}</button>
      {parent && <button disabled={locked} onClick={() => editor.reset("original")}>恢复最初原稿</button>}
    </div>}
    {(error || editor.conflict) && <div role="alert" className="text-xs badge-amber p-3 space-y-1">
      <p>{error}</p>
      {editor.conflict && Object.values(changes).map(c => <div key={c.key}>
        <p>已保存　{speech.cues[c.key]?.text ?? "原句已变"}</p><p>本次　{c.text ?? "恢复原稿"}</p>
      </div>)}
      <button className="mr-3 underline" onClick={editor.retry}>{editor.conflict ? "使用本次修改" : editor.unmatched ? "重新匹配" : "重试"}</button>
      {!editor.unmatched && <button className="underline" onClick={editor.discard}>放弃未保存修改</button>}
    </div>}
    {Object.entries(speech.checks).filter(([key]) => !speech.errors[key]).map(([key, reason]) =>
      <div key={key} className="text-xs badge-amber p-2">
        <button className="underline" onClick={() => locate(key)}>核对画面</button>　「{speech.edits[key]?.text}」{reason}
      </div>)}
    {Object.entries(speech.errors).map(([key, reason]) => <div key={key} className="text-xs badge-amber p-2">
      {speech.cues[key] && <button className="underline" onClick={() => locate(key)}>定位改稿</button>}
      「{speech.edits[key]?.text}」{reason} <button className="underline" disabled={locked}
        onClick={() => editor.change(speech.cues[key] ?? { key, token: "" } as Cue, null, null)}>撤销改稿</button>
    </div>)}
  </div>;
}
