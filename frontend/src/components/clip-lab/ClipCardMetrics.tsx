const valueClass = "truncate @max-[168px]/metrics:block";

export function UsageCount({ count }: { count?: number | null }) {
  const uses = count ?? 0;
  return <span className="ml-auto min-w-0 truncate text-right text-xs theme-text-muted tabular-nums"
    title={`引用 ${uses} 次`}>
    引用 <span className={valueClass}>
      <span className="font-medium theme-text-main">{uses}</span> 次
    </span>
  </span>;
}

type ClipCardMetricsProps = { cost?: number | null } & (
  | { kind: "asset"; usageCount?: number | null }
  | { kind: "output" }
);

export function ClipCardMetrics(props: ClipCardMetricsProps) {
  const spend = "¥" + (props.cost ?? 0).toFixed(2);
  const layout = props.kind === "asset" ? "@container/metrics mx-2.5 sm:mx-4 mt-2.5 py-2.5" : "mx-2.5 py-2";
  return <div className={"flex items-center gap-2 border-t border-[var(--border-subtle)] text-xs theme-text-muted tabular-nums " + layout}>
    <span className="min-w-0 truncate" title={spend}>
      消耗 <span className={valueClass + " font-medium theme-text-main"}>{spend}</span>
    </span>
    {props.kind === "asset" && <UsageCount count={props.usageCount} />}
  </div>;
}
