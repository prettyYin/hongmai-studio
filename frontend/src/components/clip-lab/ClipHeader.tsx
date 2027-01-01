import { FilterPanel } from "@/components/FilterPanel";
import { WorkspaceTitle, WorkspaceTabs } from "@/components/Layout";
import { useId, useState, type ReactNode } from "react";
import { NavLink } from "react-router-dom";
import { Clapperboard, Film, Layers, RefreshCw, Search } from "lucide-react";
import { FilterActions } from "@/components/FilterActions";
import { useAuth } from "@/lib/auth";
import type { BrandTreeItem } from "@/types/api";

// The brand bar selects the only authorized brand automatically. Resetting cannot clear that default.
export function useClipBrands(brand: number | null, spu: number | null) {
  const { user } = useAuth();
  const [tree, setTree] = useState<BrandTreeItem[]>([]);
  const fixed = tree.length === 1 && !user?.roles?.includes("super_admin");
  return { tree, setTree, scoped: spu !== null || (brand !== null && !fixed) };
}

const sections = [
  { path: "sources", label: "原片库", icon: Film },
  { path: "library", label: "原料库", icon: Layers },
  { path: "outputs", label: "裂变成片", icon: Clapperboard },
];

export const clipButton = "theme-btn-secondary inline-flex justify-center items-center gap-1.5 rounded-xl h-9 px-3 text-sm disabled:opacity-40";
export const clipField = "theme-input min-w-0 max-w-full text-sm h-9 rounded-xl px-3";
export const clipSelect = "theme-select min-w-0 max-w-full text-sm h-9 rounded-xl px-2";
export const clipGrid = "grid hm-catalog";

interface Props {
  actions?: ReactNode;
  count?: number;
  search: string;
  placeholder: string;
  maxLength?: number;
  onSearch: (value: string) => void;
  onRefresh: () => void;
  refreshing: boolean;
  expanded?: boolean;
  onExpand?: (value: boolean) => void;
  filtered: boolean;
  onReset: () => void;
  tools?: ReactNode;
  brandBar: ReactNode;
  children?: ReactNode;
}

export function ClipHeader({ actions, count, search, placeholder, maxLength, onSearch, onRefresh, refreshing,
  expanded, onExpand, filtered, onReset, tools, brandBar, children }: Props) {
  const id = useId();
  return <header className="hm-clip-head">
    <WorkspaceTitle>剪辑工作台</WorkspaceTitle>
    <WorkspaceTabs><nav data-tour="clip-tabs" aria-label="剪辑工作台" className="glass-panel flex gap-1 p-1 rounded-2xl max-sm:w-full">
      {sections.map(({ path, label, icon: Icon }) => <NavLink key={path} to={"/clip-lab/" + path}
        className={({ isActive }) => "inline-flex items-center justify-center gap-1.5 px-1 sm:px-4 h-9 rounded-xl text-sm font-semibold whitespace-nowrap max-sm:flex-1 transition-colors " +
          (isActive ? "bg-[var(--accent-1)] text-[var(--text-on-accent)] shadow-sm" : "text-[var(--text-muted)] hover:text-[var(--text-main)]")}>
        {({ isActive }) => <><Icon size={16} className="max-sm:hidden" />{label}
          {isActive && count != null && <span className="hm-tab-count">{count}</span>}
        </>}
      </NavLink>)}
    </nav></WorkspaceTabs>
    <div data-tour="clip-tools" className="hm-catalog-tools">
      <label className="relative min-w-0 flex-1 sm:basis-32 sm:max-w-60">
        <Search size={15} className="absolute left-3 top-2.5 theme-text-muted" />
        <input type="search" className={clipField + " w-full !pl-9"} aria-label={placeholder}
          placeholder={placeholder} maxLength={maxLength} value={search} onChange={e => onSearch(e.target.value)} />
      </label>
      {tools}
      {brandBar}
      <FilterActions controls={id} expanded={expanded} onExpand={onExpand} filtered={filtered} onReset={onReset} />
      <div data-tour="clip-actions" className="hm-catalog-actions">
        <button type="button" data-refresh aria-label="刷新" title="刷新" onClick={onRefresh} disabled={refreshing} aria-busy={refreshing}
          className="inline-flex items-center justify-center gap-1.5 px-3.5 py-2 rounded-xl theme-btn-secondary text-sm cursor-pointer disabled:opacity-60 active:scale-95 transition-all max-sm:w-10 max-sm:h-10 max-sm:!px-0">
          <RefreshCw size={16} className={refreshing ? "animate-spin" : ""} />
        </button>
        {actions}
      </div>
    </div>
    {children && <FilterPanel id={id} open={Boolean(expanded)} close={() => onExpand?.(false)} reset={onReset}>
      <div className="space-y-3">{children}</div>
    </FilterPanel>}
  </header>;
}
