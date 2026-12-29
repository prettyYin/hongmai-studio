import { SlidersHorizontal, X } from "lucide-react";

interface FilterActionsProps {
  controls: string;
  expanded?: boolean;
  onExpand?: (expanded: boolean) => void;
  filtered: boolean;
  onReset: () => void;
}

export function FilterActions({ controls, expanded, onExpand, filtered, onReset }: FilterActionsProps) {
  return (
    <>
      {onExpand && <button
        type="button"
        className="theme-btn-secondary inline-flex items-center justify-center gap-1.5 rounded-xl h-9 px-3 text-sm shrink-0 max-sm:w-9 max-sm:!px-0"
        title="筛选"
        aria-label="筛选"
        aria-expanded={expanded}
        aria-controls={controls}
        onClick={() => onExpand(!expanded)}
      >
        <SlidersHorizontal size={15} className={expanded || filtered ? "theme-text-accent" : ""} />
        <span className="max-sm:hidden">筛选</span>
      </button>}
      {filtered && (
        <button
          type="button"
          className="inline-flex items-center justify-center gap-1 text-xs theme-text-accent h-9 shrink-0 max-sm:w-7"
          title="重置筛选"
          aria-label="重置筛选"
          onClick={onReset}
        >
          <X size={14} />
          <span className="max-sm:hidden">重置</span>
        </button>
      )}
    </>
  );
}
