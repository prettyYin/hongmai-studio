// Xingtu IDs are 19-digit strings. A task may have many different uploads.
export interface XingtuReview {
  taskId: string;
  itemId: string;
  uploadedAt: string;
  title: string;
  status: "pending" | "approved" | "rejected";
  summary: string;
  reason: string;
  warning: string;
  active: boolean;
  archived: boolean;
  auto: boolean;
  checked: number;
  due: number;
  lastComplete: number;
  fullReads: number;
  durationSec: number;
  commercial: string;
  commercialAt: number;
  commercialPrevious: boolean;
  reply: string;
  history: {at: number; label: string}[];
  previousComplete?: {itemId: string; reason: string; at: number};
}

export interface XingtuNote {
  name?: string;
  commercial?: string;
  commercialAt?: number;
  durationSec?: number;
  note?: string;
  outputId?: number;
}

const validId = (id: unknown): id is string => typeof id === "string" && /^[1-9]\d{9,19}$/.test(id);
const short = (x: unknown, max = 6100) => typeof x === "string" ? x.slice(0,max) : "";
const count = (x: unknown) => typeof x === "number" && Number.isSafeInteger(x) && x > 0 ? x : 0;

export function parseReviews(value: unknown): XingtuReview[] | null {
  if (!Array.isArray(value)) return null;
  const result: XingtuReview[] = [];
  const seen = new Set<string>();
  for (const x of value) {
    if (!x || !validId(x.taskId) || (x.itemId && !validId(x.itemId)) ||
      !/^20\d\d-\d\d-\d\d \d\d:\d\d:\d\d$/.test(short(x.uploadedAt)) ||
      !["pending","approved","rejected"].includes(x.status)) return null;
    const key = x.taskId + "@" + x.uploadedAt;
    if (seen.has(key)) return null;
    seen.add(key);
    const previous = x.previousComplete;
    result.push({
      taskId:x.taskId, itemId:x.itemId || "", uploadedAt:x.uploadedAt, title:short(x.title,200),
      status:x.status, reason:short(x.reason), summary:short(x.summary,300), warning:short(x.warning,800),
      active:x.active===true, archived:x.archived===true, auto:x.auto===true,
      checked:count(x.checked), due:count(x.due), lastComplete:count(x.lastComplete),
      fullReads:count(x.fullReads), durationSec:count(x.durationSec),
      commercial:short(x.commercial), commercialAt:count(x.commercialAt),
      commercialPrevious:x.commercialPrevious===true, reply:short(x.reply,2000),
      history:Array.isArray(x.history) ? x.history.slice(-50).map((v: {at:number; label:string}) =>
        ({at:count(v?.at),label:short(v?.label,6500)})) : [],
      previousComplete:previous && previous.itemId===x.itemId && x.itemId ?
        {itemId:x.itemId,at:count(previous.at),reason:short(previous.reason)} : undefined,
    });
  }
  return result.sort((a,b) => Number(a.archived)-Number(b.archived) ||
    Number(b.active)-Number(a.active) || b.uploadedAt.localeCompare(a.uploadedAt));
}

export const reviewKey = (r: XingtuReview) => r.taskId+"@"+r.uploadedAt+"#"+r.itemId;
export const storageKey = (user: number) => "hongmai.precheck.xingtu.v1:"+user;

export function reviewMessage(e: MessageEvent, host: Window): XingtuReview[] | null {
  if (host.location.origin !== "http://127.0.0.1:15174" || host.location.pathname !== "/clip-lab/precheck" ||
    e.source !== host || e.origin !== host.location.origin || e.data?.type !== "hongmai.xingtu.data.v1") return null;
  return parseReviews(e.data.records);
}

export function commercialReview(r: XingtuReview, note: XingtuNote) {
  if (r.commercial && !r.commercialPrevious)
    return {source:"自动读取", text:r.commercial, at:r.commercialAt};
  if (note.commercial && (!r.commercial || (note.commercialAt || 0)>r.commercialAt))
    return {source:"本机补录", text:note.commercial, at:note.commercialAt};
  if (r.commercial) return {source:"历史意见，本轮未核实", text:r.commercial, at:r.commercialAt};
}

export function compatibleDuration(r: XingtuReview, note: XingtuNote, seconds: number) {
  const expected = r.durationSec || note.durationSec;
  return !expected || (Number.isFinite(seconds) && Math.abs(seconds-expected)<1);
}
