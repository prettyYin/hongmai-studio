import test from "node:test";
import assert from "node:assert/strict";
import {
  buildPermissionTree, findPermissionTreeNode, initialRoles, initialUsers, matchRole, matchUser,
  permissionGroups, setPermissionsChecked,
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

test("权限树按侧边栏层级分组，并支持默认展开与未知模块兜底", () => {
  const treePerms = [
    { code: "live:read", name: "查看直播监控", module: "live" },
    { code: "material:read", name: "查看素材", module: "material" },
    { code: "order:read", name: "查看订单", module: "order" },
    { code: "automation:read", name: "查看规则", module: "automation" },
    { code: "sys_oauth:read", name: "查看开放平台", module: "sys_oauth" },
    { code: "sys_params:update", name: "修改系统参数", module: "sys_params" },
    { code: "future_mod:read", name: "未来模块查看", module: "future_mod" },
  ];
  const selected = new Set(["material:read", "sys_oauth:read"]);
  const highlights = new Set(["order:read", "sys_params:update"]);
  const sections = buildPermissionTree(treePerms, selected, "", false, highlights);
  assert.deepEqual(sections.map(s => s.label), ["业务模块", "系统管理"]);

  const materials = findPermissionTreeNode(sections, "group:materials");
  assert.equal(materials.defaultExpanded, true);
  assert.equal(materials.count, 1);
  assert.equal(materials.total, 3);
  assert.equal(materials.badgeCount, 1);
  assert.deepEqual(materials.children.map(c => c.key), ["material", "order", "automation"]);

  const system = findPermissionTreeNode(sections, "group:system");
  assert.equal(system.defaultExpanded, false);
  assert.equal(system.count, 1);
  assert.equal(system.total, 2);
  assert.equal(system.badgeCount, 1);
  assert.deepEqual(system.children.map(c => c.key), ["sys_oauth", "sys_params"]);

  const orderNode = findPermissionTreeNode(sections, "order");
  assert.equal(orderNode.fullLabel, "包装台账 / 包装订单");

  const unknownNode = findPermissionTreeNode(sections, "future_mod");
  assert.equal(unknownNode.label, "future_mod");
  assert.equal(sections[1].nodes.some(n => n.key === "future_mod"), true);
});

test("权限树搜索和仅看已选保留父节点完整统计，并支持按父节点名称搜索", () => {
  const treePerms = [
    { code: "material:read", name: "查看素材", module: "material" },
    { code: "order:read", name: "查看订单", module: "order" },
    { code: "sys_oauth:read", name: "查看开放平台", module: "sys_oauth" },
    { code: "sys_params:read", name: "查看系统参数", module: "sys_params" },
  ];
  const selected = new Set(["material:read", "sys_params:read"]);

  const byParent = buildPermissionTree(treePerms, selected, "系统设置", false);
  assert.equal(byParent.length, 1);
  assert.equal(byParent[0].nodes[0].key, "group:system");
  assert.equal(byParent[0].nodes[0].matches.length, 2);

  const byChildAndSelected = buildPermissionTree(treePerms, selected, "包装", true);
  const materials = findPermissionTreeNode(byChildAndSelected, "group:materials");
  assert.equal(materials.count, 1);
  assert.equal(materials.total, 2);
  assert.equal(materials.children.length, 1);
  assert.equal(materials.children[0].key, "material");
  assert.equal(materials.matches.length, 1);

  assert.equal(findPermissionTreeNode(byChildAndSelected, "nonexistent").key, "group:materials");
});

test("业务模块中飞书通知排在视频可见性之后", () => {
  const orderPerms = [
    { code: "live:read", name: "查看直播监控", module: "live" },
    { code: "feishu:read", name: "查看飞书通知", module: "feishu" },
    { code: "material:read", name: "查看素材", module: "material" },
    { code: "visibility:read", name: "查看视频可见性", module: "visibility" },
  ];
  const sections = buildPermissionTree(orderPerms, new Set(), "", false);
  const mainKeys = sections[0].nodes.map(n => n.key);
  assert.ok(mainKeys.indexOf("visibility") < mainKeys.indexOf("feishu"));
});
