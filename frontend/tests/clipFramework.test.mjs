import assert from "node:assert/strict";
import test from "node:test";
import {
  FW_CLASSES, FW_LABEL_MAP, SG_FUNCTIONS, SG_LABEL_MAP, SUBJECT_ZONES, ZONE_LABEL_MAP,
  REPLACE_POLICY_META, CUT_TYPE_LABELS, PERSONA_ROLE_LABELS, subformsFor, fwMeta, sgMeta,
} from "../src/lib/clipFramework.ts";

test("六种框架均能按编码查找且保留独立标签", () => {
  assert.deepEqual(FW_CLASSES.map(c => c.code), [
    "FW_NARRATION", "FW_RECOMMEND", "FW_ONE_TAKE", "FW_INTERVIEW", "FW_PROMO", "FW_DRAMA",
  ]);
  for (const row of FW_CLASSES) {
    assert.equal(fwMeta(row.code), row);
    assert.equal(FW_LABEL_MAP[row.code], row.name_zh);
  }
});

test("一镜到底的子形式不会混入采访和促销", () => {
  assert.deepEqual(subformsFor("FW_ONE_TAKE").map(s => s.code),
    ["CONTRAST_TAKE", "DEMO_TAKE", "AMBIENCE_FLIP", "HOOK_TAKE"]);
  assert.equal(CUT_TYPE_LABELS.LONG_TAKE, "一镜长镜头");
  const codes = FW_CLASSES.flatMap(c => subformsFor(c.code).map(s => s.code));
  assert.equal(new Set(codes).size, codes.length);
});

test("推荐是框架类型，信任背书是营销功能，人物身份单独标注", () => {
  assert.equal(fwMeta("FW_RECOMMEND").name_zh, "KOL/KOC推荐");
  assert.equal(sgMeta("SG_TRUST").name_zh, "信任背书");
  assert.ok(subformsFor("FW_RECOMMEND").some(f => f.code === "ENDORSE"));
  assert.notEqual(PERSONA_ROLE_LABELS.KOL, PERSONA_ROLE_LABELS.KOC);
  assert.equal(subformsFor("SG_TRUST").length, 0);
});

test("八种营销功能均能独立查找，无重复和跨层编码", () => {
  assert.equal(SG_FUNCTIONS.length, 8);
  assert.equal(Object.keys(SG_LABEL_MAP).length, 8);
  for (const entry of SG_FUNCTIONS) {
    assert.equal(sgMeta(entry.code), entry);
    assert.equal(SG_LABEL_MAP[entry.code], entry.name_zh);
    assert.ok(!Object.hasOwn(FW_LABEL_MAP, entry.code));
  }
});

test("替换范围区分自由替换、整组互换和锁定", () => {
  assert.equal(REPLACE_POLICY_META.FREE.label, "自由替换");
  assert.equal(REPLACE_POLICY_META.GROUP_ONLY.label, "仅整组互换");
  assert.equal(REPLACE_POLICY_META.LOCKED.label, "口型/情节锁定");
  assert.equal(new Set(Object.values(REPLACE_POLICY_META).map(p => p.short)).size, 3);
});

test("主体区域映射完整，面部与实测区域分开", () => {
  assert.equal(Object.keys(ZONE_LABEL_MAP).length, SUBJECT_ZONES.length);
  for (const zone of SUBJECT_ZONES) assert.equal(ZONE_LABEL_MAP[zone.code], zone.name_zh);
  assert.equal(ZONE_LABEL_MAP.ZONE_FACE, "全脸·半脸");
  assert.equal(ZONE_LABEL_MAP.ZONE_HAND_ARM, "手背·手臂实测");
});

test("未知历史编码有展示兜底，不会带出其他框架的子形式", () => {
  assert.equal(fwMeta("unknown").code, "FW_NARRATION");
  assert.equal(sgMeta("unknown").code, "SG_PRODUCT");
  assert.deepEqual(subformsFor("unknown"), []);
});
