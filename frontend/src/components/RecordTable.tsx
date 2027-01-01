import { useLayoutEffect, useRef, type ComponentProps } from "react";

// Keep one set of controls, focus state and handlers across desktop and mobile.
export function RecordTable({ className, children, ...props }: ComponentProps<"table">) {
  const ref = useRef<HTMLTableElement>(null);
  useLayoutEffect(() => {
    const table = ref.current;
    if (!table) return;
    const headers = Array.from(table.tHead?.rows[0]?.cells ?? [], th => th.textContent?.trim() || "");
    for (const body of table.tBodies) {
      for (const row of body.rows) {
        for (const cell of row.cells) {
          const title = headers[cell.cellIndex];
          if (title && cell.colSpan === 1) cell.dataset.label = title;
          else delete cell.dataset.label;
        }
      }
    }
  }, [children]);
  return <table {...props} ref={ref} className={"hm-record-table " + (className || "")}>{children}</table>;
}
