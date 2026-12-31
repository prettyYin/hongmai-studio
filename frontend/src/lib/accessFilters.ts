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
