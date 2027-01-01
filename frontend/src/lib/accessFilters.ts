import { PERMISSION_MODULE_LABELS } from "./permissions.ts";
import type { PermissionDef, RoleRecord, UserRecord } from "@/types/api";

export type UserFilter = { search: string; status: string; role: string; brand: string; platform: string };
export type RoleFilter = { search: string; type: string; module: string };
export const initialUsers: UserFilter = { search: "", status: "", role: "", brand: "", platform: "" };
export const initialRoles: RoleFilter = { search: "", type: "", module: "" };

export function matchUser(user: UserRecord, filter: UserFilter) {
  const query = filter.search.trim().toLowerCase();
  if (query && ![user.username, user.display_name].some(v => v?.toLowerCase().includes(query))) return false;
  if (filter.status && user.is_active !== (filter.status === "active")) return false;
  if (filter.role && !user.roles.includes(filter.role)) return false;
  if (filter.platform) {
    const pIds = user.platform_ids?.length ? user.platform_ids : (user.platforms ?? []).map(p => p.id);
    if (filter.platform === "none") {
      if (pIds.length) return false;
    } else if (!pIds.includes(Number(filter.platform))) {
      return false;
    }
  }
  if (!filter.brand) return true;
  const allBrands = user.roles.includes("super_admin");
  const ids = user.brand_ids?.length ? user.brand_ids : (user.brands ?? []).map(b => b.id);
  return filter.brand === "none" ? !allBrands && !ids.length : allBrands || ids.includes(Number(filter.brand));
}

export function matchRole(role: RoleRecord, filter: RoleFilter, definitions: Map<string, PermissionDef>) {
  if (filter.type && role.is_system !== (filter.type === "system")) return false;
  const query = filter.search.trim().toLowerCase();
  const matches = (text?: string | null) => text?.toLowerCase().includes(query);
  const nameMatch = !query || [role.code, role.name, role.description].some(matches);
  if (!filter.module && nameMatch) return true;
  return role.permissions.some(code => {
    const permission = definitions.get(code);
    if (filter.module && filter.module !== permission?.module) return false;
    return nameMatch || matches(code) || matches(permission?.name) ||
      (permission && matches(PERMISSION_MODULE_LABELS[permission.module]));
  });
}

export function permissionGroups(
  permissions: PermissionDef[], selected: ReadonlySet<string>, query: string, onlySelected: boolean
) {
  const keyword = query.trim().toLowerCase();
  const grouped = new Map<string, PermissionDef[]>();
  for (const permission of permissions) {
    const key = permission.module || "other";
    if (!grouped.has(key)) grouped.set(key, []);
    grouped.get(key)!.push(permission);
  }
  return Array.from(grouped, ([key, items]) => {
    const label = PERMISSION_MODULE_LABELS[key] || key;
    const matches = items.filter(p =>
      (!onlySelected || selected.has(p.code)) &&
      [label, p.name, p.code].some(value => value.toLowerCase().includes(keyword))
    );
    const count = items.filter(p => selected.has(p.code)).length;
    return { key, label, matches, count, total: items.length };
  }).filter(group => group.matches.length);
}

// Search and module selection must never affect permissions outside the current rows.
export function setPermissionsChecked(previous: ReadonlySet<string>, items: PermissionDef[], checked: boolean) {
  const next = new Set(previous);
  for (const p of items) {
    if (checked) next.add(p.code);
    else next.delete(p.code);
  }
  return next;
}

export interface PermissionTreeNode {
  key: string;
  label: string;
  fullLabel: string;
  defaultExpanded?: boolean;
  matches: PermissionDef[];
  count: number;
  total: number;
  badgeCount: number;
  children: PermissionTreeNode[];
}

export interface PermissionTreeSection {
  key: string;
  label: string;
  nodes: PermissionTreeNode[];
}

type TreeLeafSpec = { kind: "leaf"; module: string; label: string };
type TreeGroupSpec = {
  kind: "group";
  key: string;
  label: string;
  defaultExpanded: boolean;
  children: Array<{ module: string; label: string }>;
};
type TreeSectionSpec = {
  key: string;
  label: string;
  items: Array<TreeLeafSpec | TreeGroupSpec>;
};

const PERMISSION_TREE_LAYOUT: TreeSectionSpec[] = [
  {
    key: "main",
    label: "业务模块",
    items: [
      { kind: "leaf", module: "live", label: "直播监控" },
      {
        kind: "group",
        key: "group:materials",
        label: "包装台账",
        defaultExpanded: true,
        children: [
          { module: "material", label: "素材台账" },
          { module: "order", label: "包装订单" },
          { module: "automation", label: "自动化规则" },
        ],
      },
      { kind: "leaf", module: "clip_lab", label: "剪辑工作台" },
      { kind: "leaf", module: "comment", label: "包装内容库" },
      { kind: "leaf", module: "visibility", label: "视频可见性" },
      { kind: "leaf", module: "feishu", label: "飞书通知" },
    ],
  },
  {
    key: "admin",
    label: "系统管理",
    items: [
      { kind: "leaf", module: "brand", label: "品牌与商品" },
      { kind: "leaf", module: "rbac", label: "用户与权限" },
      { kind: "leaf", module: "announcement", label: "站内公告" },
      { kind: "leaf", module: "audit", label: "操作日志" },
      {
        kind: "group",
        key: "group:system",
        label: "系统设置",
        defaultExpanded: false,
        children: [
          { module: "sys_oauth", label: "磁力引擎开放平台" },
          { module: "sys_sandbase", label: "SandBase 短链池" },
          { module: "sys_haichuang", label: "嗨创凭据池" },
          { module: "sys_goods", label: "嗨创商品配置" },
          { module: "sys_dsp_web", label: "金牛网页后台账号" },
          { module: "sys_creator", label: "快手创作者账号" },
          { module: "sys_params", label: "全局系统参数" },
          { module: "sys_session_alert", label: "账号失效告警" },
        ],
      },
    ],
  },
];

