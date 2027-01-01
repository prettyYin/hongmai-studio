import type { ReactNode } from "react";

interface Props {
  brands: { id: number; name: string }[];
  value: number | null;
  onChange: (id: number | null) => void;
  allowAll: boolean;
  children?: ReactNode;
  tour?: string;
}

export function BrandSelect({ brands, value, onChange, allowAll, children, tour }: Props) {
  return <div className="hm-filters" data-tour={tour}>
    {children}
    {brands.length > 0 && <select className="theme-select" aria-label="品牌" value={value ?? ""}
      disabled={!allowAll} onChange={e => onChange(e.target.value ? Number(e.target.value) : null)}>
      {(allowAll || value === null) && <option value="">全部品牌</option>}
      {brands.map(b => <option key={b.id} value={b.id}>{b.name}</option>)}
    </select>}
  </div>;
}
