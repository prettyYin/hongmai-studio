import type { BrandTreeItem, LiveRoom, MaterialRecord } from "../types/api";

export function productSelection(tree: BrandTreeItem[], brand: number | null, product: number | null) {
  if (product !== null) {
    const owner = tree.find(b => (brand === null || b.id === brand) && b.spus.some(s => s.id === product));
    if (owner) return { brand: owner.id, product };
  }
  return { brand, product: null };
}

export function matchesRoom(room: LiveRoom, search: string, state: string) {
  if (state === "error" ? room.probe_health === "ok" : state && room.current_status !== state) return false;
  const term = search.trim().toLowerCase();
  return !term || [room.anchor_name, room.kuaishou_id, room.user_id, room.input_raw]
    .some(value => value?.toLowerCase().includes(term));
}

export function packagingState(m: MaterialRecord) {
  if (!m.order_total_count && !m.is_packaged) return "未包装";
  if (m.order_processing_count) return "包装中";
  if (m.is_packaged || m.order_success_count) return "已包装";
  return "下单异常";
}
