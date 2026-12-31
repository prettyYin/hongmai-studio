import { useEffect, useRef, useState, type ReactNode } from "react";
import { AnimatePresence, motion } from "framer-motion";
import { BrandFilterRow } from "@/components/BrandFilterRow";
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

  const showAllBrandsPill = isSuperAdmin || tree.length > 1;
  const selectedBrand = brandId !== null ? tree.find((b) => b.id === brandId) ?? null : null;

  const showBrands = loading || tree.length > 0;
  if (!showBrands && !children) {
    return null;
  }

  return (
    <div
      className={`glass-panel rounded-2xl px-4 py-3 space-y-2.5 border border-[var(--border-subtle)] ${className}`}
    >
      {showBrands && <BrandFilterRow
        brands={tree}
        brandId={brandId}
        loading={loading}
        singleRow={singleRow}
        showAll={showAllBrandsPill}
        onChange={(id) => onChange(id, null)}
      />}

      {/* Row 2: SPUs under selected brand */}
      <AnimatePresence initial={false}>
        {selectedBrand && (
          <motion.div
            key={`spu-row-${selectedBrand.id}`}
            initial={{ opacity: 0, height: 0 }}
            animate={{ opacity: 1, height: "auto" }}
            exit={{ opacity: 0, height: 0 }}
            transition={{ duration: 0.18, ease: "easeOut" }}
            className="overflow-hidden"
          >
            <div className="pt-2 border-t border-[var(--border-subtle)] flex items-center gap-2 flex-wrap">
              <span className="text-xs font-semibold text-[var(--text-muted)] shrink-0 mr-1">
                商品：
              </span>

              <button
                type="button"
                onClick={() => onChange(selectedBrand.id, null)}
                className={`inline-flex items-center px-3 py-1 rounded-full text-xs font-medium border transition-all cursor-pointer ${
                  spuId === null
                    ? "bg-[var(--accent-1)] text-[var(--text-on-accent)] border-transparent shadow-sm"
                    : "bg-[var(--surface)] text-[var(--text-secondary)] border-[var(--border-subtle)] hover:bg-[var(--surface-hover)] hover:border-[var(--border-strong)]"
                }`}
              >
                全部
              </button>

              {selectedBrand.spus.length === 0 ? (
                <span className="text-xs text-[var(--text-muted)] px-1">
                  暂无商品
                </span>
              ) : (
                selectedBrand.spus.map((spu) => {
                  const active = spuId === spu.id;
                  return (
                    <button
                      key={spu.id}
                      type="button"
                      title={spu.description || spu.name}
                      onClick={() => onChange(selectedBrand.id, spu.id)}
                      className={`inline-flex items-center px-3 py-1 rounded-full text-xs font-medium border transition-all cursor-pointer ${
                        active
                          ? "bg-[var(--accent-1)] text-[var(--text-on-accent)] border-transparent shadow-sm"
                          : "bg-[var(--surface)] text-[var(--text-secondary)] border-[var(--border-subtle)] hover:bg-[var(--surface-hover)] hover:border-[var(--border-strong)]"
                      }`}
                    >
                      {spu.name}
                    </button>
                  );
                })
              )}
            </div>
          </motion.div>
        )}
      </AnimatePresence>
      {children}
    </div>
  );
}
