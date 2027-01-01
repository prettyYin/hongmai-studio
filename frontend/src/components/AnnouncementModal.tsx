import { useEffect, useState, type ReactNode } from "react";
import { createPortal } from "react-dom";
import { AnimatePresence, motion } from "framer-motion";
import { ChevronLeft, ChevronRight, Megaphone, Pin, Sparkles, X } from "lucide-react";
import { formatDateTime } from "@/lib/format";

export interface AnnouncementItem {
  id: number;
  title: string;
  content: string;
  category: "announcement" | "changelog" | string;
  version?: string | null;
  is_pinned: boolean;
  popup_enabled?: boolean;
  is_read: boolean;
  created_by?: number | null;
  created_at: string;
  updated_at: string;
}

interface AnnouncementModalProps {
  open: boolean;
  items: AnnouncementItem[];
  initialIndex?: number;
  previewMode?: boolean;
  readerMode?: boolean;
  onClose: () => void;
}

function renderInlineBold(text: string, keyPrefix: string): ReactNode[] {
  const parts = text.split(/(\*\*[^*]+\*\*)/g);
  return parts.map((part, idx) => {
    if (part.startsWith("**") && part.endsWith("**") && part.length > 4) {
      return (
        <strong key={`${keyPrefix}-${idx}`} className="font-semibold text-[var(--text-main)]">
          {part.slice(2, -2)}
        </strong>
      );
    }
    return <span key={`${keyPrefix}-${idx}`}>{part}</span>;
  });
}

