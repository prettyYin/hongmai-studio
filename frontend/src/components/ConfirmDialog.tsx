import React, { createContext, useCallback, useContext, useEffect, useRef, useState } from "react";
import { AlertTriangle } from "lucide-react";
import { ModalActions, ModalBody, ModalButton, ModalHeader } from "@/components/Modal";

export interface ConfirmOptions {
  title?: string;
  message: string;
  confirmText?: string;
  cancelText?: string;
  tone?: "danger" | "warning" | "primary";
}

type ConfirmFn = (options: ConfirmOptions | string) => Promise<boolean>;

const ConfirmContext = createContext<ConfirmFn | null>(null);

export function ConfirmProvider({ children }: { children: React.ReactNode }) {
  const [state, setState] = useState<(ConfirmOptions & { open: boolean }) | null>(null);
  const resolverRef = useRef<((value: boolean) => void) | null>(null);
  const triggerRef = useRef<HTMLElement | null>(null);

  const settle = useCallback((result: boolean) => {
    const resolve = resolverRef.current;
    resolverRef.current = null;
    setState(null);
    triggerRef.current?.focus({ preventScroll: true });
    triggerRef.current = null;
    if (resolve) {
      resolve(result);
    }
  }, []);

  const confirm = useCallback<ConfirmFn>((options) => {
    if (resolverRef.current) {
      resolverRef.current(false);
      resolverRef.current = null;
    } else {
      triggerRef.current = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    }
    const normalized: ConfirmOptions =
      typeof options === "string" ? { message: options } : options;
    setState({
      open: true,
      title: normalized.title || "操作确认",
      message: normalized.message,
      confirmText: normalized.confirmText || "确定",
      cancelText: normalized.cancelText || "取消",
      tone: normalized.tone || "danger",
    });
    return new Promise<boolean>((resolve) => {
      resolverRef.current = resolve;
    });
  }, []);

  useEffect(() => {
    if (!state?.open) return;
    const cancel = () => settle(false);
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        e.preventDefault();
        // A confirmation can sit above another modal. Only close the top layer.
        e.stopPropagation();
        cancel();
      }
    };
    window.addEventListener("keydown", onKeyDown, true);
    window.addEventListener("popstate", cancel);
    return () => {
      window.removeEventListener("keydown", onKeyDown, true);
      window.removeEventListener("popstate", cancel);
    };
  }, [state?.open, settle]);

  const tone = state?.tone || "danger";
  const iconBadgeCls =
    tone === "danger"
      ? "bg-rose-500/15 text-rose-400 border-rose-500/30"
      : tone === "warning"
      ? "bg-amber-500/15 text-amber-400 border-amber-500/30"
      : "bg-[var(--surface)] text-[var(--accent-1)] border-[var(--border-strong)]";

  return (
    <ConfirmContext.Provider value={confirm}>
      {children}
      {state?.open && (
        <div
          className="hm-overlay fixed inset-0 z-[100] flex items-center justify-center p-4 bg-[var(--backdrop-bg)] backdrop-blur-md animate-[fadeIn_120ms_ease-out]"
          role="dialog"
          aria-modal="true"
          aria-label={state.title}
          onKeyDown={(event) => {
            if (event.key !== "Tab") return;
            const buttons = event.currentTarget.querySelectorAll("button");
            const first = buttons[0], last = buttons[buttons.length - 1];
            if (event.target === (event.shiftKey ? first : last)) {
              event.preventDefault();
              (event.shiftKey ? last : first).focus();
            }
          }}
        >
          <div
            className="w-full max-w-md max-h-[90dvh] flex flex-col rounded-2xl theme-modal shadow-2xl overflow-hidden"
          >
            <ModalHeader
              title={state.title || "操作确认"}
              onClose={() => settle(false)}
              closeLabel="关闭"
              icon={<span className={`size-8 rounded-xl border grid place-items-center shrink-0 ${iconBadgeCls}`}>
                <AlertTriangle size={16} aria-hidden />
              </span>}
            />
            <ModalBody>
              <p className="text-sm leading-relaxed text-[var(--text-secondary)] whitespace-pre-line wrap-anywhere">
                {state.message}
              </p>
            </ModalBody>
            <ModalActions className="shrink-0 px-6 pb-6">
              <ModalButton onClick={() => settle(false)}>{state.cancelText}</ModalButton>
              <ModalButton variant={tone} autoFocus onClick={() => settle(true)}>{state.confirmText}</ModalButton>
            </ModalActions>
          </div>
        </div>
      )}
    </ConfirmContext.Provider>
  );
}

export function useConfirm(): ConfirmFn {
  const ctx = useContext(ConfirmContext);
  if (!ctx) {
    throw new Error("useConfirm must be used inside ConfirmProvider");
  }
  return ctx;
}
