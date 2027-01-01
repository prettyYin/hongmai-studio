import { useEffect, useMemo, useRef, useState } from "react";
import { AlertCircle, CheckCircle2, CircleHelp, Film, LoaderCircle, Lock, MessageSquareText, Trash2, UploadCloud, X } from "lucide-react";
import { Modal, ModalActions, ModalButton } from "@/components/Modal";
import { useConfirm } from "@/components/ConfirmDialog";
import { ApiError } from "@/lib/api";
import {
  seconds,
  studio,
  type CustomAudioMode,
  type CustomReplacement,
  type CustomReplaceLevel,
  type ShotNode,
} from "@/lib/clipStudio";
import { SpeechRows, type VoiceEditor } from "./RemixSpeech";

interface MediaMeta {
  original_name: string;
  duration_ms: number;
  width: number;
  height: number;
  has_audio: boolean;
  size_bytes: number;
  staged: boolean;
  previewUrl: string;
}

interface Props {
  open: boolean;
  sourceId: number;
  node: ShotNode;
  label: string;
  level: CustomReplaceLevel;
  slotMs: number;
  initialTab: "video" | "speech";
  existing?: CustomReplacement;
  playbackBase: string;
  editor: VoiceEditor;
  hasSpeechTab: boolean;
  speechModified: boolean;
  seekCue: (key: string) => void;
  onClose: () => void;
  onSaved: () => void;
}

const levelNames: Record<CustomReplaceLevel, string> = {
  framework: "整段框架",
  group: "镜头组",
  shot: "单个镜头",
};

const fmtSec = (ms: number) => (ms / 1000).toFixed(2) + "s";
const HINT_STORAGE_KEY = "hongmai_shot_edit_hint_dismissed_v1";

function loadHintOpen(): boolean {
  try {
    return localStorage.getItem(HINT_STORAGE_KEY) !== "1";
  } catch {
    return true;
  }
}

