import { useEffect, useState } from "react";
import { AlertTriangle, ArrowLeft, CheckCircle2, LoaderCircle, Play, Save, Sparkles, UserPlus } from "lucide-react";
import { api } from "@/lib/api";
import { library, type PersonaItem } from "@/lib/clipLibrary";
import { useToast } from "@/components/Toast";
import type { ClipDetail } from "@/lib/clipLab";
import {
  AUDIO_MODE_LABELS,
  CUT_TYPE_LABELS,
  FW_CLASSES,
  PERSONA_ROLE_LABELS,
  REPLACE_POLICY_META,
  SG_FUNCTIONS,
  SUBJECT_ZONES,
  TRIMMABLE_LABELS,
  fwMeta,
  sgMeta,
  subformsFor,
  type AudioMode,
  type FWCode,
  type PersonaRole,
  type ReplacePolicy,
  type SGCode,
  type Trimmable,
  type V1Framework,
  type V1ReviewResponse,
  type V1Shot,
  type V1ShotGroup,
} from "@/lib/clipFramework";
import { usePreview } from "./usePreview";

function fmtSec(sec: number) {
  const m = Math.floor(sec / 60);
  const s = (sec % 60).toFixed(2).padStart(5, "0");
  return `${m}:${s}`;
}

export function FrameworkReview({
  source,
  close,
  reload,
  home,
}: {
  home?: () => void;
  source: ClipDetail;
  close: () => void;
  reload: () => void;
}) {
  const { showToast } = useToast();
  const preview = usePreview(source);
  const baseUrl = `/api/v1/clip-lab/sources/${source.id}/frameworks`;

  const [data, setData] = useState<V1ReviewResponse | null>(null);
  const [frameworks, setFrameworks] = useState<V1Framework[]>([]);
  const [shots, setShots] = useState<V1Shot[]>([]);
  const [selectedFw, setSelectedFw] = useState(0);
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [suggesting, setSuggesting] = useState(false);
  const [dirty, setDirty] = useState(false);
  const [error, setError] = useState("");
  const [roster, setRoster] = useState<PersonaItem[]>([]);
  const [enrolling, setEnrolling] = useState(false);

  useEffect(() => {
    void library.personas(source.brand_id).then(setRoster).catch(() => {});
  }, [source.brand_id]);

  async function enrollCurrentPersona(fw: V1Framework) {
    const cleanName = fw.persona.trim();
    if (!cleanName || cleanName === "通用主体") {
      showToast("请先填写具体人物姓名", "warning");
      return;
    }
    setEnrolling(true);
    try {
      const saved = await library.createPersona({
        brand_id: source.brand_id,
        name: cleanName,
        persona_role: fw.persona_role === "GENERIC" ? "KOC" : fw.persona_role,
        source_id: source.id,
        start_frame: fw.start_frame,
        end_frame: fw.end_frame,
      });
      showToast(`已录入花名册「${saved.name}」（本次抽取 ${saved.added_samples ?? 0} 张人脸样本，共 ${saved.sample_count}/${saved.max_samples}）`, "success");
      void library.personas(source.brand_id).then(setRoster).catch(() => {});
    } catch (e) {
      showToast(e instanceof Error ? e.message : "录入花名册失败", "error");
    } finally {
      setEnrolling(false);
    }
  }

  async function load(silent = false) {
    if (!silent) setLoading(true);
    try {
      const res = await api.get<V1ReviewResponse>(baseUrl);
      setData(res);
      setFrameworks(res.current?.frameworks ?? []);
      setShots(res.current?.shots ?? []);
      setSuggesting(Boolean(res.suggest_job));
      setDirty(false);
      setError("");
    } catch (e) {
      setError(e instanceof Error ? e.message : "加载框架校对数据失败");
    } finally {
      if (!silent) setLoading(false);
    }
  }

  useEffect(() => {
    void load();
  }, [baseUrl]);

  useEffect(() => {
    if (!suggesting) return;
    const timer = window.setInterval(() => {
      void api.get<V1ReviewResponse>(baseUrl).then(res => {
        if (!res.suggest_job) {
          setSuggesting(false);
          setData(res);
          setFrameworks(res.current?.frameworks ?? []);
          setShots(res.current?.shots ?? []);
          setDirty(false);
          showToast("v1.0 多模态框架建议已更新并同步至原料库", "success");
          reload();
        }
      }).catch(() => {});
    }, 2500);
    return () => window.clearInterval(timer);
  }, [suggesting, baseUrl, reload, showToast]);

  function updateFw(idx: number, patch: Partial<V1Framework>) {
    setDirty(true);
    setFrameworks(prev => prev.map((fw, i) => {
      if (i !== idx) return fw;
      const next = { ...fw, ...patch };
      if (patch.fw_class && patch.fw_class !== fw.fw_class) {
        const sfs = subformsFor(patch.fw_class);
        next.fw_subform = sfs[0]?.code ?? "";
      }
      return next;
    }));
  }

  function updateGroup(fwIdx: number, gIdx: number, patch: Partial<V1ShotGroup>) {
    setDirty(true);
    setFrameworks(prev => prev.map((fw, i) => {
      if (i !== fwIdx) return fw;
      return {
        ...fw,
        groups: fw.groups.map((g, j) => (j === gIdx ? { ...g, ...patch } : g)),
      };
    }));
  }

  async function save(confirm: boolean) {
    if (!data || !frameworks.length || !shots.length) return;
    setSaving(true);
    try {
      const res = await api.post<{ version: number; asset_count: number }>(baseUrl, {
        cut_version: data.cut_version,
        version: data.version,
        analysis: data.current?.kind === "analysis" ? data.version : undefined,
        frameworks,
        shots,
        confirm,
      });
      setDirty(false);
      showToast(
        confirm
          ? `已确认并同步 ${res.asset_count} 条原料（已纳入 few-shot 参考库）`
          : `草稿 v${res.version} 已保存并刷新原料库`,
        "success",
      );
      await load(true);
      reload();
    } catch (e) {
      showToast(e instanceof Error ? e.message : "保存失败", "error");
    } finally {
      setSaving(false);
    }
  }

  async function triggerSuggest() {
    if (!data) return;
    setSuggesting(true);
    try {
      await api.post(baseUrl + "/suggest", { cut_version: data.cut_version, version: data.version });
      showToast("已提交至 v1.0 多模态重新分析队列", "success");
    } catch (e) {
      setSuggesting(false);
      showToast(e instanceof Error ? e.message : "提交重新分析失败", "error");
    }
  }

  function playSpan(startFrame: number, endFrame?: number) {
    const startMs = (startFrame / source.fps) * 1000;
    const endMs = endFrame !== undefined ? (endFrame / source.fps) * 1000 : undefined;
    preview.seek(startFrame);
    preview.play(startMs, endMs);
  }

  const activeFw = frameworks[selectedFw] ?? frameworks[0];
  const shotByIndex = new Map(shots.map(s => [s.index, s]));

  return (
    <section className="space-y-4">
      <header className="glass-panel rounded-2xl p-4 flex flex-wrap items-center gap-3">
        <button type="button" className="clip-icon theme-btn-secondary" onClick={home ?? close} aria-label="返回">
          <ArrowLeft size={17} />
        </button>
        <div className="min-w-0 flex-1">
          <div className="flex flex-wrap items-center gap-2">
            <h1 className="text-lg font-bold">v1.0 框架与镜头组校对</h1>
            {data?.kind && (
              <span className={"text-xs px-2 py-0.5 rounded-full border " + (data.kind === "confirmed" ? "badge-emerald" : "badge-slate")}>
                {data.kind === "confirmed" ? "人工已确认" : data.kind === "draft" ? "草稿" : "AI 自动建议"} · v{data.version}
              </span>
            )}
            {data?.current?.summary && (
              <span className="text-xs theme-text-muted tabular-nums">
                {data.current.summary.framework_count} 框架 · {data.current.summary.group_count} 组 · {data.current.summary.shot_count} 镜
                · 均置信 {Math.round(data.current.summary.avg_confidence * 100)}%
              </span>
            )}
          </div>
          <p className="text-xs theme-text-muted truncate mt-0.5">
            {source.brand_name} / {source.spu_name} · {source.original_name}
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <button type="button" className="clip-button theme-btn-secondary" onClick={close}>
            切点编辑
          </button>
          <button type="button" className="clip-button theme-btn-secondary" disabled={suggesting || loading}
            onClick={() => void triggerSuggest()}>
            {suggesting ? <LoaderCircle size={15} className="animate-spin" /> : <Sparkles size={15} />}
            {suggesting ? "AI 分析中…" : "重新生成 v1.0 建议"}
          </button>
          <button type="button" className="clip-button theme-btn-secondary" disabled={saving || !frameworks.length || suggesting}
            onClick={() => void save(false)}>
            <Save size={15} />保存草稿{dirty ? "*" : ""}
          </button>
          <button type="button" className="clip-button theme-btn-primary" disabled={saving || !frameworks.length || suggesting}
            onClick={() => void save(true)}>
            <CheckCircle2 size={15} />确认并同步入库
          </button>
        </div>
      </header>

      {error && <div className="glass-panel rounded-2xl p-6 text-center text-sm text-[var(--tone-rose-text)]">{error}</div>}
      {loading && <div className="glass-panel rounded-2xl p-12 text-center text-sm theme-text-muted"><LoaderCircle className="inline animate-spin mr-2" size={16} />正在加载 v1.0 框架结构…</div>}

      {!loading && !frameworks.length && !error && (
        <div className="glass-panel rounded-2xl p-12 text-center space-y-3">
          <p className="text-sm theme-text-muted">当前切点版本还没有 v1.0 框架分析结果。</p>
          <button type="button" className="clip-button theme-btn-primary" disabled={suggesting} onClick={() => void triggerSuggest()}>
            <Sparkles size={15} />立即生成 v1.0 多模态框架
          </button>
        </div>
      )}

      {!loading && frameworks.length > 0 && (
        <div className="grid gap-4 lg:grid-cols-[minmax(300px,0.9fr)_minmax(0,1.4fr)]">
          {/* Left: Video preview + L3 framework navigator */}
          <div className="space-y-4">
            <div className="glass-panel rounded-2xl p-3 space-y-2">
              <div className="rounded-xl overflow-hidden bg-black aspect-[9/16] max-h-[52vh] mx-auto flex items-center justify-center">
                <video
                  ref={preview.video}
                  src={preview.url}
                  controls
                  playsInline
                  className="w-full h-full object-contain"
                />
              </div>
              <div className="text-xs theme-text-muted text-center tabular-nums">
                当前帧：{preview.frame} / {source.frame_count} · {fmtSec(preview.frame / source.fps)}
              </div>
            </div>

            <div className="glass-panel rounded-2xl p-3 space-y-2">
              <h2 className="text-xs font-semibold theme-text-muted px-1">L3 框架导航（{frameworks.length} 段）</h2>
              <div className="space-y-1.5">
                {frameworks.map((fw, idx) => {
                  const meta = fwMeta(fw.fw_class);
                  const active = idx === selectedFw;
                  return (
                    <button key={fw.id} type="button"
                      onClick={() => { setSelectedFw(idx); playSpan(fw.start_frame, fw.end_frame); }}
                      className={"w-full text-left rounded-xl p-2.5 border transition-colors " +
                        (active ? "border-[var(--accent-1)] bg-[var(--surface-hover)]" : "border-[var(--border-subtle)] hover:bg-[var(--surface-inset)]")}>
                      <div className="flex items-center gap-2">
                        <span className="text-[11px] font-semibold px-1.5 py-0.5 rounded text-white shrink-0"
                          style={{ background: meta.color }}>{fw.id} · {meta.name_zh}</span>
                        <span className="text-xs font-medium truncate flex-1">{fw.title}</span>
                        {fw.needs_review && <AlertTriangle size={14} className="text-amber-500 shrink-0" />}
                      </div>
                      <div className="flex items-center justify-between text-[11px] theme-text-muted mt-1.5 tabular-nums">
                        <span>{fmtSec(fw.start_sec)} – {fmtSec(fw.end_sec)}</span>
                        <span>{fw.groups.length} 组 · 置信 {Math.round(fw.confidence * 100)}%</span>
                      </div>
                    </button>
                  );
                })}
              </div>
            </div>
          </div>

          {/* Right: Selected L3 framework editor + nested L2 groups & L1 shots */}
          {activeFw && (
            <div className="space-y-4 min-w-0">
              <div className="glass-panel rounded-2xl p-4 space-y-4">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="flex items-center gap-2">
                    <span className="text-xs font-bold px-2 py-1 rounded-lg text-white"
                      style={{ background: fwMeta(activeFw.fw_class).color }}>
                      {activeFw.id} · {fwMeta(activeFw.fw_class).name_zh}
                    </span>
                    <button type="button" className="clip-button theme-btn-secondary !h-8 !px-2.5 text-xs"
                      onClick={() => playSpan(activeFw.start_frame, activeFw.end_frame)}>
                      <Play size={12} fill="currentColor" />播放本段
                    </button>
                  </div>
                  <span className={"text-xs px-2 py-0.5 rounded-full border tabular-nums " +
                    (activeFw.needs_review ? "badge-amber" : "badge-emerald")}>
                    置信度 {Math.round(activeFw.confidence * 100)}% {activeFw.needs_review ? "· 建议人工复核" : "· 自动通过"}
                  </span>
                </div>

                {(activeFw.reasons.length > 0 || activeFw.doubts.length > 0) && (
                  <div className="rounded-xl bg-[var(--surface-inset)] border border-[var(--border-subtle)] p-3 text-xs space-y-1">
                    {activeFw.reasons.length > 0 && <p className="theme-text-muted">判据：{activeFw.reasons.join("；")}</p>}
                    {activeFw.doubts.length > 0 && <p className="text-[var(--tone-amber-text)]">存疑：{activeFw.doubts.join("；")}</p>}
                  </div>
                )}

                <div className="grid gap-3 sm:grid-cols-2">
                  <label className="text-xs theme-text-muted space-y-1">
                    <span>运营框架（6 大主形式，全位置自由拼装）</span>
                    <select className="theme-select w-full h-9 rounded-xl px-2.5 text-sm" value={activeFw.fw_class}
                      onChange={e => updateFw(selectedFw, { fw_class: e.target.value as FWCode })}>
                      {FW_CLASSES.map(c => <option key={c.code} value={c.code}>{c.name_zh}</option>)}
                    </select>
                  </label>
                  <label className="text-xs theme-text-muted space-y-1">
                    <span>细分形态</span>
                    <select className="theme-select w-full h-9 rounded-xl px-2.5 text-sm" value={activeFw.fw_subform}
                      onChange={e => updateFw(selectedFw, { fw_subform: e.target.value })}>
                      {subformsFor(activeFw.fw_class).map(sf => (
                        <option key={sf.code} value={sf.code}>{sf.name_zh}</option>
                      ))}
                    </select>
                  </label>
                  <label className="text-xs theme-text-muted space-y-1">
                    <span>框架标题</span>
                    <input className="theme-input w-full h-9 rounded-xl px-3 text-sm" value={activeFw.title}
                      onChange={e => updateFw(selectedFw, { title: e.target.value })} />
                  </label>
                  <div className="grid grid-cols-2 gap-2">
                    <label className="text-xs theme-text-muted space-y-1">
                      <span>主体身份</span>
                      <select className="theme-select w-full h-9 rounded-xl px-2 text-sm" value={activeFw.persona_role}
                        onChange={e => updateFw(selectedFw, { persona_role: e.target.value as PersonaRole })}>
                        {Object.entries(PERSONA_ROLE_LABELS).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
                      </select>
                    </label>
                    <label className="text-xs theme-text-muted space-y-1">
                      <span className="flex items-center justify-between gap-1">
                        <span>人物/人设名</span>
                        <button type="button" disabled={enrolling} onClick={() => void enrollCurrentPersona(activeFw)}
                          className="inline-flex items-center gap-0.5 text-[11px] theme-text-accent hover:underline disabled:opacity-50"
                          title="从本框架片段自动抽取清晰正脸并录入品牌人物花名册">
                          {enrolling ? <LoaderCircle size={11} className="animate-spin" /> : <UserPlus size={11} />}
                          录入花名册
                        </button>
                      </span>
                      <input className="theme-input w-full h-9 rounded-xl px-2.5 text-sm" list="brand-persona-roster" value={activeFw.persona}
                        onChange={e => {
                          const val = e.target.value;
                          const hit = roster.find(r => r.name === val);
                          updateFw(selectedFw, hit ? { persona: val, persona_role: hit.persona_role as PersonaRole } : { persona: val });
                        }} />
                      <datalist id="brand-persona-roster">
                        {roster.map(r => (
                          <option key={r.id} value={r.name}>{r.persona_role_label}</option>
                        ))}
                      </datalist>
                    </label>
                  </div>
                  <label className="text-xs theme-text-muted space-y-1">
                    <span>音轨形态</span>
                    <select className="theme-select w-full h-9 rounded-xl px-2.5 text-sm" value={activeFw.audio_mode}
                      onChange={e => updateFw(selectedFw, { audio_mode: e.target.value as AudioMode })}>
                      {Object.entries(AUDIO_MODE_LABELS).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
                    </select>
                  </label>
                  <label className="text-xs theme-text-muted space-y-1">
                    <span>节日/大促节点（留空为常青通用）</span>
                    <input className="theme-input w-full h-9 rounded-xl px-3 text-sm" value={activeFw.festival_tag || ""}
                      placeholder="如：双十一 / 年终宠粉 / 双旦"
                      onChange={e => updateFw(selectedFw, { festival_tag: e.target.value, has_festival_timing: Boolean(e.target.value.trim()) })} />
                  </label>
                </div>

                <div className="flex flex-wrap items-center gap-4 text-xs">
                  <label className="inline-flex items-center gap-1.5 cursor-pointer">
                    <input type="checkbox" checked={activeFw.has_festival_timing}
                      onChange={e => updateFw(selectedFw, { has_festival_timing: e.target.checked })} />
                    含节日/大促时效
                  </label>
                  <label className="inline-flex items-center gap-1.5 cursor-pointer">
                    <input type="checkbox" checked={activeFw.is_aigc}
                      onChange={e => updateFw(selectedFw, { is_aigc: e.target.checked })} />
                    含 AIGC
                  </label>
                  <label className="inline-flex items-center gap-1.5 cursor-pointer">
                    <input type="checkbox" checked={activeFw.context_dependent}
                      onChange={e => updateFw(selectedFw, { context_dependent: e.target.checked })} />
                    依赖前文语境
                  </label>
                  <span className="theme-text-muted ml-auto">包装：{activeFw.visual_pack}</span>
                </div>
              </div>

              {/* L2 Groups inside selected L3 framework */}
              <div className="space-y-3">
                <h3 className="text-sm font-semibold px-1">L2 镜头组（{activeFw.groups.length} 组）</h3>
                {activeFw.groups.map((g, gIdx) => {
                  const gm = sgMeta(g.sg_function);
                  return (
                    <div key={g.id} className="glass-panel rounded-2xl p-4 space-y-3">
                      <div className="flex flex-wrap items-center gap-2">
                        <span className="text-[11px] font-semibold px-2 py-0.5 rounded text-white"
                          style={{ background: gm.color }}>{g.id} · {gm.name_zh}</span>
                        <span className="text-xs theme-text-muted tabular-nums">
                          {fmtSec(g.start_sec)} – {fmtSec(g.end_sec)} · S{g.shot_indices[0]}–S{g.shot_indices[g.shot_indices.length - 1]}
                        </span>
                        <button type="button" className="ml-auto clip-button theme-btn-secondary !h-7 !px-2 text-xs"
                          onClick={() => playSpan(g.start_frame, g.end_frame)}>
                          <Play size={11} fill="currentColor" />播放
                        </button>
                      </div>

                      <div className="grid gap-2 sm:grid-cols-2 lg:grid-cols-4">
                        <select className="theme-select h-9 rounded-xl px-2.5 text-sm" value={g.sg_function}
                          onChange={e => updateGroup(selectedFw, gIdx, { sg_function: e.target.value as SGCode })}>
                          {SG_FUNCTIONS.map(f => <option key={f.code} value={f.code}>{f.name_zh}</option>)}
                        </select>
                        <select className="theme-select h-9 rounded-xl px-2.5 text-sm" value={g.subject_zone}
                          onChange={e => updateGroup(selectedFw, gIdx, { subject_zone: e.target.value })}>
                          {SUBJECT_ZONES.map(z => <option key={z.code} value={z.code}>{z.name_zh}</option>)}
                        </select>
                        <input className="theme-input h-9 rounded-xl px-3 text-sm" value={g.canonical_intent}
                          onChange={e => updateGroup(selectedFw, gIdx, { canonical_intent: e.target.value })}
                          placeholder="标准意图词（如：眼下点涂拍开）" />
                        <select className="theme-select h-9 rounded-xl px-2.5 text-sm" value={g.replace_policy}
                          onChange={e => updateGroup(selectedFw, gIdx, { replace_policy: e.target.value as ReplacePolicy })}>
                          {Object.entries(REPLACE_POLICY_META).map(([k, v]) => <option key={k} value={k}>{v.label}</option>)}
                        </select>
                      </div>
                      <div className="flex flex-wrap items-center gap-2 text-[11px] theme-text-muted">
                        <span className="font-mono px-2 py-0.5 rounded bg-[var(--surface-inset)] border border-[var(--border-subtle)]">
                          指纹：{g.sg_function}|{g.subject_zone}|{g.canonical_intent}
                        </span>
                        <select className="theme-select h-7 rounded-lg px-2 text-xs ml-auto" value={g.trimmable}
                          onChange={e => updateGroup(selectedFw, gIdx, { trimmable: e.target.value as Trimmable })}>
                          {Object.entries(TRIMMABLE_LABELS).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
                        </select>
                      </div>

                      <label className="block text-xs theme-text-muted space-y-1">
                        <span>动态动作标签（action_tags，逗号分隔）</span>
                        <input className="theme-input w-full h-8 rounded-lg px-2.5 text-xs"
                          value={g.action_tags.join(", ")}
                          onChange={e => updateGroup(selectedFw, gIdx, {
                            action_tags: e.target.value.split(/[,，]/).map(s => s.trim()).filter(Boolean),
                          })} />
                      </label>

                      {g.doubts.length > 0 && (
                        <p className="text-xs text-[var(--tone-amber-text)]">复核提示：{g.doubts.join("；")}</p>
                      )}

                      <div className="pt-2 border-t border-[var(--border-subtle)] space-y-1.5">
                        {g.shot_indices.map(ix => {
                          const s = shotByIndex.get(ix);
                          if (!s) return null;
                          return (
                            <div key={ix} className="text-xs flex flex-wrap items-center gap-2 py-1">
                              <button type="button" className="font-mono theme-text-accent hover:underline shrink-0"
                                onClick={() => playSpan(s.start_frame, s.end_frame)}>
                                S{String(s.index).padStart(2, "0")}
                              </button>
                              <span className="theme-text-muted tabular-nums shrink-0">{fmtSec(s.start_sec)}–{fmtSec(s.end_sec)}</span>
                              <span className="px-1.5 py-0.5 rounded bg-[var(--surface-inset)] theme-text-muted shrink-0">
                                {CUT_TYPE_LABELS[s.shot_type] ?? s.shot_type}
                              </span>
                              <span className="truncate flex-1">{s.visual_summary}</span>
                              {s.semantic_markers.length > 0 && (
                                <span className="badge-sky px-1.5 py-0.5 rounded text-[11px] shrink-0">
                                  {s.semantic_markers.length} 软转折
                                </span>
                              )}
                            </div>
                          );
                        })}
                      </div>
                    </div>
                  );
                })}
              </div>
            </div>
          )}
        </div>
      )}
    </section>
  );
}
