import React, { useEffect } from "react";
import { createPortal } from "react-dom";
import { AnimatePresence, motion } from "framer-motion";
import { X } from "lucide-react";

interface ModalCloseProps {
  onClose: () => void;
  closeDisabled?: boolean;
  closeLabel?: string;
}

interface ModalHeaderProps extends ModalCloseProps {
  title: string;
  subtitle?: string;
}

interface ModalProps extends ModalHeaderProps {
  open: boolean;
  closeOnEscape?: boolean;
  maxWidthClass?: string;
  children: React.ReactNode;
  footer?: React.ReactNode;
  bodyRef?: React.RefObject<HTMLDivElement | null>;
}

export function ModalCloseButton({ onClose, closeLabel = "关闭弹窗", closeDisabled }: ModalCloseProps) {
  return (
    <button type="button" onClick={onClose} disabled={closeDisabled} aria-label={closeLabel} title={closeLabel}
      className="size-8 shrink-0 rounded-full border border-[var(--border-subtle)] bg-[var(--surface)] hover:bg-[var(--surface-hover)] grid place-items-center text-[var(--text-muted)] hover:text-[var(--text-main)] transition-colors cursor-pointer disabled:cursor-not-allowed disabled:opacity-50">
      <X size={16} aria-hidden />
    </button>
  );
}

export function ModalHeader({ title, subtitle, icon, ...close }: ModalHeaderProps & { icon?: React.ReactNode }) {
  return (
    <div className="flex shrink-0 items-start gap-3 px-6 py-2.5 border-b border-[var(--border-subtle)]">
      {icon}
      <div className="flex-1 min-w-0 max-h-[30dvh] overflow-y-auto overscroll-contain wrap-anywhere">
        <h3 className="text-lg leading-8 font-bold text-[var(--text-main)]">{title}</h3>
        {subtitle && <p className="text-xs text-[var(--text-muted)] mt-0.5">{subtitle}</p>}
      </div>
      <ModalCloseButton {...close} />
    </div>
  );
}

export function ModalBody({ children, bodyRef }: Pick<ModalProps, "children" | "bodyRef">) {
  return <div ref={bodyRef} className="min-h-0 px-6 pt-4 pb-6 overflow-y-auto overscroll-contain text-[var(--text-main)]">{children}</div>;
}

export function ModalActions({ children, className = "" }: { children: React.ReactNode; className?: string }) {
  return <div className={`flex flex-wrap items-center justify-end gap-2 text-sm ${className}`}>{children}</div>;
}

const buttonStyles = {
  secondary: "theme-btn-secondary",
  primary: "theme-btn-primary font-semibold",
  danger: "bg-rose-600 hover:enabled:bg-rose-700 text-white font-semibold",
  warning: "bg-amber-500 hover:enabled:bg-amber-600 text-slate-950 font-semibold",
};

type ModalButtonProps = React.ButtonHTMLAttributes<HTMLButtonElement> & { variant?: keyof typeof buttonStyles };

export function ModalButton({ variant = "secondary", type = "button", className = "", ...props }: ModalButtonProps) {
  return (
    <button type={type} {...props}
      className={`inline-flex items-center justify-center gap-1.5 max-w-full min-h-[38px] px-3 sm:px-4 py-2 rounded-xl text-sm wrap-anywhere cursor-pointer disabled:cursor-not-allowed disabled:opacity-50 [&>svg]:shrink-0 ${buttonStyles[variant]} ${className}`} />
  );
}

// Keep submit buttons inside their form so Enter and browser validation still work.
export function ModalFormActions({ onCancel, cancelLabel = "取消", cancelDisabled, submitDisabled, children }: {
  onCancel: () => void;
  cancelLabel?: React.ReactNode;
  cancelDisabled?: boolean;
  submitDisabled?: boolean;
  children: React.ReactNode;
}) {
  return (
    <ModalActions>
      <ModalButton onClick={onCancel} disabled={cancelDisabled}>{cancelLabel}</ModalButton>
      <ModalButton variant="primary" type="submit" disabled={submitDisabled}>{children}</ModalButton>
    </ModalActions>
  );
}

export function Modal({
  open,
  onClose,
  closeOnEscape = true,
  closeDisabled = false,
  closeLabel,
  title,
  subtitle,
  maxWidthClass = "max-w-xl",
  children,
  footer,
  bodyRef,
}: ModalProps) {
  useEffect(() => {
    if (!open || !closeOnEscape || closeDisabled) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape" && !e.defaultPrevented) onClose();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [open, onClose, closeOnEscape, closeDisabled]);

  const content = (
    <AnimatePresence>
      {open && (
        <motion.div
          initial={{ opacity: 0 }}
          animate={{ opacity: 1 }}
          exit={{ opacity: 0 }}
          className="fixed inset-0 z-50 flex items-center justify-center p-4 bg-[var(--backdrop-bg)] backdrop-blur-md"
        >
          <motion.div
            role="dialog"
            aria-modal="true"
            aria-label={title}
            initial={{ opacity: 0, scale: 0.94, y: 12 }}
            animate={{ opacity: 1, scale: 1, y: 0 }}
            exit={{ opacity: 0, scale: 0.94, y: 12 }}
            transition={{ type: "spring", stiffness: 320, damping: 28 }}
            className={`w-full ${maxWidthClass} max-h-[90dvh] flex flex-col rounded-2xl theme-modal shadow-2xl overflow-hidden`}
          >
            <ModalHeader title={title} subtitle={subtitle} onClose={onClose} closeLabel={closeLabel} closeDisabled={closeDisabled} />
            <ModalBody bodyRef={bodyRef}>{children}</ModalBody>
            {footer && <div className="shrink-0 border-t border-[var(--border-subtle)] px-6 py-2 max-[360px]:px-3">{footer}</div>}
          </motion.div>
        </motion.div>
      )}
    </AnimatePresence>
  );

  if (typeof document !== "undefined") {
    return createPortal(content, document.body);
  }
  return content;
}
