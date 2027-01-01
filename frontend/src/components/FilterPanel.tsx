import { useSyncExternalStore, type ReactNode } from "react";
import { Modal, ModalButton } from "./Modal";

const narrow = window.matchMedia("(max-width: 767px)");
function subscribe(refresh: () => void) {
  narrow.addEventListener("change", refresh);
  return () => narrow.removeEventListener("change", refresh);
}

interface Props {
  id: string;
  open: boolean;
  close: () => void;
  reset: () => void;
  children: ReactNode;
}

export function FilterPanel({ id, open, close, reset, children }: Props) {
  const mobile = useSyncExternalStore(subscribe, () => narrow.matches);
  if (!mobile) return <div id={id} hidden={!open} className="hm-filter-panel">{children}</div>;
  return <Modal open={open} title="筛选" onClose={close} footer={
    <div className="flex justify-between">
      <ModalButton onClick={reset}>重置</ModalButton>
      <ModalButton variant="primary" onClick={close}>完成</ModalButton>
    </div>
  }>
    <div id={id} className="hm-filter-panel">{children}</div>
  </Modal>;
}
