import React, { useEffect, useMemo, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { useNavigate } from "react-router-dom";
import {
  Camera,
  ChevronDown,
  KeyRound,
  LogOut,
  Shield,
  Trash2,
  User as UserIcon,
} from "lucide-react";
import { Modal, ModalFormActions } from "@/components/Modal";
import { PasswordInput } from "@/components/PasswordInput";
import { useToast } from "@/components/Toast";
import { UserAvatar } from "@/components/UserAvatar";
import { useAuth } from "@/lib/auth";
import { evaluatePasswordStrength } from "@/lib/passwordStrength";

const ROLE_LABELS: Record<string, string> = {
  super_admin: "超级管理员",
  operations_manager: "运营主管",
  operation_specialist: "运营专员",
  viewer: "只读访客",
};

const MAX_AVATAR_BYTES = 2 * 1024 * 1024;
const ALLOWED_TYPES = new Set(["image/png", "image/jpeg", "image/webp"]);

export function UserProfileMenu({ compact = false, onTour }: { compact?: boolean; onTour?: () => void }) {
  const {
    user,
    isPureViewer,
    logout,
    updateProfile,
    uploadAvatar,
    deleteAvatar,
    changePassword,
  } = useAuth();
  const { showToast } = useToast();
  const navigate = useNavigate();

  const triggerRef = useRef<HTMLButtonElement | null>(null);
  const menuRef = useRef<HTMLDivElement | null>(null);
  const fileInputRef = useRef<HTMLInputElement | null>(null);

  const [menuOpen, setMenuOpen] = useState(false);
  const [menuPos, setMenuPos] = useState<{ top: number; right: number }>({
    top: 56,
    right: 24,
  });

  const [profileOpen, setProfileOpen] = useState(false);
  const [displayNameInput, setDisplayNameInput] = useState("");
  const [savingName, setSavingName] = useState(false);
  const [uploadingAvatar, setUploadingAvatar] = useState(false);

  const [pwdOpen, setPwdOpen] = useState(false);
  const [oldPassword, setOldPassword] = useState("");
  const [newPassword, setNewPassword] = useState("");
  const [confirmPassword, setConfirmPassword] = useState("");
  const [pwdError, setPwdError] = useState<string | null>(null);
  const [savingPwd, setSavingPwd] = useState(false);

  const strength = useMemo(
    () => evaluatePasswordStrength(newPassword),
    [newPassword]
  );

  const updateMenuPosition = () => {
    const rect = triggerRef.current?.getBoundingClientRect();
    if (!rect) return;
    setMenuPos({
      top: Math.round(rect.bottom + 10),
      right: Math.max(8, window.innerWidth - rect.right),
    });
  };

  useEffect(() => {
    if (!menuOpen) return;
    updateMenuPosition();

    const handleClickOutside = (e: MouseEvent) => {
      const target = e.target as Node;
      if (
        menuRef.current &&
        !menuRef.current.contains(target) &&
        triggerRef.current &&
        !triggerRef.current.contains(target)
      ) {
        setMenuOpen(false);
      }
    };
    const handleEsc = (e: KeyboardEvent) => {
      if (e.key === "Escape") setMenuOpen(false);
    };
    window.addEventListener("mousedown", handleClickOutside);
    window.addEventListener("keydown", handleEsc);
    window.addEventListener("resize", updateMenuPosition);
    return () => {
      window.removeEventListener("mousedown", handleClickOutside);
      window.removeEventListener("keydown", handleEsc);
      window.removeEventListener("resize", updateMenuPosition);
    };
  }, [menuOpen]);

  if (!user) return null;

  const openProfileModal = () => {
    if (isPureViewer) return;
    setMenuOpen(false);
    setDisplayNameInput(user.display_name || user.username);
    setProfileOpen(true);
  };

  const openPasswordModal = () => {
    if (isPureViewer) return;
    setMenuOpen(false);
    setOldPassword("");
    setNewPassword("");
    setConfirmPassword("");
    setPwdError(null);
    setPwdOpen(true);
  };

  const handleLogout = async () => {
    setMenuOpen(false);
    try {
      await logout();
      navigate("/login", { replace: true });
    } catch {
      showToast("退出未完成，请检查网络后重试", "error");
    }
  };

  const handleSaveDisplayName = async (e: React.FormEvent) => {
    e.preventDefault();
    const cleaned = displayNameInput.trim();
    if (!cleaned) {
      showToast("昵称不能为空", "warning");
      return;
    }
    setSavingName(true);
    try {
      await updateProfile(cleaned);
      showToast("个人昵称已更新", "success");
    } catch (err) {
      showToast(err instanceof Error ? err.message : "昵称更新失败", "error");
    } finally {
      setSavingName(false);
    }
  };

  const handleFileChange = async (e: React.ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0];
    e.target.value = "";
    if (!file) return;
    if (!ALLOWED_TYPES.has(file.type) && !/\.(png|jpe?g|webp)$/i.test(file.name)) {
      showToast("仅支持 PNG、JPG、JPEG、WEBP 格式图片", "warning");
      return;
    }
    if (file.size > MAX_AVATAR_BYTES) {
      showToast("头像文件大小不能超过 2MB", "warning");
      return;
    }
    setUploadingAvatar(true);
    try {
      await uploadAvatar(file);
      showToast("头像上传成功", "success");
    } catch (err) {
      showToast(err instanceof Error ? err.message : "头像上传失败", "error");
    } finally {
      setUploadingAvatar(false);
    }
  };

  const handleRemoveAvatar = async () => {
    setUploadingAvatar(true);
    try {
      await deleteAvatar();
      showToast("已恢复默认首字头像", "info");
    } catch (err) {
      showToast(err instanceof Error ? err.message : "移除头像失败", "error");
    } finally {
      setUploadingAvatar(false);
    }
  };

  const handleSavePassword = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!oldPassword) {
      setPwdError("请输入当前密码");
      return;
    }
    if (!newPassword) {
      setPwdError("请输入新密码");
      return;
    }
    if (!strength.isAcceptable) {
      setPwdError(
        "密码强度为「简单」，需达到「中等」及以上（至少8位且包含大小写字母、数字、特殊字符中的两类）"
      );
      return;
    }
    if (newPassword !== confirmPassword) {
      setPwdError("两次输入的新密码不一致");
      return;
    }
    setPwdError(null);
    setSavingPwd(true);
    try {
      await changePassword(newPassword, oldPassword);
      showToast("登录密码修改成功", "success");
      setPwdOpen(false);
    } catch (err) {
      setPwdError(err instanceof Error ? err.message : "密码修改失败");
    } finally {
      setSavingPwd(false);
    }
  };

  const roleNames = (user.roles || []).map((r) => ROLE_LABELS[r] || r);

  const dropdownPortal =
    menuOpen && typeof document !== "undefined"
      ? createPortal(
          <div
            ref={menuRef}
            style={{ top: menuPos.top, right: menuPos.right, maxHeight: window.innerHeight - menuPos.top - 12, overflowY: "auto" }}
            className="fixed z-[120] w-64 rounded-2xl bg-[var(--modal-bg)] border border-[var(--border-strong)] shadow-2xl overflow-hidden"
          >
            <div className="px-4 py-3.5 border-b border-[var(--border-subtle)] flex items-center gap-3">
              <UserAvatar
                avatarUrl={user.avatar_url}
                name={user.display_name || user.username}
                size="md"
              />
              <div className="min-w-0 flex-1">
                <div className="text-sm font-semibold text-[var(--text-main)] truncate">
                  {user.display_name || user.username}
                </div>
                <div className="text-[11px] text-[var(--text-muted)] truncate">
                  @{user.username}
                </div>
                {roleNames.length > 0 && (
                  <div className="flex flex-wrap gap-1 mt-1">
                    {roleNames.map((rn) => (
                      <span
                        key={rn}
                        className="inline-flex items-center px-1.5 py-0.5 rounded-md text-[10px] font-medium badge-violet"
                      >
                        {rn}
                      </span>
                    ))}
                  </div>
                )}
              </div>
            </div>

            <div className="p-1.5 space-y-0.5">
              {onTour && <button className="hm-mobile-guide w-full text-left px-3 py-2 rounded-xl text-sm"
                type="button" onClick={() => { setMenuOpen(false); onTour(); }}>新手引导</button>}
              {!isPureViewer && (
                <>
                  <button
                    type="button"
                    onClick={openProfileModal}
                    className="w-full flex items-center gap-2.5 px-3 py-2 rounded-xl text-xs font-medium text-[var(--text-main)] hover:bg-[var(--surface-hover)] transition cursor-pointer"
                  >
                    <UserIcon className="w-4 h-4 text-[var(--text-muted)]" />
                    <span>个人资料与头像</span>
                  </button>
                  <button
                    type="button"
                    onClick={openPasswordModal}
                    className="w-full flex items-center gap-2.5 px-3 py-2 rounded-xl text-xs font-medium text-[var(--text-main)] hover:bg-[var(--surface-hover)] transition cursor-pointer"
                  >
                    <KeyRound className="w-4 h-4 text-[var(--text-muted)]" />
                    <span>修改密码</span>
                  </button>
                  <div className="my-1 border-t border-[var(--border-subtle)]" />
                </>
              )}
              <button
                type="button"
                onClick={handleLogout}
                className="w-full flex items-center gap-2.5 px-3 py-2 rounded-xl text-xs font-medium text-[var(--tone-rose-text)] hover:bg-[var(--badge-rose-bg)] transition cursor-pointer"
              >
                <LogOut className="w-4 h-4" />
                <span>退出登录</span>
              </button>
            </div>
          </div>,
          document.body
        )
      : null;

  return (
    <>
      <button
        aria-label="个人菜单" aria-expanded={menuOpen} ref={triggerRef}
        type="button"
        onClick={() => setMenuOpen((v) => !v)}
        className="inline-flex items-center gap-2 pl-1.5 pr-2.5 py-1 rounded-full border border-[var(--border-subtle)] bg-[var(--surface-inset)] hover:bg-[var(--surface-hover)] transition cursor-pointer max-w-[180px]"
      >
        <UserAvatar
          avatarUrl={user.avatar_url}
          name={user.display_name || user.username}
          size="xs"
        />
        <span className={`text-xs font-medium text-[var(--text-main)] truncate ${compact ? "max-[480px]:sr-only" : ""}`}>
          {user.display_name || user.username}
        </span>
        <ChevronDown
          className={`w-3.5 h-3.5 text-[var(--text-muted)] shrink-0 transition-transform ${
            menuOpen ? "rotate-180" : ""
          }`}
        />
      </button>

      {dropdownPortal}
      <Modal open={profileOpen} title="个人资料" onClose={() => setProfileOpen(false)} maxWidthClass="max-w-md">
        <div className="space-y-6">
          {/* Avatar section */}
          <div className="flex items-center gap-4">
            <UserAvatar
              avatarUrl={user.avatar_url}
              name={user.display_name || user.username}
              size="xl"
            />
            <div className="space-y-2 flex-1 min-w-0">
              <div className="flex flex-wrap items-center gap-2">
                <input
                  ref={fileInputRef}
                  type="file"
                  accept="image/png,image/jpeg,image/webp"
                  className="hidden"
                  onChange={handleFileChange}
                />
                <button
                  type="button"
                  disabled={uploadingAvatar}
                  onClick={() => fileInputRef.current?.click()}
                  className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-xl theme-btn-primary text-xs font-semibold cursor-pointer disabled:opacity-50"
                >
                  <Camera className="w-3.5 h-3.5" />
                  {uploadingAvatar ? "上传中..." : "上传头像"}
                </button>
                {user.avatar_url && (
                  <button
                    type="button"
                    disabled={uploadingAvatar}
                    onClick={handleRemoveAvatar}
                    className="inline-flex items-center gap-1 px-2.5 py-1.5 rounded-xl theme-btn-secondary text-xs font-medium text-[var(--tone-rose-text)] cursor-pointer disabled:opacity-50"
                  >
                    <Trash2 className="w-3.5 h-3.5" />
                    移除
                  </button>
                )}
              </div>
              <p className="text-[11px] text-[var(--text-muted)]">
                支持 PNG / JPG / WEBP，大小不超过 2MB
              </p>
            </div>
          </div>

          {/* Display Name form */}
          <form onSubmit={handleSaveDisplayName} className="space-y-2">
            <label className="block text-xs font-medium text-[var(--text-muted)]">
              显示昵称
            </label>
            <div className="flex items-center gap-2">
              <input
                type="text"
                value={displayNameInput}
                onChange={(e) => setDisplayNameInput(e.target.value)}
                maxLength={64}
                placeholder="请输入显示昵称"
                className="min-w-0 flex-1 px-3.5 py-2 rounded-xl theme-input text-sm"
              />
              <button
                type="submit"
                disabled={savingName}
                className="px-4 py-2 rounded-xl theme-btn-primary text-xs font-semibold shrink-0 cursor-pointer disabled:opacity-50"
              >
                {savingName ? "保存中..." : "保存昵称"}
              </button>
            </div>
          </form>

          {/* Readonly details */}
          <div className="rounded-xl border border-[var(--border-subtle)] bg-[var(--surface-inset)] p-4 space-y-2.5 text-xs">
            <div className="flex items-center justify-between">
              <span className="text-[var(--text-muted)]">登录账号</span>
              <span className="font-mono text-[var(--text-main)]">
                {user.username}
              </span>
            </div>
            <div className="flex items-center justify-between">
              <span className="text-[var(--text-muted)]">所属角色</span>
              <span className="text-[var(--text-main)] font-medium">
                {roleNames.join("、") || "未分配"}
              </span>
            </div>
            <div className="flex items-center justify-between">
              <span className="text-[var(--text-muted)]">账号状态</span>
              <span className="inline-flex items-center px-2 py-0.5 rounded-full text-[11px] badge-emerald">
                {user.is_active ? "正常启用" : "已停用"}
              </span>
            </div>
            <div className="flex items-center justify-between">
              <span className="text-[var(--text-muted)] flex items-center gap-1">
                <Shield className="w-3.5 h-3.5" />
                已授权权限
              </span>
              <span className="text-[var(--text-main)] font-medium">
                {user.roles?.includes("super_admin")
                  ? "全部系统权限"
                  : `${user.permissions?.length || 0} 项`}
              </span>
            </div>
          </div>
        </div>
      </Modal>
      <Modal open={pwdOpen} title="修改登录密码" onClose={() => setPwdOpen(false)} maxWidthClass="max-w-md">
        <form onSubmit={handleSavePassword} className="space-y-4">
          <div>
            <label className="block text-xs font-medium text-[var(--text-muted)] mb-1.5">
              当前密码 *
            </label>
            <PasswordInput
              value={oldPassword}
              onChange={(e) => setOldPassword(e.target.value)}
              autoComplete="current-password"
              placeholder="请输入当前密码"
              inputClassName="px-3.5 py-2.5 rounded-xl theme-input text-sm"
            />
          </div>
          <div>
            <label className="block text-xs font-medium text-[var(--text-muted)] mb-1.5">
              新密码 *
            </label>
            <PasswordInput
              value={newPassword}
              onChange={(e) => setNewPassword(e.target.value)}
              autoComplete="new-password"
              placeholder="至少8位，含两类以上字符"
              inputClassName="px-3.5 py-2.5 rounded-xl theme-input text-sm"
            />
            {newPassword && (
              <p className="text-[11px] text-[var(--text-muted)] mt-1">
                密码强度：{strength.label}
              </p>
            )}
          </div>
          <div>
            <label className="block text-xs font-medium text-[var(--text-muted)] mb-1.5">
              确认新密码 *
            </label>
            <PasswordInput
              value={confirmPassword}
              onChange={(e) => setConfirmPassword(e.target.value)}
              autoComplete="new-password"
              placeholder="请再次输入新密码"
              inputClassName="px-3.5 py-2.5 rounded-xl theme-input text-sm"
            />
          </div>

          {pwdError && (
            <div className="rounded-xl border badge-rose px-3 py-2 text-xs">
              {pwdError}
            </div>
          )}

          <ModalFormActions onCancel={() => setPwdOpen(false)} submitDisabled={savingPwd}>
            {savingPwd ? "提交中..." : "确认修改"}
          </ModalFormActions>
        </form>
      </Modal>
    </>
  );
}