function renderStructuredContent(content: string, accentColor: string): ReactNode {
  const lines = content.replace(/\r\n/g, "\n").split("\n");
  const blocks: ReactNode[] = [];
  let listItems: string[] = [];

  const flushList = (key: string) => {
    if (!listItems.length) return;
    const current = listItems;
    listItems = [];
    blocks.push(
      <ul key={key} className="space-y-2.5">
        {current.map((entry, idx) => {
          const sep = entry.indexOf("：");
          const hasLead = sep > 0 && sep <= 20 && !entry.includes("**");
          return (
            <li
              key={`${key}-${idx}`}
              className="flex items-start gap-2.5 text-sm leading-relaxed text-[var(--text-secondary)]"
            >
              <span
                className="mt-[9px] size-1.5 rounded-full shrink-0"
                style={{ backgroundColor: accentColor }}
                aria-hidden="true"
              />
              <span className="min-w-0 break-words">
                {hasLead ? (
                  <>
                    <strong className="font-semibold text-[var(--text-main)]">
                      {entry.slice(0, sep + 1)}
                    </strong>
                    {renderInlineBold(entry.slice(sep + 1), `${key}-${idx}-rest`)}
                  </>
                ) : (
                  renderInlineBold(entry, `${key}-${idx}`)
                )}
              </span>
            </li>
          );
        })}
      </ul>
    );
  };

  lines.forEach((rawLine, idx) => {
    const trimmed = rawLine.trim();
    if (!trimmed) {
      flushList(`list-${idx}`);
      return;
    }

    // Bullet item: "- ", "* ", "• ", "1. ", "2、"
    const bulletMatch = trimmed.match(/^(?:[-*•]\s+|\d+[.、]\s+)(.+)$/);
    if (bulletMatch) {
      listItems.push(bulletMatch[1].trim());
      return;
    }

    flushList(`list-before-${idx}`);

    // Section heading: "### ...", "## ...", or Chinese numbered "一、..."
    const headingMatch = trimmed.match(/^#{2,3}\s+(.+)$/);
    const cnHeadingMatch = trimmed.match(/^([一二三四五六七八九十]+、.+)$/);
    if (headingMatch || cnHeadingMatch) {
      const headingText = (headingMatch?.[1] || cnHeadingMatch?.[1] || trimmed).trim();
      blocks.push(
        <h4
          key={`h-${idx}`}
          className="flex items-center gap-2 text-[14.5px] font-bold text-[var(--text-main)] pt-1"
        >
          <span
            className="w-1 h-4 rounded-full shrink-0"
            style={{ backgroundColor: accentColor }}
            aria-hidden="true"
          />
          <span>{headingText}</span>
        </h4>
      );
      return;
    }

    blocks.push(
      <p
        key={`p-${idx}`}
        className="text-sm leading-relaxed text-[var(--text-secondary)] whitespace-pre-wrap break-words"
      >
        {renderInlineBold(trimmed, `p-${idx}`)}
      </p>
    );
  });

  flushList("list-end");
  return blocks;
}

export function AnnouncementModal({
  open,
  items,
  initialIndex = 0,
  previewMode = false,
  readerMode = false,
  onClose,
}: AnnouncementModalProps) {
  const [index, setIndex] = useState(initialIndex);

  useEffect(() => {
    if (open) {
      setIndex(Math.min(Math.max(0, initialIndex), Math.max(0, items.length - 1)));
    }
  }, [open, initialIndex, items.length]);

  useEffect(() => {
    if (!open) return;
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        e.preventDefault();
        e.stopPropagation();
        onClose();
      } else if (e.key === "ArrowLeft" && items.length > 1) {
        setIndex((i) => Math.max(0, i - 1));
      } else if (e.key === "ArrowRight" && items.length > 1) {
        setIndex((i) => Math.min(items.length - 1, i + 1));
      }
    };
    window.addEventListener("keydown", onKeyDown, true);
    return () => window.removeEventListener("keydown", onKeyDown, true);
  }, [open, items.length, onClose]);

  if (!open || items.length === 0 || typeof document === "undefined") {
    return null;
  }

  const current = items[Math.min(index, items.length - 1)];
  const isChangelog = current.category === "changelog";
  const heroGradient = isChangelog
    ? "linear-gradient(128deg, #c80b2d 0%, #e91037 52%, #f43f5e 100%)"
    : "linear-gradient(128deg, #1d4ed8 0%, #0284c7 62%, #0ea5e9 100%)";
  const accentColor = isChangelog ? "#e91037" : "#0284c7";
  const versionTextColor = isChangelog ? "#bd0927" : "#0369a1";
  const zIndexClass = previewMode ? "z-[1200]" : "z-[1100]";

  const ctaLabel = previewMode ? "关闭预览" : readerMode ? "关闭" : "我知道了";
  const footerHint = previewMode
    ? "当前为发布预览，普通用户首次进入页面将看到此弹窗"
    : readerMode
    ? "已存档在右上角「公告」中，可随时查阅"
    : "关闭后可随时在右上角「公告」中回看全文";

  const subMeta = previewMode
    ? "预览效果 · 尚未正式发布"
    : readerMode
    ? `发布于 ${formatDateTime(current.created_at)}`
    : `发布于 ${formatDateTime(current.created_at)} · 仅首次进入弹出一次`;

  const content = (
    <AnimatePresence>
      <motion.div
        initial={{ opacity: 0 }}
        animate={{ opacity: 1 }}
        exit={{ opacity: 0 }}
        className={`fixed inset-0 ${zIndexClass} flex items-center justify-center p-4 bg-black/45 backdrop-blur-[5px]`}
        onClick={onClose}
      >
        <motion.div
          role="dialog"
          aria-modal="true"
          aria-label={current.title}
          initial={{ opacity: 0, scale: 0.94, y: 14 }}
          animate={{ opacity: 1, scale: 1, y: 0 }}
          exit={{ opacity: 0, scale: 0.95, y: 10 }}
          transition={{ type: "spring", stiffness: 320, damping: 28 }}
          onClick={(e) => e.stopPropagation()}
          className="w-full max-w-[640px] max-h-[88dvh] flex flex-col rounded-[22px] overflow-hidden bg-[var(--modal-bg)] border border-[var(--border-strong)] shadow-2xl"
        >
          {/* Brand Gradient Hero Header */}
          <div
            className="relative shrink-0 px-6 sm:px-7 pt-6 pb-5 text-white overflow-hidden"
            style={{ background: heroGradient }}
          >
            <div
              className="pointer-events-none absolute -right-11 -top-14 w-52 h-52 rounded-full"
              style={{
                background: "radial-gradient(circle, rgba(255,255,255,0.24), transparent 68%)",
              }}
              aria-hidden="true"
            />
            <div
              className="pointer-events-none absolute right-16 -bottom-16 w-44 h-44 rounded-full"
              style={{
                background: "radial-gradient(circle, rgba(253,230,138,0.24), transparent 70%)",
              }}
              aria-hidden="true"
            />

            <div className="relative flex items-center gap-2 flex-wrap mb-3.5 pr-10">
              <span className="inline-flex items-center gap-1.5 px-2.5 py-0.5 rounded-full bg-white/20 border border-white/30 text-xs font-semibold">
                {isChangelog ? <Sparkles className="w-3.5 h-3.5" /> : <Megaphone className="w-3.5 h-3.5" />}
                {isChangelog ? "版本更新日志" : "系统公告"}
              </span>
              {current.version && (
                <span
                  className="px-2.5 py-0.5 rounded-full bg-white text-xs font-mono font-bold shadow-sm"
                  style={{ color: versionTextColor }}
                >
                  {current.version}
                </span>
              )}
              {current.is_pinned && (
                <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full bg-amber-300/25 border border-amber-200/50 text-amber-50 text-[11px] font-semibold">
                  <Pin className="w-3 h-3" />
                  置顶
                </span>
              )}
              {previewMode && (
                <span className="px-2 py-0.5 rounded-full bg-black/25 border border-white/25 text-white/95 text-[11px] font-semibold">
                  预览效果
                </span>
              )}
            </div>

            <button
              type="button"
              onClick={onClose}
              aria-label="关闭"
              title="关闭"
              className="absolute right-5 top-5 size-8 rounded-[10px] bg-white/15 hover:bg-white/25 border border-white/25 text-white grid place-items-center transition-colors cursor-pointer"
            >
              <X className="w-4 h-4" />
            </button>

            <h3 className="relative text-xl sm:text-[22px] font-bold leading-snug tracking-tight break-words">
              {current.title || "（未填写标题）"}
            </h3>
            <p className="relative mt-1.5 text-xs text-white/85 tabular-nums">{subMeta}</p>
          </div>

          {/* Structured Content Body */}
          <div className="flex-1 min-h-0 overflow-y-auto px-6 sm:px-7 py-6 space-y-3.5">
            {current.content.trim() ? (
              renderStructuredContent(current.content, accentColor)
            ) : (
              <p className="text-sm theme-text-muted">（未填写正文内容）</p>
            )}
          </div>

          {/* Footer */}
          <div className="shrink-0 px-6 sm:px-7 py-4 border-t border-[var(--border-subtle)] bg-[var(--surface-inset)] flex flex-wrap items-center gap-3">
            <span className="inline-flex items-center gap-1.5 text-xs text-[var(--text-muted)] mr-auto">
              <Megaphone className="w-3.5 h-3.5 shrink-0" />
              {footerHint}
            </span>

            {items.length > 1 && (
              <div className="inline-flex items-center gap-1.5">
                <button
                  type="button"
                  aria-label="上一条"
                  disabled={index <= 0}
                  onClick={() => setIndex((i) => Math.max(0, i - 1))}
                  className="size-8 rounded-lg border border-[var(--border-strong)] bg-[var(--surface)] grid place-items-center text-[var(--text-main)] disabled:opacity-35 enabled:cursor-pointer enabled:hover:bg-[var(--surface-hover)]"
                >
                  <ChevronLeft className="w-4 h-4" />
                </button>
                <span className="min-w-10 text-center text-xs font-semibold tabular-nums text-[var(--text-secondary)]">
                  {index + 1} / {items.length}
                </span>
                <button
                  type="button"
                  aria-label="下一条"
                  disabled={index >= items.length - 1}
                  onClick={() => setIndex((i) => Math.min(items.length - 1, i + 1))}
                  className="size-8 rounded-lg border border-[var(--border-strong)] bg-[var(--surface)] grid place-items-center text-[var(--text-main)] disabled:opacity-35 enabled:cursor-pointer enabled:hover:bg-[var(--surface-hover)]"
                >
                  <ChevronRight className="w-4 h-4" />
                </button>
              </div>
            )}

            <button
              type="button"
              onClick={onClose}
              style={{ backgroundColor: accentColor }}
              className="h-9 px-6 rounded-[10px] text-white text-sm font-semibold shadow-sm hover:brightness-105 active:scale-[0.98] transition cursor-pointer"
            >
              {ctaLabel}
            </button>
          </div>
        </motion.div>
      </motion.div>
    </AnimatePresence>
  );

  return createPortal(content, document.body);
}
