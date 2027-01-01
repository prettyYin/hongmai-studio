import { useCallback, useEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { CheckCheck, Eye, Megaphone, Pin, Plus, Trash2, X } from "lucide-react";
import { api } from "@/lib/api";
import { useAuth } from "@/lib/auth";
import { formatDateTime } from "@/lib/format";
import { PERMS } from "@/lib/permissions";
import { Modal, ModalActions, ModalButton } from "@/components/Modal";
import { useToast } from "@/components/Toast";
import { AnnouncementModal, type AnnouncementItem } from "@/components/AnnouncementModal";

export type { AnnouncementItem };

interface AnnouncementBellProps {
  blocked?: boolean;
  onPopupOpenChange?: (open: boolean) => void;
}

export function AnnouncementBell({ blocked = false, onPopupOpenChange }: AnnouncementBellProps) {
  const { can } = useAuth();
  const { showToast } = useToast();
  const canRead = can(PERMS.ANNOUNCEMENT_READ);
  const canCreate = can(PERMS.ANNOUNCEMENT_CREATE);
  const canDelete = can(PERMS.ANNOUNCEMENT_DELETE);

  const [open, setOpen] = useState(false);
  const [tab, setTab] = useState<"announcement" | "changelog">("announcement");
  const [items, setItems] = useState<AnnouncementItem[]>([]);
  const [unreadCount, setUnreadCount] = useState(0);
  const [loading, setLoading] = useState(false);

  // Popup modal state (auto popup on unread popup-enabled items, or single-item reader)
  const [popupItems, setPopupItems] = useState<AnnouncementItem[]>([]);
  const [readerItem, setReaderItem] = useState<AnnouncementItem | null>(null);

  // Standalone compose modal state
  const [composeOpen, setComposeOpen] = useState(false);
  const [previewOpen, setPreviewOpen] = useState(false);
  const [title, setTitle] = useState("");
  const [content, setContent] = useState("");
  const [category, setCategory] = useState<"announcement" | "changelog">("announcement");
  const [version, setVersion] = useState("");
  const [isPinned, setIsPinned] = useState(false);
  const [popupEnabled, setPopupEnabled] = useState(true);
  const [submitting, setSubmitting] = useState(false);

  const btnRef = useRef<HTMLButtonElement | null>(null);
  const panelRef = useRef<HTMLDivElement | null>(null);
  const popupActiveRef = useRef(false);

  useEffect(() => {
    const isAnyPopupOpen = popupItems.length > 0;
    popupActiveRef.current = isAnyPopupOpen;
    onPopupOpenChange?.(isAnyPopupOpen);
  }, [popupItems, onPopupOpenChange]);

  const fetchUnreadAndPopup = useCallback(async () => {
    if (!canRead) return;
    try {
      const unreadRes = await api.get<{ unread_count: number }>("/api/v1/announcements/unread-count");
      setUnreadCount(unreadRes.unread_count || 0);
    } catch {
      // ignore
    }
    if (blocked || popupActiveRef.current) return;
    try {
      const pending = await api.get<AnnouncementItem[]>("/api/v1/announcements/pending-popup");
      if (Array.isArray(pending) && pending.length > 0 && !popupActiveRef.current) {
        setPopupItems(pending);
      }
    } catch {
      // ignore
    }
  }, [canRead, blocked]);

  const fetchList = useCallback(async () => {
    if (!canRead) return;
    setLoading(true);
    try {
      const res = await api.get<{ items: AnnouncementItem[]; unread_count: number }>(
        "/api/v1/announcements"
      );
      setItems(res.items || []);
      setUnreadCount(res.unread_count || 0);
    } catch {
      // ignore
    } finally {
      setLoading(false);
    }
  }, [canRead]);

  useEffect(() => {
    void fetchUnreadAndPopup();
    const timer = window.setInterval(() => void fetchUnreadAndPopup(), 60_000);
    return () => window.clearInterval(timer);
  }, [fetchUnreadAndPopup]);

  useEffect(() => {
    if (!open) return;
    void fetchList();
    const onDocDown = (e: MouseEvent) => {
      const target = e.target as Node;
      if (btnRef.current?.contains(target) || panelRef.current?.contains(target)) return;
      setOpen(false);
    };
    document.addEventListener("mousedown", onDocDown);
    return () => document.removeEventListener("mousedown", onDocDown);
  }, [open, fetchList]);

  const handleCloseAutoPopup = async () => {
    const ids = popupItems.map((it) => it.id);
    setPopupItems([]);
    if (ids.length === 0) return;
    try {
      await api.post("/api/v1/announcements/read-batch", { ids });
      setItems((prev) =>
        prev.map((it) => (ids.includes(it.id) ? { ...it, is_read: true } : it))
      );
      const unreadRes = await api.get<{ unread_count: number }>("/api/v1/announcements/unread-count");
      setUnreadCount(unreadRes.unread_count || 0);
    } catch {
      // ignore
    }
  };

  const handleMarkRead = async (id: number) => {
    try {
      await api.post(`/api/v1/announcements/${id}/read`, {});
      setItems((prev) => prev.map((it) => (it.id === id ? { ...it, is_read: true } : it)));
      setUnreadCount((c) => Math.max(0, c - 1));
    } catch {
      // ignore
    }
  };

  const handleMarkAllRead = async () => {
    try {
      await api.post("/api/v1/announcements/read-all", {});
      setItems((prev) => prev.map((it) => ({ ...it, is_read: true })));
      setUnreadCount(0);
    } catch {
      // ignore
    }
  };

  const handleOpenItem = (item: AnnouncementItem) => {
    if (!item.is_read) {
      void handleMarkRead(item.id);
    }
    setOpen(false);
    setReaderItem({ ...item, is_read: true });
  };

  const resetComposeForm = () => {
    setTitle("");
    setContent("");
    setVersion("");
    setIsPinned(false);
    setPopupEnabled(true);
    setPreviewOpen(false);
  };

  const handleCreate = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!title.trim() || !content.trim()) {
      showToast("请填写标题和正文内容", "warning");
      return;
    }
    setSubmitting(true);
    try {
      await api.post("/api/v1/announcements", {
        title: title.trim(),
        content: content.trim(),
        category,
        version: category === "changelog" ? version.trim() || null : null,
        is_pinned: isPinned,
        popup_enabled: popupEnabled,
      });
      showToast(category === "changelog" ? "版本更新日志已发布" : "站内公告已发布", "success");
      const targetTab = category;
      resetComposeForm();
      setComposeOpen(false);
      setTab(targetTab);
      await fetchList();
    } catch (err) {
      showToast(err instanceof Error ? err.message : "发布失败", "error");
    } finally {
      setSubmitting(false);
    }
  };

  const handleDelete = async (id: number) => {
    try {
      await api.delete(`/api/v1/announcements/${id}`);
      setItems((prev) => prev.filter((it) => it.id !== id));
      showToast("已删除", "success");
    } catch (err) {
      showToast(err instanceof Error ? err.message : "删除失败", "error");
    }
  };

  const draftPreviewItem: AnnouncementItem = {
    id: 0,
    title: title.trim(),
    content: content,
    category,
    version: category === "changelog" ? version.trim() || null : null,
    is_pinned: isPinned,
    popup_enabled: popupEnabled,
    is_read: false,
    created_at: new Date().toISOString(),
    updated_at: new Date().toISOString(),
  };

  const filtered = items.filter((it) => it.category === tab);

  if (!canRead) {
    return null;
  }

  return (
    <>
      <button
        ref={btnRef}
        type="button"
        onClick={() => setOpen((v) => !v)}
        className="relative p-2 rounded-xl border border-[var(--border-subtle)] bg-[var(--surface)] hover:bg-[var(--surface-hover)] text-[var(--text-secondary)] hover:text-[var(--text-main)] transition cursor-pointer"
        aria-label="公告"
        title="站内公告与版本更新日志"
      >
        <Megaphone className="w-4 h-4" />
        {unreadCount > 0 && (
          <span className="absolute -top-1 -right-1 min-w-[16px] h-4 px-1 rounded-full bg-rose-500 text-white text-[10px] font-bold flex items-center justify-center">
            {unreadCount > 99 ? "99+" : unreadCount}
          </span>
        )}
      </button>

      {open &&
        createPortal(
          <div
            ref={panelRef}
            className="fixed top-[68px] right-4 sm:right-20 z-[1000] w-[calc(100vw-2rem)] sm:w-[440px] max-h-[80vh] flex flex-col rounded-2xl border border-[var(--border-strong)] bg-[var(--modal-bg)] shadow-2xl overflow-hidden"
          >
            <div className="px-4 py-3 border-b border-[var(--border-subtle)] flex items-center justify-between gap-2">
              <div className="flex items-center gap-2">
                <Megaphone className="w-4 h-4 text-[var(--accent-1)]" />
                <span className="text-sm font-bold text-[var(--text-main)]">公告与更新日志</span>
              </div>
              <div className="flex items-center gap-1.5">
                {canCreate && (
                  <button
                    type="button"
                    onClick={() => {
                      setOpen(false);
                      setCategory(tab);
                      setComposeOpen(true);
                    }}
                    className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg theme-btn-primary text-[11px] font-semibold cursor-pointer"
                  >
                    <Plus className="w-3 h-3" />
                    发布
                  </button>
                )}
                {unreadCount > 0 && (
                  <button
                    type="button"
                    onClick={() => void handleMarkAllRead()}
                    className="inline-flex items-center gap-1 px-2 py-1 rounded-lg theme-btn-secondary text-[11px] cursor-pointer"
                  >
                    <CheckCheck className="w-3 h-3" />
                    全部已读
                  </button>
                )}
                <button
                  type="button"
                  onClick={() => setOpen(false)}
                  aria-label="关闭公告列表"
                  className="p-1 rounded-lg text-[var(--text-muted)] hover:text-[var(--text-main)] cursor-pointer"
                >
                  <X className="w-4 h-4" />
                </button>
              </div>
            </div>

            <div className="px-4 pt-2.5 flex items-center gap-2 border-b border-[var(--border-subtle)]">
              {[
                { id: "announcement" as const, label: "系统公告" },
                { id: "changelog" as const, label: "版本更新日志" },
              ].map((t) => (
                <button
                  key={t.id}
                  type="button"
                  onClick={() => setTab(t.id)}
                  className={`pb-2 px-1 text-xs font-semibold border-b-2 transition cursor-pointer ${
                    tab === t.id
                      ? "border-[var(--accent-1)] text-[var(--text-main)]"
                      : "border-transparent text-[var(--text-muted)] hover:text-[var(--text-secondary)]"
                  }`}
                >
                  {t.label}
                </button>
              ))}
            </div>

            <div className="flex-1 overflow-y-auto p-3 space-y-2.5">
              {loading ? (
                <div className="py-8 text-center text-xs text-[var(--text-muted)]">加载中...</div>
              ) : filtered.length === 0 ? (
                <div className="py-8 text-center text-xs text-[var(--text-muted)]">
                  暂无{tab === "changelog" ? "版本更新日志" : "系统公告"}
                </div>
              ) : (
                filtered.map((item) => (
                  <div
                    key={item.id}
                    onClick={() => handleOpenItem(item)}
                    className={`p-3 rounded-xl border transition space-y-1.5 cursor-pointer hover:border-[var(--accent-1)]/50 ${
                      item.is_read
                        ? "border-[var(--border-subtle)] bg-[var(--surface)]"
                        : "border-[var(--accent-1)]/40 bg-[var(--accent-1)]/5"
                    }`}
                  >
                    <div className="flex items-start justify-between gap-2">
                      <div className="flex items-center gap-1.5 flex-wrap min-w-0">
                        {!item.is_read && (
                          <span className="w-2 h-2 rounded-full bg-rose-500 shrink-0" />
                        )}
                        {item.is_pinned && (
                          <Pin className="w-3 h-3 text-[var(--tone-amber-text)] shrink-0" />
                        )}
                        {item.version && (
                          <span className="px-1.5 py-0.5 rounded-full border badge-crimson text-[10px] font-mono font-semibold">
                            {item.version}
                          </span>
                        )}
                        <span className="text-xs font-bold text-[var(--text-main)] break-words">
                          {item.title}
                        </span>
                      </div>
                      {canDelete && (
                        <button
                          type="button"
                          onClick={(e) => {
                            e.stopPropagation();
                            void handleDelete(item.id);
                          }}
                          className="p-1 rounded text-[var(--text-muted)] hover:text-[var(--tone-rose-text)] cursor-pointer shrink-0"
                          title="删除"
                          aria-label="删除公告"
                        >
                          <Trash2 className="w-3.5 h-3.5" />
                        </button>
                      )}
                    </div>
                    <div className="text-xs text-[var(--text-secondary)] line-clamp-2 whitespace-pre-wrap leading-relaxed">
                      {item.content}
                    </div>
                    <div className="flex items-center justify-between text-[10px] text-[var(--text-muted)]">
                      <span>{formatDateTime(item.created_at)}</span>
                      <span className="text-[var(--accent-1)]">查看全文</span>
                    </div>
                  </div>
                ))
              )}
            </div>
          </div>,
          document.body
        )}

      {/* Standalone Wide Compose Modal (no lightweight syntax hints) */}
      {canCreate && (
        <Modal
          open={composeOpen}
          closeOnEscape={!previewOpen}
          closeDisabled={submitting}
          onClose={() => {
            setComposeOpen(false);
            setPreviewOpen(false);
          }}
          title="发布公告 / 更新日志"
          maxWidthClass="max-w-2xl"
          footer={
            <div className="flex flex-wrap items-center justify-between gap-2 py-1">
              <ModalButton
                variant="secondary"
                disabled={submitting || (!title.trim() && !content.trim())}
                onClick={() => setPreviewOpen(true)}
              >
                <Eye className="w-4 h-4" />
                预览弹窗
              </ModalButton>
              <ModalActions>
                <ModalButton
                  disabled={submitting}
                  onClick={() => {
                    setComposeOpen(false);
                    setPreviewOpen(false);
                  }}
                >
                  取消
                </ModalButton>
                <ModalButton
                  variant="primary"
                  type="submit"
                  form="announcement-compose-form"
                  disabled={submitting}
                >
                  {submitting ? "发布中..." : "确认发布"}
                </ModalButton>
              </ModalActions>
            </div>
          }
        >
          <form
            id="announcement-compose-form"
            onSubmit={(e) => void handleCreate(e)}
            className="space-y-4"
          >
            <div className="flex flex-wrap items-center gap-3">
              <select
                aria-label="公告分类"
                value={category}
                onChange={(e) => setCategory(e.target.value as "announcement" | "changelog")}
                className="h-9 px-3 rounded-xl theme-select text-sm cursor-pointer"
              >
                <option value="announcement">系统公告</option>
                <option value="changelog">版本更新日志</option>
              </select>
              {category === "changelog" && (
                <input
                  type="text"
                  aria-label="版本号"
                  value={version}
                  onChange={(e) => setVersion(e.target.value)}
                  placeholder="版本号，如 v2.0.0"
                  className="w-40 h-9 px-3 rounded-xl theme-input text-sm font-mono"
                />
              )}
              <div className="flex items-center gap-4 ml-auto">
                <label className="inline-flex items-center gap-1.5 text-sm text-[var(--text-main)] cursor-pointer select-none">
                  <input
                    type="checkbox"
                    checked={popupEnabled}
                    onChange={(e) => setPopupEnabled(e.target.checked)}
                    className="size-4 accent-[var(--accent-1)]"
                  />
                  弹窗提醒用户
                </label>
                <label className="inline-flex items-center gap-1.5 text-sm text-[var(--text-secondary)] cursor-pointer select-none">
                  <input
                    type="checkbox"
                    checked={isPinned}
                    onChange={(e) => setIsPinned(e.target.checked)}
                    className="size-4 accent-[var(--accent-1)]"
                  />
                  置顶
                </label>
              </div>
            </div>

            <div>
              <label className="block text-sm font-medium text-[var(--text-main)] mb-1.5">
                标题
              </label>
              <input
                type="text"
                value={title}
                onChange={(e) => setTitle(e.target.value)}
                placeholder="请输入公告或更新日志标题"
                className="w-full h-10 px-3.5 rounded-xl theme-input text-sm"
              />
            </div>

            <div>
              <label className="block text-sm font-medium text-[var(--text-main)] mb-1.5">
                正文内容
              </label>
              <textarea
                value={content}
                onChange={(e) => setContent(e.target.value)}
                rows={11}
                placeholder="请输入公告或更新日志正文内容..."
                className="w-full min-h-[260px] px-3.5 py-2.5 rounded-xl theme-input text-sm leading-relaxed resize-y"
              />
            </div>
          </form>
        </Modal>
      )}

      {/* Auto Popup for Unread Popup-Enabled Announcements */}
      <AnnouncementModal
        open={popupItems.length > 0 && !blocked && !composeOpen && !previewOpen && !readerItem}
        items={popupItems}
        onClose={() => void handleCloseAutoPopup()}
      />

      {/* Single Item Reader Modal (opened from top-right dropdown) */}
      <AnnouncementModal
        open={Boolean(readerItem)}
        items={readerItem ? [readerItem] : []}
        readerMode
        onClose={() => setReaderItem(null)}
      />

      {/* Live Preview Modal inside Compose Flow */}
      <AnnouncementModal
        open={composeOpen && previewOpen}
        items={[draftPreviewItem]}
        previewMode
        onClose={() => setPreviewOpen(false)}
      />
    </>
  );
}
