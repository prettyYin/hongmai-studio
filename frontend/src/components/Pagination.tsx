import { createContext, useContext, useEffect, useRef, useState, type ReactNode, type RefObject } from "react";
import { createPortal } from "react-dom";
import { ChevronLeft, ChevronRight } from "lucide-react";
import { PAGE_SIZES, pageCount } from "@/lib/pagination";

const PageContext = createContext<{
  footer: HTMLElement | null;
  scrollRef: RefObject<HTMLDivElement | null>;
} | null>(null);

// Keep the pager outside the scrolling list, even when the list is nested in a tab.
export function PageViewport({ children, className }: { children: ReactNode; className: string }) {
  const scrollRef = useRef<HTMLDivElement>(null);
  const [footer, setFooter] = useState<HTMLElement | null>(null);

  return <main className={`page-viewport ${className}`}>
    <div ref={scrollRef} className="page-scroll">
      <PageContext.Provider value={{ footer, scrollRef }}>{children}</PageContext.Provider>
    </div>
    <footer ref={setFooter} className="page-pagination empty:hidden h-[calc(3.5rem+env(safe-area-inset-bottom))] pb-[env(safe-area-inset-bottom)] border-t border-[var(--border-subtle)] bg-[var(--bg-primary)]" />
  </main>;
}

interface Props {
  name: string;
  page: number;
  pageSize: number;
  sizes?: readonly number[];
  total: number;
  onChange: (page: number, pageSize: number) => void;
  loading?: boolean;
  inline?: boolean;
  showTotal?: boolean;
  scrollRef?: RefObject<HTMLElement | null>;
}

const arrow = "theme-btn-secondary inline-flex shrink-0 items-center justify-center rounded-xl w-9 h-9 disabled:opacity-40 enabled:cursor-pointer";

export function Pagination({ name, page, pageSize, sizes = PAGE_SIZES, total, onChange, loading, inline, showTotal = true, scrollRef }: Props) {
  const viewport = useContext(PageContext);
  const pages = pageCount(total, pageSize);
  const current = Math.min(page, pages);
  // A deletion or a background refresh can remove the current page.
  useEffect(() => {
    if (!loading && page > pages) onChange(pages, pageSize);
  }, [loading, page, pages, pageSize, onChange]);

  function change(next: number, size = pageSize) {
    onChange(next, size);
    const list = scrollRef?.current;
    if (list) {
      list.scrollTo({ top: 0 });
      if (!inline) list.scrollIntoView({ block: "nearest" });
    } else if (!inline) viewport?.scrollRef.current?.scrollTo({ top: 0 });
  }

  const controls = <nav aria-label={name + "分页"} aria-busy={loading}
      className={"flex items-center gap-2 text-xs max-w-full" + (inline ? " theme-modal rounded-2xl p-1.5" : "")}>
      {showTotal && <span className="hidden sm:inline pl-1 whitespace-nowrap theme-text-muted">共 {total} 条</span>}
      <select aria-label={"每页" + name + "数量"} className="theme-select min-w-0 text-xs h-9 rounded-xl px-2 cursor-pointer"
        value={pageSize} disabled={loading} onChange={e => change(1, Number(e.target.value))}>
        {sizes.map(size => <option key={size} value={size}>{size} 条/页</option>)}
      </select>
      <button type="button" className={arrow} disabled={loading || current <= 1} title="上一页" aria-label="上一页"
        onClick={() => change(current - 1)}><ChevronLeft size={14} /></button>
      <span aria-live="polite" className="min-w-10 text-center whitespace-nowrap tabular-nums" title={"共 " + total + " 条"}>
        {current} / {pages}
      </span>
      <button type="button" className={arrow} disabled={loading || current >= pages} title="下一页" aria-label="下一页"
        onClick={() => change(current + 1)}><ChevronRight size={14} /></button>
    </nav>;

  if (inline) return <div className="ml-auto flex justify-end min-w-0">{controls}</div>;
  if (!viewport?.footer) return null;
  return createPortal(
    <div className="max-w-7xl mx-auto px-4 sm:px-6 lg:px-8 h-full flex items-center justify-end">{controls}</div>,
    viewport.footer,
  );
}
