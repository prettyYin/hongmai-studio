import { Circle, CircleCheck, LoaderCircle } from "lucide-react";
import type { ReactNode } from "react";

export function Waiting({ children }: { children: ReactNode }) {
  return <span className="inline-flex items-center justify-center gap-1.5 align-middle" role="status">
    <LoaderCircle aria-hidden size={14} className="shrink-0 motion-safe:animate-spin" />{children}
  </span>;
}

export function ProgressBar({ label, percent }: { label: string; percent: number }) {
  return <span role="progressbar" aria-label={label} aria-valuenow={percent}
    className="block h-1 w-full overflow-hidden rounded-full bg-[var(--border-subtle)]">
    <span className="block h-full rounded-full bg-[var(--accent-1)] motion-safe:transition-[width]" style={{ width: percent + "%" }} />
  </span>;
}

export function StageProgress({ steps, current, hint }: { steps: string[]; current: number; hint?: string }) {
  return <div className="@container w-full" role="status">
    <div className="flex items-center justify-between gap-2 text-sm">
      <strong className="font-semibold @[520px]:text-base">正在{steps[current]}</strong>
      {hint && <span className="theme-text-muted text-xs @[520px]:text-[13px]">{hint}</span>}
    </div>
    <ol className="mt-2.5 flex items-center text-[11px] @[315px]:text-xs @[520px]:text-sm">
      {steps.map((label, i) => {
        const active = i === current;
        const Icon = active ? LoaderCircle : i < current ? CircleCheck : Circle;
        return <li key={label} aria-current={active ? "step" : undefined}
          className={"flex items-center whitespace-nowrap " + (i ? "flex-1 before:flex-1 before:mx-1 before:h-px before:bg-[var(--text-muted)] before:opacity-60 @[340px]:before:mx-3 @[520px]:before:mx-5 " : "") +
            (active ? "theme-text-accent font-semibold" : i < current ? "text-[var(--text-secondary)]" : "theme-text-muted")}>
          <Icon aria-hidden size={16} className={"mr-1 size-3.5 @[340px]:mr-2 @[340px]:size-4 @[520px]:size-[18px] @[520px]:mr-2.5 " + (active ? "motion-safe:animate-spin" : "")} />
          <span className="sr-only">{active ? "进行中" : i < current ? "已完成" : "待处理"}</span>{label}
        </li>;
      })}
    </ol>
  </div>;
}
