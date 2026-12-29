import test from "node:test";
import assert from "node:assert/strict";
import {
  initialRoles, initialUsers, matchRole, matchUser, permissionGroups, setPermissionsChecked,
} from "../src/lib/accessFilters.ts";

const permissions = [
  { code: "clip_lab:read", name: "查看共享成片", module: "clip_lab" },
  { code: "clip_lab:export", name: "导出镜头片段", module: "clip_lab" },
  { code: "audit:read", name: "查看操作审计日志", module: "audit" },
];
const definitions = new Map(permissions.map(p => [p.code, p]));

test("用户名和昵称可与角色、品牌、状态组合筛选", () => {
  const user = { username: "Luna", display_name: "小月", roles: ["ops", "viewer"], brands: [{ id: 5 }], is_active: false };
  const criteria = { role: "ops", brand: "5", status: "inactive", search: " luna " };
  assert.ok(matchUser(user, criteria));
  assert.ok(matchUser(user, { ...criteria, search: "小月" }));
  for (const change of [{ brand: "6" }, { role: "admin" }, { status: "active" }, { search: "星" }]) {
    assert.equal(matchUser(user, { ...criteria, ...change }), false);
  }
});

test("超级管理员可查看所有品牌，未分配品牌只匹配普通账号", () => {
  const admin = { roles: ["super_admin"], brand_ids: [] };
  assert.ok(matchUser(admin, { ...initialUsers, brand: "16" }));
  assert.equal(matchUser(admin, { ...initialUsers, brand: "none" }), false);
  assert.ok(matchUser({ roles: [] }, { ...initialUsers, brand: "none" }));
});

test("角色搜索支持名称、权限和编码，限定模块时只匹配模块内权限", () => {
  const role = { name: "剪辑师", code: "editor", is_system: false, permissions: ["clip_lab:export", "audit:read"] };
  const matches = change => matchRole(role, { ...initialRoles, ...change }, definitions);
  for (const search of ["剪辑师", "EDITOR", "导出镜头", "剪辑工作台", "clip_lab:export"]) assert.ok(matches({ search }));
  assert.equal(matches({ type: "system" }), false);
  assert.equal(matches({ module: "audit", search: "导出镜头" }), false);
  assert.ok(matches({ type: "custom", module: "audit" }));
});

test("仅看已选和搜索不影响模块总数，批量操作只改动可见选项", () => {
  const selected = new Set(["clip_lab:read", "audit:read", "legacy"]);
  assert.equal(permissionGroups(permissions, selected, "导出", true).length, 0);
  const [group] = permissionGroups(permissions, selected, "导出", false);
  assert.equal(group.count, 1);
  assert.equal(group.total, 2);
  const added = setPermissionsChecked(selected, group.matches, true);
  assert.equal(added.size, 4);
  assert.deepEqual(setPermissionsChecked(added, group.matches, false), selected);
  assert.equal(selected.size, 3);
});
