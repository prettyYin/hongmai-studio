import { Fragment, useState } from "react";
import { ChevronDown, ChevronRight } from "lucide-react";
import type { PermissionTreeNode, PermissionTreeSection } from "@/lib/accessFilters";

interface PermissionModuleTreeProps {
  sections: PermissionTreeSection[];
  activeKey: string;
  onSelect: (key: string) => void;
  forceExpandAll?: boolean;
}

export function PermissionModuleTree({
  sections,
  activeKey,
  onSelect,
  forceExpandAll = false,
}: PermissionModuleTreeProps) {
  const [expanded, setExpanded] = useState<Record<string, boolean>>(() => {
    const initial: Record<string, boolean> = {};
    for (const section of sections) {
      for (const node of section.nodes) {
        if (node.children.length > 0) {
          initial[node.key] = Boolean(node.defaultExpanded);
        }
      }
    }
    return initial;
  });

  function isExpanded(node: PermissionTreeNode) {
    if (forceExpandAll) return true;
    if (node.children.some(child => child.key === activeKey)) return true;
    return expanded[node.key] ?? Boolean(node.defaultExpanded);
  }

  function toggle(node: PermissionTreeNode) {
    setExpanded(prev => ({
      ...prev,
      [node.key]: !(prev[node.key] ?? Boolean(node.defaultExpanded)),
    }));
  }

  function handleParentClick(node: PermissionTreeNode) {
    if (activeKey === node.key) {
      toggle(node);
    } else {
      onSelect(node.key);
    }
  }

  return (
    <div
      className="hidden sm:block overflow-y-auto bg-[var(--surface-inset)] border-r border-[var(--border-subtle)] p-2 space-y-1"
      role="tree"
      aria-label="权限模块"
    >
      {sections.map((section, idx) => (
        <div key={section.key} className="space-y-0.5">
          <div className={"text-[11px] font-semibold theme-text-muted pl-2 pr-2.5 pb-1 " + (idx === 0 ? "pt-1" : "pt-2.5")}>
            {section.label}
          </div>
          {section.nodes.map(node => {
            const hasChildren = node.children.length > 0;
            const open = hasChildren && isExpanded(node);
            const active = activeKey === node.key;
            return (
              <div key={node.key} role="treeitem" aria-selected={active} aria-expanded={hasChildren ? open : undefined}>
                <div
                  className={
                    "flex items-center gap-0.5 pl-1.5 rounded-lg transition-colors " +
                    (active ? "badge-crimson font-semibold" : "hover:bg-[var(--surface-hover)]")
                  }
                >
                  {hasChildren ? (
                    <button
                      type="button"
                      aria-label={open ? `收起${node.label}` : `展开${node.label}`}
                      onClick={e => {
                        e.stopPropagation();
                        toggle(node);
                      }}
                      className="w-5 h-8 shrink-0 flex items-center justify-center opacity-75 hover:opacity-100 cursor-pointer"
                    >
                      {open ? <ChevronDown size={13} /> : <ChevronRight size={13} />}
                    </button>
                  ) : (
                    <span className="w-5 shrink-0" aria-hidden="true" />
                  )}
                  <button
                    type="button"
                    aria-pressed={active}
                    title={node.fullLabel}
                    onClick={() => (hasChildren ? handleParentClick(node) : onSelect(node.key))}
                    className="flex flex-1 min-w-0 items-center justify-between gap-1.5 py-2 pl-0.5 pr-2.5 text-left text-[13px] cursor-pointer"
                  >
                    <span className="truncate">{node.label}</span>
                    <span className="flex items-center gap-1.5 shrink-0">
                      {node.badgeCount > 0 && (
                        <span
                          className="size-1.5 rounded-full bg-amber-500 shrink-0"
                          title={`已调整 ${node.badgeCount} 项`}
                        />
                      )}
                      <span className="text-[11px] tabular-nums opacity-75">
                        {node.count}/{node.total}
                      </span>
                    </span>
                  </button>
                </div>
                {open && (
                  <div
                    role="group"
                    className="ml-[15px] pl-3 border-l border-[var(--border-subtle)] space-y-0.5 mt-0.5"
                  >
                    {node.children.map(child => {
                      const childActive = activeKey === child.key;
                      return (
                        <button
                          key={child.key}
                          type="button"
                          role="treeitem"
                          aria-selected={childActive}
                          aria-pressed={childActive}
                          title={child.fullLabel}
                          onClick={() => onSelect(child.key)}
                          className={
                            "flex w-full items-center justify-between gap-1.5 rounded-lg py-1.5 px-2 text-left text-[12.5px] cursor-pointer transition-colors " +
                            (childActive ? "badge-crimson font-semibold" : "hover:bg-[var(--surface-hover)]")
                          }
                        >
                          <span className="truncate">{child.label}</span>
                          <span className="flex items-center gap-1.5 shrink-0">
                            {child.badgeCount > 0 && (
                              <span
                                className="size-1.5 rounded-full bg-amber-500 shrink-0"
                                title={`已调整 ${child.badgeCount} 项`}
                              />
                            )}
                            <span className="text-[11px] tabular-nums opacity-75">
                              {child.count}/{child.total}
                            </span>
                          </span>
                        </button>
                      );
                    })}
                  </div>
                )}
              </div>
            );
          })}
        </div>
      ))}
    </div>
  );
}

interface PermissionModuleMobileSelectProps {
  sections: PermissionTreeSection[];
  activeKey: string;
  onSelect: (key: string) => void;
}

export function PermissionModuleMobileSelect({
  sections,
  activeKey,
  onSelect,
}: PermissionModuleMobileSelectProps) {
  return (
    <select
      className="sm:hidden theme-select h-9 text-sm rounded-lg mx-3 mt-3 px-2"
      aria-label="选择权限模块"
      value={activeKey}
      onChange={e => onSelect(e.target.value)}
    >
      {sections.map(section => (
        <optgroup key={section.key} label={section.label}>
          {section.nodes.map(node => (
            <Fragment key={node.key}>
              <option value={node.key}>
                {node.children.length > 0
                  ? `${node.label}（全部 · ${node.count}/${node.total}）`
                  : `${node.label}（${node.count}/${node.total}）`}
              </option>
              {node.children.map(child => (
                <option key={child.key} value={child.key}>
                  {`└ ${child.label}（${child.count}/${child.total}）`}
                </option>
              ))}
            </Fragment>
          ))}
        </optgroup>
      ))}
    </select>
  );
}
