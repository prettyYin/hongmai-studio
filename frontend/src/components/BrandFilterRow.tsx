import type { BrandTreeItem } from "@/types/api";

interface BrandFilterRowProps {
  brands: BrandTreeItem[];
  brandId: number | null;
  showAll: boolean;
  loading?: boolean;
  singleRow?: boolean;
  onChange: (brandId: number | null) => void;
}

export function filterPillClass(active: boolean, withLogo = false) {
  return "inline-flex shrink-0 items-center gap-1.5 py-1 rounded-full text-xs font-medium border transition-colors cursor-pointer " +
    (withLogo ? "pl-1.5 pr-3 " : "px-3 ") +
    (active
      ? "bg-[var(--accent-1)] text-[var(--text-on-accent)] border-transparent shadow-sm"
      : "bg-[var(--surface)] text-[var(--text-secondary)] border-[var(--border-subtle)] hover:bg-[var(--surface-hover)] hover:border-[var(--border-strong)]");
}

export function BrandFilterRow({ brands, brandId, showAll, loading, singleRow, onChange }: BrandFilterRowProps) {
  const pill = (id: number | null) =>
    filterPillClass(brandId === id, id !== null) + (singleRow ? " max-[480px]:!px-2" : "");

  return (
    <div role="group" aria-label="品牌"
      className={`flex items-center gap-2 ${singleRow ? "overflow-x-auto whitespace-nowrap max-[480px]:gap-1" : "flex-wrap"}`}>
      <span className="text-xs font-semibold text-[var(--text-muted)] shrink-0 mr-1">品牌：</span>
      {loading ? (
        <div className="flex items-center gap-2">
          <span className="h-7 w-14 rounded-full bg-[var(--surface-hover)] animate-pulse" />
          <span className="h-7 w-20 rounded-full bg-[var(--surface-hover)] animate-pulse" />
        </div>
      ) : (
        <>
          {showAll && (
            <button type="button" className={pill(null)} aria-pressed={brandId === null} onClick={() => onChange(null)}>
              全部
            </button>
          )}
          {brands.map((brand) => (
            <button key={brand.id} type="button" className={pill(brand.id)}
              aria-pressed={brandId === brand.id} onClick={() => onChange(brand.id)}>
              <span
                aria-hidden="true"
                className={`w-4 h-4 rounded-full flex items-center justify-center text-[10px] font-bold text-white shrink-0 ${singleRow ? "max-[480px]:hidden" : ""}`}
                style={{ backgroundColor: brand.accent_color || "var(--accent-1)" }}
              >
                {(brand.logo_text || brand.name.slice(0, 1) || "品").slice(0, 2)}
              </span>
              <span>{brand.name}</span>
            </button>
          ))}
        </>
      )}
    </div>
  );
}