export function UnifiedShotEditModal({
  open,
  sourceId,
  node,
  label,
  level,
  slotMs,
  initialTab,
  existing,
  playbackBase,
  editor,
  hasSpeechTab,
  speechModified,
  seekCue,
  onClose,
  onSaved,
}: Props) {
  const confirm = useConfirm();
  const isFramework = level === "framework";
  const [tab, setTab] = useState<"video" | "speech">(initialTab);
  const [media, setMedia] = useState<MediaMeta | null>(null);
  const [audioMode, setAudioMode] = useState<CustomAudioMode>(
    isFramework ? "donor" : existing?.audio_mode ?? "original",
  );
  const [hasSubtitles, setHasSubtitles] = useState<boolean>(existing?.has_subtitles ?? false);
  const [trimStartMs, setTrimStartMs] = useState<number>(existing?.trim_start_ms ?? 0);
  const [trimLengthMs, setTrimLengthMs] = useState<number>(() => {
    if (existing && existing.audio_mode === "original" && existing.trim_end_ms != null) {
      return Math.max(100, existing.trim_end_ms - existing.trim_start_ms);
    }
    return Math.max(100, Math.round(slotMs));
  });
  const [uploading, setUploading] = useState(false);
  const [saving, setSaving] = useState(false);
  const [removing, setRemoving] = useState(false);
  const [dragActive, setDragActive] = useState(false);
  const [error, setError] = useState("");
  const [showHint, setShowHint] = useState<boolean>(loadHintOpen);

  function toggleHint(next: boolean) {
    setShowHint(next);
    try {
      if (next) localStorage.removeItem(HINT_STORAGE_KEY);
      else localStorage.setItem(HINT_STORAGE_KEY, "1");
    } catch {
      // ignore storage errors
    }
  }
  const localUrlRef = useRef<string | null>(null);
  const uploadedDraftRef = useRef(false);
  const fileInputRef = useRef<HTMLInputElement>(null);
  const videoRef = useRef<HTMLVideoElement>(null);

  const revokeLocalUrl = () => {
    if (localUrlRef.current) {
      URL.revokeObjectURL(localUrlRef.current);
      localUrlRef.current = null;
    }
  };

  useEffect(() => {
    if (!open) return;
    setTab(hasSpeechTab ? initialTab : "video");
    setError("");
    setUploading(false);
    setSaving(false);
    setRemoving(false);
    uploadedDraftRef.current = false;
    revokeLocalUrl();
    if (existing) {
      setMedia({
        original_name: existing.original_name,
        duration_ms: existing.duration_ms,
        width: existing.width,
        height: existing.height,
        has_audio: existing.has_audio,
        size_bytes: existing.size_bytes,
        staged: false,
        previewUrl: playbackBase
          ? studio.customMediaUrl(playbackBase, sourceId, node.key, "video", false, existing.updated_at)
          : "",
      });
      setAudioMode(isFramework ? "donor" : existing.audio_mode);
      setHasSubtitles(existing.has_subtitles);
      setTrimStartMs(existing.trim_start_ms);
      setTrimLengthMs(
        existing.audio_mode === "original" && existing.trim_end_ms != null
          ? Math.max(100, existing.trim_end_ms - existing.trim_start_ms)
          : Math.max(100, Math.round(slotMs)),
      );
    } else {
      setMedia(null);
      setAudioMode(isFramework ? "donor" : "original");
      setHasSubtitles(false);
      setTrimStartMs(0);
      setTrimLengthMs(Math.max(100, Math.round(slotMs)));
    }
    return () => {
      revokeLocalUrl();
    };
  }, [open, sourceId, node.key, initialTab, isFramework, slotMs]);

  useEffect(() => {
    if (open && existing && media && !media.staged && !media.previewUrl && playbackBase) {
      setMedia(prev =>
        prev && !prev.staged
          ? {
              ...prev,
              previewUrl: studio.customMediaUrl(playbackBase, sourceId, node.key, "video", false, existing.updated_at),
            }
          : prev,
      );
    }
  }, [open, existing, media, playbackBase, sourceId, node.key]);

  const effectiveMode: CustomAudioMode = isFramework ? "donor" : audioMode;
  const donorMs = media?.duration_ms ?? 0;
  const rawRatio = slotMs > 0 && donorMs > 0 ? donorMs / slotMs : 1;
  const needsTrim = !!media && effectiveMode === "original" && rawRatio > 1.2 + 1e-6;
  const minTrimLen = Math.max(100, Math.round(slotMs));
  const maxTrimLen = Math.max(minTrimLen, Math.min(donorMs, Math.round(slotMs * 1.2)));
  const clampedTrimLen = needsTrim ? Math.min(maxTrimLen, Math.max(minTrimLen, trimLengthMs)) : donorMs;
  const maxTrimStart = needsTrim ? Math.max(0, donorMs - clampedTrimLen) : 0;
  const clampedTrimStart = needsTrim ? Math.min(maxTrimStart, Math.max(0, trimStartMs)) : 0;
  const trimEndMs = needsTrim ? clampedTrimStart + clampedTrimLen : null;
  const useMs = needsTrim ? clampedTrimLen : donorMs;
  const effectiveRatio = slotMs > 0 && useMs > 0 ? useMs / slotMs : 1;

  const validationIssue = useMemo(() => {
    if (!media) return "";
    if (isFramework && !media.has_audio) {
      return "框架替换素材必须包含可用音轨，请更换含音轨的视频";
    }
    if (effectiveMode === "donor" && !media.has_audio) {
      return "该视频缺少可用音轨，无法切换为「使用素材原声」";
    }
    if (effectiveMode === "original" && rawRatio < 0.8 - 1e-6) {
      return `素材过短（${fmtSec(donorMs)} < 最低 ${fmtSec(slotMs * 0.8)}），请重新裁切或切换为「使用素材原声」`;
    }
    return "";
  }, [media, isFramework, effectiveMode, rawRatio, donorMs, slotMs]);

  const speechLockedByDonor = !!media && effectiveMode === "donor";
  const hasVideoActive = !!media;

  async function handleFile(file: File | undefined) {
    if (!file) return;
    setUploading(true);
    setError("");
    try {
      const probe = await studio.uploadCustomReplace(sourceId, file, node.key, level);
      revokeLocalUrl();
      const objUrl = URL.createObjectURL(file);
      localUrlRef.current = objUrl;
      uploadedDraftRef.current = true;
      setMedia({
        original_name: probe.original_name,
        duration_ms: probe.duration_ms,
        width: probe.width,
        height: probe.height,
        has_audio: probe.has_audio,
        size_bytes: probe.size_bytes,
        staged: probe.staged,
        previewUrl: objUrl,
      });
      setAudioMode(isFramework ? "donor" : probe.default_audio_mode);
      setHasSubtitles(false);
      setTrimStartMs(probe.default_trim_start_ms);
      setTrimLengthMs(
        probe.default_trim_end_ms != null
          ? Math.max(100, probe.default_trim_end_ms - probe.default_trim_start_ms)
          : Math.max(100, Math.round(slotMs)),
      );
    } catch (e) {
      setError(e instanceof Error ? e.message : "视频上传失败，请重试");
    } finally {
      setUploading(false);
      if (fileInputRef.current) fileInputRef.current.value = "";
    }
  }

  async function handleCancel() {
    if (uploadedDraftRef.current) {
      uploadedDraftRef.current = false;
      try {
        await studio.deleteCustomReplace(sourceId, node.key, true);
      } catch {
        // Ignore cleanup errors on close
      }
    }
    revokeLocalUrl();
    onClose();
  }

  async function submitSave(overrideChildren = false) {
    if (!media || validationIssue || saving || uploading) return;
    setSaving(true);
    setError("");
    try {
      await studio.saveCustomReplace(sourceId, node.key, {
        audio_mode: effectiveMode,
        has_subtitles: effectiveMode === "original" ? hasSubtitles : false,
        trim_start_ms: needsTrim ? clampedTrimStart : 0,
        trim_end_ms: needsTrim ? trimEndMs : null,
        override_children: overrideChildren,
        apply_staged: media.staged,
      });
      uploadedDraftRef.current = false;
      revokeLocalUrl();
      onSaved();
      onClose();
    } catch (e) {
      if (e instanceof ApiError && e.status === 409 && e.message.includes("子镜头")) {
        const ok = await confirm({
          title: "覆盖子镜头的自定义替换？",
          message: "该槽位内已有子镜头设置了自定义替换，继续保存将覆盖并移除这些子镜头的自定义替换。",
          tone: "warning",
          confirmText: "确认覆盖",
        });
        if (ok) {
          setSaving(false);
          await submitSave(true);
          return;
        }
      } else {
        setError(e instanceof Error ? e.message : "保存失败，请重试");
      }
    } finally {
      setSaving(false);
    }
  }

  async function handleRemove() {
    if (!existing && !uploadedDraftRef.current) return;
    if (existing) {
      const ok = await confirm({
        title: "移除自定义替换画面？",
        message: "移除后将恢复自动匹配，并清理该临时替换视频文件。",
        tone: "warning",
        confirmText: "确认移除",
      });
      if (!ok) return;
    }
    setRemoving(true);
    setError("");
    try {
      await studio.deleteCustomReplace(sourceId, node.key, false);
      uploadedDraftRef.current = false;
      revokeLocalUrl();
      onSaved();
      onClose();
    } catch (e) {
      setError(e instanceof Error ? e.message : "移除失败，请重试");
    } finally {
      setRemoving(false);
    }
  }

  function scrubVideo(ms: number) {
    if (videoRef.current) {
      videoRef.current.currentTime = Math.max(0, ms / 1000);
    }
  }

  const busy = uploading || saving || removing;

  return (
    <Modal
      open={open}
      onClose={() => void handleCancel()}
      closeDisabled={busy}
      title={"编辑 " + label}
      subtitle={`${levelNames[level]} 原槽位 ${seconds(slotMs / 1000)}`}
      maxWidthClass="max-w-[580px]"
      footer={
        tab === "video" ? (
          <div className="flex flex-wrap items-center justify-between gap-2 py-1">
            <div>
              {existing && (
                <ModalButton
                  variant="secondary"
                  disabled={busy}
                  onClick={() => void handleRemove()}
                  className="!text-rose-400 hover:!bg-rose-500/10 !border-rose-500/30"
                >
                  <Trash2 size={14} />移除替换画面
                </ModalButton>
              )}
            </div>
            <ModalActions>
              <ModalButton onClick={() => void handleCancel()} disabled={busy}>
                取消
              </ModalButton>
              <ModalButton
                variant="primary"
                disabled={busy || !media || !!validationIssue}
                onClick={() => void submitSave(false)}
              >
                {saving ? <LoaderCircle size={14} className="animate-spin" /> : null}
                保存修改
              </ModalButton>
            </ModalActions>
          </div>
        ) : (
          <div className="flex flex-wrap items-center justify-between gap-2 py-1">
            <ModalButton
              variant="secondary"
              disabled={editor.locked || speechLockedByDonor || !node.lines?.length}
              onClick={() => {
                if (!editor.speech || !node.lines) return;
                for (const k of node.lines) {
                  const cue = editor.speech.cues[k];
                  if (cue) editor.change(cue, null, null);
                }
              }}
            >
              还原该镜口播
            </ModalButton>
            <ModalActions>
              <ModalButton onClick={() => void handleCancel()} disabled={busy}>
                关闭
              </ModalButton>
              {media && !validationIssue && (
                <ModalButton variant="primary" disabled={busy} onClick={() => void submitSave(false)}>
                  {saving ? <LoaderCircle size={14} className="animate-spin" /> : null}
                  保存修改
                </ModalButton>
              )}
            </ModalActions>
          </div>
        )
      }
    >
      <div className="space-y-4">
        <div className="flex gap-1 border-b border-[var(--border-subtle)]">
          <button
            type="button"
            className={`relative inline-flex items-center gap-1.5 px-3.5 py-2 text-sm font-medium border-b-2 transition-colors ${
              tab === "video"
                ? "border-emerald-400 text-[var(--text-main)]"
                : "border-transparent theme-text-muted hover:text-[var(--text-main)]"
            }`}
            onClick={() => setTab("video")}
          >
            <Film size={15} />
            替换画面
            {hasVideoActive && (
              <span className="size-1.5 rounded-full bg-emerald-400" aria-label="已选自定义素材" />
            )}
          </button>
          {hasSpeechTab && (
            <button
              type="button"
              className={`relative inline-flex items-center gap-1.5 px-3.5 py-2 text-sm font-medium border-b-2 transition-colors ${
                tab === "speech"
                  ? "border-[var(--accent-1)] text-[var(--text-main)]"
                  : "border-transparent theme-text-muted hover:text-[var(--text-main)]"
              }`}
              onClick={() => setTab("speech")}
            >
              <MessageSquareText size={15} />
              编辑口播
              {speechModified && !speechLockedByDonor && (
                <span className="size-1.5 rounded-full bg-[var(--accent-1)]" aria-label="口播已修改" />
              )}
              {speechLockedByDonor && <Lock size={12} className="theme-text-muted" />}
            </button>
          )}
          <button
            type="button"
            onClick={() => toggleHint(!showHint)}
            aria-expanded={showHint}
            className="ml-auto inline-flex items-center gap-1 px-2 py-1.5 text-xs theme-text-muted hover:text-[var(--text-main)] transition-colors cursor-pointer"
          >
            <CircleHelp size={14} />
            操作说明
          </button>
        </div>

        {showHint && (
          <div className="rounded-xl border border-[var(--border-subtle)] bg-[var(--surface-inset)] px-3.5 py-2.5 text-xs text-[var(--text-secondary)] leading-relaxed flex items-start gap-2.5">
            <ul className="flex-1 min-w-0 space-y-1">
              {tab === "video" ? (
                <>
                  <li><strong className="text-[var(--text-main)]">上传替换：</strong>拖入或选择本地视频，即可替换当前{levelNames[level]}的画面。</li>
                  <li><strong className="text-[var(--text-main)]">声音与时长：</strong>单镜/镜头组可切换「保留原片声」或「使用素材原声」；素材偏长时可拖动下方滑块截取片段。</li>
                  <li><strong className="text-[var(--text-main)]">保存与还原：</strong>点右下角「保存修改」生效；想恢复自动匹配，点左下角「移除替换画面」即可。</li>
                </>
              ) : (
                <>
                  <li><strong className="text-[var(--text-main)]">定位试听：</strong>点击任意一句口播，播放器会自动跳到对应的画面时间点。</li>
                  <li><strong className="text-[var(--text-main)]">修改文案：</strong>直接编辑文本框里的文字，生成时会自动重新配音合成。</li>
                  <li><strong className="text-[var(--text-main)]">一键还原：</strong>改错了可点左下角「还原该镜口播」；若画面选了「使用素材原声」，口播会锁定不可修改。</li>
                </>
              )}
            </ul>
            <button
              type="button"
              onClick={() => toggleHint(false)}
              title="收起操作说明"
              aria-label="收起操作说明"
              className="shrink-0 p-1 rounded-lg theme-text-muted hover:text-[var(--text-main)] hover:bg-[var(--surface-hover)] cursor-pointer"
            >
              <X size={13} />
            </button>
          </div>
        )}

        {tab === "video" ? (
          <div className="space-y-4">
            <input
              ref={fileInputRef}
              type="file"
              accept=".mp4,.mov,.m4v,.webm,.mkv,video/*"
              className="hidden"
              onChange={e => void handleFile(e.target.files?.[0])}
            />

            {!media ? (
              <button
                type="button"
                disabled={busy}
                onClick={() => fileInputRef.current?.click()}
                onDragOver={e => {
                  e.preventDefault();
                  setDragActive(true);
                }}
                onDragLeave={() => setDragActive(false)}
                onDrop={e => {
                  e.preventDefault();
                  setDragActive(false);
                  void handleFile(e.dataTransfer.files?.[0]);
                }}
                className={`w-full rounded-xl border-2 border-dashed p-8 text-center transition-colors ${
                  dragActive
                    ? "border-emerald-400 bg-emerald-500/10"
                    : "border-[var(--border-strong)] bg-[var(--surface)] hover:border-emerald-400/60"
                }`}
              >
                <div className="mx-auto mb-3 size-11 rounded-full bg-emerald-500/15 text-emerald-400 grid place-items-center">
                  {uploading ? <LoaderCircle size={22} className="animate-spin" /> : <UploadCloud size={22} />}
                </div>
                <p className="text-sm font-medium text-[var(--text-main)]">
                  {uploading ? "正在上传并探测视频信息…" : "拖拽预处理视频到此处，或点击选择文件"}
                </p>
                <p className="text-xs theme-text-muted mt-1.5">
                  支持 MP4 / MOV，仅用于当前方案替换，不进入原料库，不调用大模型/ASR
                </p>
              </button>
            ) : (
              <div className="rounded-xl border border-[var(--border-subtle)] bg-[var(--surface)] p-3 flex gap-3.5 items-start">
                <div className="relative w-[96px] aspect-[9/16] rounded-lg overflow-hidden bg-black shrink-0 border border-[var(--border-subtle)]">
                  {media.previewUrl ? (
                    <video
                      ref={videoRef}
                      src={media.previewUrl}
                      controls
                      playsInline
                      className="w-full h-full object-contain"
                    />
                  ) : (
                    <div className="w-full h-full grid place-items-center text-[10px] theme-text-muted">预览载入中</div>
                  )}
                  <span className="pointer-events-none absolute right-1 bottom-1 rounded bg-black/75 px-1.5 py-0.5 text-[10px] text-white tabular-nums">
                    {fmtSec(donorMs)}
                  </span>
                </div>

                <div className="min-w-0 flex-1 space-y-2">
                  <div className="flex items-start justify-between gap-2">
                    <p className="text-sm font-semibold text-[var(--text-main)] truncate" title={media.original_name}>
                      {media.original_name}
                    </p>
                    <button
                      type="button"
                      disabled={busy}
                      onClick={() => fileInputRef.current?.click()}
                      className="shrink-0 rounded-lg border border-[var(--border-strong)] px-2.5 py-1 text-xs hover:bg-[var(--surface-hover)] disabled:opacity-50"
                    >
                      {uploading ? "上传中…" : "更换视频"}
                    </button>
                  </div>

                  <div className="flex flex-wrap gap-1.5 text-xs tabular-nums">
                    <span className="rounded-md bg-[var(--bg-primary)] px-2 py-0.5 border border-[var(--border-subtle)]">
                      {media.width}×{media.height}
                    </span>
                    <span className="rounded-md bg-[var(--bg-primary)] px-2 py-0.5 border border-[var(--border-subtle)]">
                      {fmtSec(donorMs)}
                    </span>
                    <span
                      className={`rounded-md px-2 py-0.5 border ${
                        media.has_audio
                          ? "border-emerald-500/30 bg-emerald-500/10 text-emerald-400"
                          : "border-rose-500/30 bg-rose-500/10 text-rose-400"
                      }`}
                    >
                      {media.has_audio ? "含音轨" : "无音轨"}
                    </span>
                    {effectiveMode === "original" && (
                      <span
                        className={`rounded-md px-2 py-0.5 border ${
                          rawRatio < 0.8 - 1e-6
                            ? "border-rose-500/30 bg-rose-500/10 text-rose-400"
                            : needsTrim
                              ? "border-amber-500/30 bg-amber-500/10 text-amber-400"
                              : "border-emerald-500/30 bg-emerald-500/10 text-emerald-400"
                        }`}
                      >
                        {effectiveRatio.toFixed(2)}×
                      </span>
                    )}
                  </div>

                  {validationIssue ? (
                    <div className="flex items-start gap-1.5 rounded-lg border border-rose-500/35 bg-rose-500/10 px-2.5 py-2 text-xs text-rose-400">
                      <AlertCircle size={14} className="shrink-0 mt-0.5" />
                      <span>{validationIssue}</span>
                    </div>
                  ) : effectiveMode === "donor" ? (
                    <div className="flex items-start gap-1.5 rounded-lg border border-emerald-500/30 bg-emerald-500/10 px-2.5 py-2 text-xs text-emerald-400">
                      <CheckCircle2 size={14} className="shrink-0 mt-0.5" />
                      <span>
                        按素材自身原时长 {fmtSec(donorMs)} 播放，使用素材原声，不叠加原片旧字幕，后续时间轴自动顺延。
                      </span>
                    </div>
                  ) : needsTrim ? (
                    <div className="flex items-start gap-1.5 rounded-lg border border-amber-500/35 bg-amber-500/10 px-2.5 py-2 text-xs text-amber-400">
                      <AlertCircle size={14} className="shrink-0 mt-0.5" />
                      <span>
                        素材超长（{rawRatio.toFixed(2)}×），请在下方滑动选择裁切起点以匹配原槽位 {fmtSec(slotMs)}。
                      </span>
                    </div>
                  ) : (
                    <div className="flex items-start gap-1.5 rounded-lg border border-emerald-500/30 bg-emerald-500/10 px-2.5 py-2 text-xs text-emerald-400">
                      <CheckCircle2 size={14} className="shrink-0 mt-0.5" />
                      <span>
                        在安全变速区间（0.8×～1.2×）内，将自动微变速贴合 {fmtSec(slotMs)}。
                      </span>
                    </div>
                  )}
                </div>
              </div>
            )}

            <div className="space-y-2">
              <div className="flex items-center justify-between text-xs">
                <span className="font-medium text-[var(--text-main)]">音频模式</span>
                <span className="theme-text-muted">
                  {isFramework ? "框架替换强制使用素材原声" : "默认沿用原片原声"}
                </span>
              </div>
              <div className="grid grid-cols-2 rounded-xl border border-[var(--border-subtle)] bg-[var(--surface)] p-1 gap-1">
                <button
                  type="button"
                  disabled={isFramework || busy}
                  onClick={() => setAudioMode("original")}
                  className={`rounded-lg py-2 px-2 text-xs font-medium transition-colors disabled:opacity-40 disabled:cursor-not-allowed ${
                    effectiveMode === "original"
                      ? "bg-emerald-500/20 text-emerald-300 border border-emerald-500/40"
                      : "theme-text-muted hover:text-[var(--text-main)]"
                  }`}
                >
                  沿用原片原声（对齐时长）
                </button>
                <button
                  type="button"
                  disabled={busy}
                  onClick={() => setAudioMode("donor")}
                  className={`rounded-lg py-2 px-2 text-xs font-medium transition-colors disabled:opacity-40 ${
                    effectiveMode === "donor"
                      ? "bg-emerald-500/20 text-emerald-300 border border-emerald-500/40"
                      : "theme-text-muted hover:text-[var(--text-main)]"
                  }`}
                >
                  {isFramework && <Lock size={12} className="inline mr-1 -mt-0.5" />}
                  使用素材原声（原时长播放）
                </button>
              </div>
            </div>

            {effectiveMode === "original" && (
              <label className="flex items-center gap-2 text-xs text-[var(--text-main)] cursor-pointer select-none">
                <input
                  type="checkbox"
                  checked={hasSubtitles}
                  onChange={e => setHasSubtitles(e.target.checked)}
                  className="rounded accent-emerald-500 size-4"
                />
                <span>该素材已自带字幕（不叠加原片旧字幕）</span>
              </label>
            )}

            {needsTrim && media && (
              <div className="rounded-xl border border-amber-500/30 bg-amber-500/5 p-3 space-y-2.5 text-xs">
                <div className="flex items-center justify-between">
                  <span className="font-medium text-amber-300">裁切区间（超长 &gt; 1.2×）</span>
                  <span className="tabular-nums theme-text-muted">
                    {fmtSec(clampedTrimStart)} – {fmtSec(trimEndMs ?? donorMs)}（{effectiveRatio.toFixed(2)}×）
                  </span>
                </div>
                <div className="space-y-1">
                  <div className="flex justify-between theme-text-muted">
                    <span>裁切起点</span>
                    <span className="tabular-nums">{fmtSec(clampedTrimStart)}</span>
                  </div>
                  <input
                    type="range"
                    min={0}
                    max={maxTrimStart}
                    step={10}
                    value={clampedTrimStart}
                    onChange={e => {
                      const next = Number(e.target.value);
                      setTrimStartMs(next);
                      scrubVideo(next);
                    }}
                    className="w-full accent-amber-400"
                  />
                </div>
                <div className="space-y-1">
                  <div className="flex justify-between theme-text-muted">
                    <span>截取时长（1.0×～1.2× 微变速）</span>
                    <span className="tabular-nums">{fmtSec(clampedTrimLen)}</span>
                  </div>
                  <input
                    type="range"
                    min={minTrimLen}
                    max={maxTrimLen}
                    step={10}
                    value={clampedTrimLen}
                    onChange={e => {
                      const nextLen = Number(e.target.value);
                      setTrimLengthMs(nextLen);
                      if (clampedTrimStart + nextLen > donorMs) {
                        setTrimStartMs(Math.max(0, donorMs - nextLen));
                      }
                    }}
                    className="w-full accent-amber-400"
                  />
                </div>
              </div>
            )}

            {error && (
              <div role="alert" className="rounded-lg border border-rose-500/35 bg-rose-500/10 px-3 py-2 text-xs text-rose-400">
                {error}
              </div>
            )}
          </div>
        ) : (
          <div className="space-y-3">
            {speechLockedByDonor && (
              <div className="flex items-start gap-2 rounded-xl border border-indigo-500/35 bg-indigo-500/10 px-3 py-2.5 text-xs text-indigo-300">
                <Lock size={14} className="shrink-0 mt-0.5" />
                <span>已改用替换素材原声，原片口播稿不生效。如需恢复编辑原片口播，请切回「替换画面」改为「沿用原片原声」。</span>
              </div>
            )}
            <div className={speechLockedByDonor ? "opacity-45 pointer-events-none select-none" : ""}>
              {node.lines?.length ? (
                <SpeechRows keys={node.lines} editor={editor} seek={seekCue} />
              ) : (
                <p className="text-sm theme-text-muted py-6 text-center">该镜头无口播台词</p>
              )}
            </div>
            {error && (
              <div role="alert" className="rounded-lg border border-rose-500/35 bg-rose-500/10 px-3 py-2 text-xs text-rose-400">
                {error}
              </div>
            )}
          </div>
        )}
      </div>
    </Modal>
  );
}