function buildLeafNode(
  moduleKey: string,
  label: string,
  items: PermissionDef[],
  selected: ReadonlySet<string>,
  keyword: string,
  onlySelected: boolean,
  extraHighlight?: ReadonlySet<string>,
  parentLabel?: string,
): PermissionTreeNode {
  const moduleLabel = PERMISSION_MODULE_LABELS[moduleKey] || moduleKey;
  const searchTexts = [parentLabel, label, moduleLabel].filter((v): v is string => Boolean(v));
  const matches = items.filter(p =>
    (!onlySelected || selected.has(p.code)) &&
    (!keyword || [...searchTexts, p.name, p.code].some(v => v.toLowerCase().includes(keyword)))
  );
  const count = items.filter(p => selected.has(p.code)).length;
  const badgeCount = extraHighlight ? items.filter(p => extraHighlight.has(p.code)).length : 0;
  return {
    key: moduleKey,
    label,
    fullLabel: parentLabel ? `${parentLabel} / ${label}` : label,
    matches,
    count,
    total: items.length,
    badgeCount,
    children: [],
  };
}

export function buildPermissionTree(
  permissions: PermissionDef[],
  selected: ReadonlySet<string>,
  query: string,
  onlySelected: boolean,
  extraHighlight?: ReadonlySet<string>,
): PermissionTreeSection[] {
  const keyword = query.trim().toLowerCase();
  const grouped = new Map<string, PermissionDef[]>();
  for (const permission of permissions) {
    const key = permission.module || "other";
    if (!grouped.has(key)) grouped.set(key, []);
    grouped.get(key)!.push(permission);
  }

  const consumed = new Set<string>();
  const sections: PermissionTreeSection[] = [];

  for (const spec of PERMISSION_TREE_LAYOUT) {
    const nodes: PermissionTreeNode[] = [];
    for (const item of spec.items) {
      if (item.kind === "leaf") {
        const list = grouped.get(item.module);
        if (!list?.length) continue;
        consumed.add(item.module);
        const node = buildLeafNode(item.module, item.label, list, selected, keyword, onlySelected, extraHighlight);
        if (node.matches.length > 0) nodes.push(node);
      } else {
        const allChildNodes: PermissionTreeNode[] = [];
        for (const childSpec of item.children) {
          const list = grouped.get(childSpec.module);
          if (!list?.length) continue;
          consumed.add(childSpec.module);
          allChildNodes.push(
            buildLeafNode(childSpec.module, childSpec.label, list, selected, keyword, onlySelected, extraHighlight, item.label)
          );
        }
        const visibleChildren = allChildNodes.filter(c => c.matches.length > 0);
        if (visibleChildren.length === 0) continue;
        const count = allChildNodes.reduce((sum, c) => sum + c.count, 0);
        const total = allChildNodes.reduce((sum, c) => sum + c.total, 0);
        const badgeCount = allChildNodes.reduce((sum, c) => sum + c.badgeCount, 0);
        nodes.push({
          key: item.key,
          label: item.label,
          fullLabel: item.label,
          defaultExpanded: item.defaultExpanded,
          matches: visibleChildren.flatMap(c => c.matches),
          count,
          total,
          badgeCount,
          children: visibleChildren,
        });
      }
    }
    sections.push({ key: spec.key, label: spec.label, nodes });
  }

  const unknownNodes: PermissionTreeNode[] = [];
  for (const [moduleKey, list] of grouped.entries()) {
    if (consumed.has(moduleKey) || !list.length) continue;
    const label = PERMISSION_MODULE_LABELS[moduleKey] || moduleKey;
    const node = buildLeafNode(moduleKey, label, list, selected, keyword, onlySelected, extraHighlight);
    if (node.matches.length > 0) unknownNodes.push(node);
  }
  if (unknownNodes.length > 0) {
    const adminSection = sections.find(s => s.key === "admin");
    if (adminSection) adminSection.nodes.push(...unknownNodes);
    else sections.push({ key: "admin", label: "系统管理", nodes: unknownNodes });
  }

  return sections.filter(s => s.nodes.length > 0);
}

export function findPermissionTreeNode(
  sections: PermissionTreeSection[],
  key: string,
): PermissionTreeNode | undefined {
  if (key) {
    for (const section of sections) {
      for (const node of section.nodes) {
        if (node.key === key) return node;
        for (const child of node.children) {
          if (child.key === key) return child;
        }
      }
    }
  }
  return sections[0]?.nodes[0];
}
