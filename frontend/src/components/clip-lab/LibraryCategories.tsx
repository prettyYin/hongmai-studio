import { filterPillClass } from "@/components/BrandFilterRow";
import { FW_CLASSES, SG_FUNCTIONS } from "@/lib/clipFramework";

const levels = [
  { value: "", label: "全部（框架+组）" },
  { value: "framework", label: "L3 框架" },
  { value: "group", label: "L2 镜头组" },
  { value: "shot", label: "L1 单镜" },
];

export interface V1FilterValue {
  level: string;
  fw_class: string;
  sg_function: string;
  needs_review: boolean;
  replaceable_only: boolean;
  exclude_festival: boolean;
}

export function LibraryCategories({ value, onChange }: {
  value: V1FilterValue;
  onChange: (next: Partial<V1FilterValue>) => void;
}) {
  return <div className="space-y-2.5 not-first:border-t border-[var(--border-subtle)] not-first:pt-2.5">
    <div role="group" aria-label="素材层级与筛选" className="flex flex-wrap items-center gap-2">
      <span className="mr-1 shrink-0 py-[5px] text-xs font-semibold theme-text-muted">层级：</span>
      {levels.map(item => (
        <button key={item.value || "all"} type="button" aria-pressed={value.level === item.value}
          className={filterPillClass(value.level === item.value) + " whitespace-nowrap"}
          onClick={() => onChange({ level: item.value })}>
          {item.label}
        </button>
      ))}
      <div className="ml-auto flex flex-wrap items-center gap-2">
        <label className="inline-flex items-center gap-1.5 text-xs font-medium cursor-pointer px-2.5 py-1 rounded-full border border-[var(--border-subtle)] hover:border-[var(--accent-1)]">
          <input type="checkbox" className="accent-[var(--accent-1)]" checked={value.replaceable_only}
            onChange={e => onChange({ replaceable_only: e.target.checked })} />
          仅看可局部替换
        </label>
        <label className="inline-flex items-center gap-1.5 text-xs font-medium cursor-pointer px-2.5 py-1 rounded-full border border-[var(--border-subtle)] hover:border-[var(--accent-1)]">
          <input type="checkbox" className="accent-[var(--accent-1)]" checked={value.exclude_festival}
            onChange={e => onChange({ exclude_festival: e.target.checked })} />
          排除节日时效
        </label>
        <label className="inline-flex items-center gap-1.5 text-xs font-medium cursor-pointer px-2.5 py-1 rounded-full border border-[var(--border-subtle)] hover:border-[var(--accent-1)]">
          <input type="checkbox" className="accent-[var(--accent-1)]" checked={value.needs_review}
            onChange={e => onChange({ needs_review: e.target.checked })} />
          仅看待复核
        </label>
      </div>
    </div>

    <div role="group" aria-label="6 大运营框架" className="flex flex-wrap items-center gap-2">
      <span className="mr-1 shrink-0 py-[5px] text-xs font-semibold theme-text-muted">框架(L3)：</span>
      <button type="button" aria-pressed={value.fw_class === ""}
        className={filterPillClass(value.fw_class === "") + " whitespace-nowrap"}
        onClick={() => onChange({ fw_class: "" })}>
        全部
      </button>
      {FW_CLASSES.map(fw => (
        <button key={fw.code} type="button" aria-pressed={value.fw_class === fw.code}
          className={filterPillClass(value.fw_class === fw.code) + " whitespace-nowrap"}
          title={fw.role}
          onClick={() => onChange({ fw_class: value.fw_class === fw.code ? "" : fw.code })}>
          {fw.name_zh}
        </button>
      ))}
    </div>

    <div role="group" aria-label="L2 通用镜头组功能" className="flex flex-wrap items-center gap-2">
      <span className="mr-1 shrink-0 py-[5px] text-xs font-semibold theme-text-muted">功能(L2)：</span>
      <button type="button" aria-pressed={value.sg_function === ""}
        className={filterPillClass(value.sg_function === "") + " whitespace-nowrap"}
        onClick={() => onChange({ sg_function: "" })}>
        全部
      </button>
      {SG_FUNCTIONS.map(fn => (
        <button key={fn.code} type="button" aria-pressed={value.sg_function === fn.code}
          className={filterPillClass(value.sg_function === fn.code) + " whitespace-nowrap"}
          title={fn.desc}
          onClick={() => onChange({ sg_function: value.sg_function === fn.code ? "" : fn.code })}>
          {fn.name_zh}
        </button>
      ))}
    </div>
  </div>;
}
