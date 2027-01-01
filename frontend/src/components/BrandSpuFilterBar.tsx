import { productSelection } from "@/lib/workspaceFilters";
import { useEffect, useRef, useState, type ReactNode } from "react";
import { api, unwrapList } from "@/lib/api";
import { useAuth } from "@/lib/auth";
import type { BrandTreeItem } from "@/types/api";

interface BrandSpuFilterBarProps {
  brandId: number | null;
  spuId: number | null;
  onChange: (brandId: number | null, spuId: number | null) => void;
  onTreeLoaded?: (tree: BrandTreeItem[]) => void;
  singleRow?: boolean;
  className?: string;
  children?: ReactNode;
}

export function BrandSpuFilterBar({
  brandId,
  spuId,
  onChange,
  onTreeLoaded,
  singleRow = false,
  className = "",
  children,
}: BrandSpuFilterBarProps) {
  const { user } = useAuth();
  const [tree, setTree] = useState<BrandTreeItem[]>([]);
  const [loading, setLoading] = useState(true);
  const onTreeLoadedRef = useRef(onTreeLoaded);
  onTreeLoadedRef.current = onTreeLoaded;

  const isSuperAdmin = Boolean(user?.roles?.includes("super_admin"));

  useEffect(() => {
    let active = true;
    setLoading(true);
    api
      .get<BrandTreeItem[] | { items: BrandTreeItem[]; total?: number }>("/api/v1/brands/tree")
      .then((res) => {
        if (!active) return;
        const list = Array.isArray(res) ? res : unwrapList(res).items;
        setTree(list);
        onTreeLoadedRef.current?.(list);
      })
      .catch(() => {
        if (!active) return;
        setTree([]);
      })
      .finally(() => {
        if (active) setLoading(false);
      });

    return () => {
      active = false;
    };
  }, []);

  useEffect(() => {
    if (!loading && !isSuperAdmin && tree.length === 1 && brandId === null) {
      onChange(tree[0].id, null);
    }
  }, [loading, isSuperAdmin, tree, brandId, onChange]);

  if (!loading && !tree.length && !children) return null;
  return <div className={"hm-scope " + className} data-compact={singleRow}>
    {(loading || tree.length > 0) && <ProductScope tree={tree} fixed={!isSuperAdmin && tree.length === 1}
      loading={loading} brandId={brandId} spuId={spuId} onChange={onChange} />}
    {children}
  </div>;
}

type ScopeProps = Pick<BrandSpuFilterBarProps, "brandId" | "spuId" | "onChange"> & {
  tree: BrandTreeItem[];
  fixed: boolean;
  loading?: boolean;
};

export function ProductScope({ tree, fixed, loading, brandId, spuId, onChange }: ScopeProps) {
  const groups = brandId === null ? tree : tree.filter(brand => brand.id === brandId);
  return <div className="hm-products">
    <select className="theme-select" value={brandId ?? ""} disabled={loading || fixed}
      aria-label="品牌" onChange={e => onChange(e.target.value ? Number(e.target.value) : null, null)}>
      {(!fixed || brandId === null) && <option value="">{loading ? "加载中" : "全部品牌"}</option>}
      {tree.map(brand => <option key={brand.id} value={brand.id}>{brand.name}</option>)}
    </select>
    <select className="theme-select" aria-label="商品" value={spuId ?? ""} disabled={loading}
      onChange={e => {
        const choice = productSelection(tree, brandId, e.target.value ? Number(e.target.value) : null);
        onChange(choice.brand, choice.product);
      }}>
      <option value="">全部商品</option>
      {groups.map(brand => brand.spus.length > 0 && <optgroup key={brand.id} label={brand.name}>
        {brand.spus.map(item => <option key={item.id} value={item.id} title={item.description || item.name}>{item.name}</option>)}
      </optgroup>)}
    </select>
  </div>;
}
