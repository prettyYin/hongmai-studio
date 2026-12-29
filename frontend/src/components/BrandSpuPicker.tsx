import { useRef, useState } from "react";
import { Check, ChevronRight } from "lucide-react";
import type { BrandItem, BrandSpuItem } from "@/types/api";

export type BrandSpuOption = {
  brand: Pick<BrandItem, "id" | "name">;
  spu: Pick<BrandSpuItem, "id" | "name">;
};

interface BrandSpuPickerProps {
  label: string;
  products: readonly BrandSpuOption[];
  selected?: BrandSpuOption;
  onSelect: (spuId: number) => void;
}

export function BrandSpuPicker({ label, products, selected, onSelect }: BrandSpuPickerProps) {
  const trigger = useRef<HTMLButtonElement>(null);
  const [open, setOpen] = useState(false);
  const [search, setSearch] = useState("");
  const query = search.trim().toLowerCase();
  const matches = query ? products.filter(({ brand, spu }) =>
    (brand.name + " " + spu.name).toLowerCase().includes(query)) : products;

  function close() {
    setOpen(false);
    setSearch("");
    trigger.current?.focus();
  }

  if (!products.length) {
    return <p className="text-sm theme-text-muted">暂无可用商品，请先在「品牌与商品」中添加。</p>;
  }

  return <div className="text-sm" onKeyDown={e => {
    if (open && e.key === "Escape") {
      e.stopPropagation();
      close();
    }
  }}>
    <button ref={trigger} type="button" aria-expanded={open}
      className="flex min-h-8 w-full items-center gap-2 sm:gap-6 rounded-lg text-left cursor-pointer focus-visible:outline-[var(--accent-1)]"
      onClick={() => open ? close() : setOpen(true)}>
      <span className="shrink-0 theme-text-muted">{label}</span>
      {selected && <span className="flex min-w-0 flex-1 items-center gap-1 sm:gap-2.5">
        <span className="max-w-[44%] shrink-0 truncate theme-text-muted" title={selected.brand.name}>{selected.brand.name}</span>
        <ChevronRight size={15} aria-hidden className="shrink-0 theme-text-muted" />
        <span className="min-w-0 break-all font-semibold line-clamp-2" title={selected.spu.name}>{selected.spu.name}</span>
      </span>}
      <span className="ml-auto shrink-0 font-medium theme-text-accent hover:underline">
        {open ? "收起" : selected ? "更换" : "选择商品"}
      </span>
    </button>
    {open && <div className="mt-2 rounded-xl border border-[var(--border-subtle)] p-1.5">
      {products.length > 8 && <input type="search" aria-label="搜索品牌或商品" placeholder="搜索品牌或商品"
        className="theme-input mb-1 w-full rounded-lg px-3 py-2" value={search} onChange={e => setSearch(e.target.value)} />}
      <div role="group" aria-label="选择商品" className="max-h-48 overflow-y-auto overscroll-contain">
        {matches.map(({ brand, spu }) => {
          const active = spu.id === selected?.spu.id;
          return <button key={spu.id} type="button" aria-pressed={active}
            className={"flex w-full items-center gap-2 rounded-lg px-2.5 py-2 text-left break-all cursor-pointer focus-visible:outline-offset-[-2px] " +
              (active ? "bg-[var(--accent-1)]/10 theme-text-accent" : "hover:bg-[var(--surface-hover)]")}
            onClick={() => { onSelect(spu.id); close(); }}>
            <span className="w-1/3 shrink-0 text-xs theme-text-muted">{brand.name}</span>
            <span className="min-w-0 flex-1">{spu.name}</span>
            {active && <Check aria-hidden size={16} className="shrink-0" />}
          </button>;
        })}
        {!matches.length && <p className="py-3 text-center theme-text-muted">没有匹配的商品</p>}
      </div>
    </div>}
  </div>;
}
