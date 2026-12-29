import { useEffect, useState } from "react";
import { ChevronDown, ChevronUp, ExternalLink, History, Radio, Link2, PencilLine } from "lucide-react";
import { Modal, ModalActions, ModalButton } from "@/components/Modal";
import { useConfirm } from "@/components/ConfirmDialog";
import { useToast } from "@/components/Toast";
import { report, type MediaSource } from "@/lib/precheck";
import { commercialReview, compatibleDuration, parseReviews, reviewKey, reviewMessage, storageKey,
  type XingtuNote, type XingtuReview } from "@/lib/xingtu";
import "./xingtu.css";

const clock = (at?: number) => at ? new Date(at).toLocaleTimeString("zh-CN",{hourCycle:"h23"}) : "—";
const date = (at?: number) => at ? new Date(at).toLocaleString("zh-CN",{hourCycle:"h23"}) : "—";
const duration = (s: number) => String(Math.floor(s/60)).padStart(2,"0")+":"+String(s%60).padStart(2,"0");
const status = {approved:"审核通过",rejected:"内容审核未通过",pending:"审核中"};
type Notes = Record<string,XingtuNote>;

function readLocal(key: string) {
  try { return JSON.parse(localStorage.getItem(key) || "null"); } catch { return null; }
}

function useReviews(key: string) {
  const [rows,setRows] = useState(() => parseReviews(readLocal(key)) || []);
  const [last,setLast] = useState(0);
  const [now,setNow] = useState(Date.now);
  const [cacheError,setCacheError] = useState(false);
  useEffect(() => {
    let previous = "";
    function read() {
      setNow(Date.now());
      window.postMessage({type:"hongmai.xingtu.read.v1"},location.origin);
    }
    function receive(event: MessageEvent) {
      const next = reviewMessage(event,window);
      if (!next) return;
      setLast(Date.now());
      setNow(Date.now());
      const json = JSON.stringify(next);
      if (previous === json) return;
      previous = json;
      setRows(next);
      try { localStorage.setItem(key,json); setCacheError(false); } catch { setCacheError(true); }
    }
    window.addEventListener("message",receive);
    window.addEventListener("focus",read);
    read();
    // This heartbeat only reads the extension's saved snapshot. The extension
    // owns the 10-minute timer and never rechecks Xingtu on a page refresh.
    const timer = window.setInterval(read,30000);
    return () => {
      window.clearInterval(timer);
      window.removeEventListener("message",receive);
      window.removeEventListener("focus",read);
      window.postMessage({type:"hongmai.xingtu.close.v1"},location.origin);
    };
  },[key]);
  return {rows,live:last>0 && now-last<75000,now,cacheError};
}

function EditNote({row,initial,onSave,close}:{row:XingtuReview;initial:XingtuNote;onSave:(v:XingtuNote)=>void;close:()=>void}) {
  const [name,setName] = useState(initial.name||"");
  const [ad,setAd] = useState(initial.commercial||"");
  const [note,setNote] = useState(initial.note||"");
  const [length,setLength] = useState(duration(row.durationSec || initial.durationSec || 0));
  const [error,setError] = useState("");
  function save() {
    const match = /^(\d{1,3})[:：]([0-5]\d)$/.exec(length.trim());
    if (!match) return setError("时长请填写分:秒，例如 0:46。");
    const seconds = Number(match[1])*60+Number(match[2]);
    if (row.durationSec && seconds!==row.durationSec) return setError("时长与星图自动读取的记录不一致。");
    onSave({...initial,name:name.trim(),commercial:ad.trim(),note:note.trim(),durationSec:seconds,
      commercialAt:ad.trim()===initial.commercial ? initial.commercialAt : ad.trim() ? Date.now() : undefined});
  }
  return <Modal open title="本机成片信息与审核补录" onClose={close}>
    <div className="grid gap-4 text-sm">
      <p className="theme-text-muted break-all">任务 {row.taskId} · 视频 {row.itemId}<br/>{row.uploadedAt} 上传</p>
      <label>成片名称<input className="theme-input w-full mt-1" value={name} maxLength={160} placeholder={row.title} onChange={e=>setName(e.target.value)}/></label>
      <label>送审时长（分:秒）<input readOnly={!!row.durationSec} className="theme-input w-full mt-1" value={length} onChange={e=>setLength(e.target.value)}/></label>
      <label>千川商业审核原文<textarea className="theme-input w-full mt-1" rows={4} maxLength={6000} value={ad} onChange={e=>setAd(e.target.value)}/></label>
      <label>修复备注<textarea className="theme-input w-full mt-1" rows={2} maxLength={2000} value={note} onChange={e=>setNote(e.target.value)}/></label>
      <p className="theme-text-muted text-xs">仅保存在当前浏览器和红脉工坊账号下。最新自动读取的意见优先展示，补录原文会保留在详情中。</p>
      {error && <p role="alert" className="badge-rose">{error}</p>}
      <ModalActions>
        <ModalButton variant="primary" onClick={save}>保存到本机</ModalButton>
      </ModalActions>
    </div>
  </Modal>;
}

export function XingtuFeedback({userId,source,onOpen}:{userId:number;source?:MediaSource;onOpen:(id:number)=>void}) {
  const key = storageKey(userId);
  const notesKey = key+":notes";
  const {rows,live,now,cacheError} = useReviews(key);
  const [notes,setNotes] = useState<Notes>(()=>readLocal(notesKey)||{});
  const [selected,setSelected] = useState("");
  const [fold,setFold] = useState<boolean>();
  const [dialog,setDialog] = useState<"edit"|"detail">();
  const {showToast} = useToast();
  const confirm = useConfirm();
  useEffect(()=>{
    function sync(e:StorageEvent) {if(e.key===notesKey) setNotes(readLocal(notesKey)||{});}
    window.addEventListener("storage",sync);
    return ()=>window.removeEventListener("storage",sync);
  },[notesKey]);
  const linked = source?.id && rows.find(r=>r.itemId && notes[reviewKey(r)]?.outputId===source.id);
  const row = rows.find(r=>reviewKey(r)===selected) || linked || rows[0];
  const version = row && reviewKey(row);
  useEffect(()=>{setDialog(undefined);},[version]);
  useEffect(()=>{setFold(undefined);setSelected("");},[source]);
  const meta = notes[version] || {};
  const ad = row && commercialReview(row,meta);
  const seconds = row?.durationSec || meta.durationSec;
  const attached = !!source?.id && meta.outputId===source.id;
  const hidden = fold ?? (!row || (!!source && !attached));
  const title = (r:XingtuReview) => notes[reviewKey(r)]?.name || r.title || "任务 "+r.taskId;
  function save(value:XingtuNote) {
    const current = readLocal(notesKey) || {};
    if (JSON.stringify(current[version]||{})!==JSON.stringify(meta)) {
      showToast("另一窗口已更新记录，请重新核对","error"); setNotes(current); setDialog(undefined); return;
    }
    const next = {...current,[version]:value};
    try {localStorage.setItem(notesKey,JSON.stringify(next));}
    catch {showToast("本机存储不可用，请检查浏览器设置","error");return;}
    setNotes(next);
    setDialog(undefined);
  }
  async function bind() {
    if (!source?.id || !row.itemId) return;
    if (!attached && !compatibleDuration(row,meta,source.seconds||0)) {
      showToast("当前成片与星图送审时长不一致，无法关联","error"); return;
    }
    const action = attached ? "解除关联" : "关联当前成片";
    if (await confirm({title:action,message:attached ? "仅移除本机关联，保留审核记录和原片。" :
      "请核对「"+source.name+"」与星图视频 "+row.itemId+" 为同一版。确认后会替换此条记录的本机关联。", confirmText:action})) {
      save({...meta,outputId:attached?undefined:source.id});
    }
  }
  return <section className="glass-panel pc-xt" aria-label="星图审核反馈">
    <div className="pc-xt-head">
      <button onClick={()=>setFold(!hidden)} className="pc-xt-toggle" aria-expanded={!hidden}>
        <Radio size={17}/><strong>星图审核反馈</strong>
        <span className={"pc-xt-led "+(live?"is-live":"")}>{live?"插件已连接":row?"离线记录":"未连接"}</span>
        {hidden && row && <span className={"pc-xt-state "+row.status}>{attached?"已关联 · ":source?"未关联 · ":""}{status[row.status]}</span>}
        {hidden?<ChevronDown size={15}/>:<ChevronUp size={15}/>}
      </button>
      {!hidden && row && <div className="pc-xt-controls">
        {rows.length>1 && <select className="theme-select" aria-label="选择星图审核记录" value={version} onChange={e=>setSelected(e.target.value)}>
          {rows.map(r=><option key={reviewKey(r)} value={reviewKey(r)} title={title(r)}>{r.archived?"历史":r.active?"跟踪中":"已停止"} · {r.uploadedAt.slice(5,16)} · 尾号 {r.taskId.slice(-5)}</option>)}
        </select>}
        <button onClick={()=>setDialog("detail")}><History size={15}/>审核详情</button>
      </div>}
    </div>
    {!hidden && <>
      {!live && <p className="pc-xt-tip">{row?"当前仅展示上次保存的记录。":""}请在已登录星图且启用了红脉工坊版跟踪插件的 Chrome 中打开本页。</p>}
      {live && !row && <p className="pc-xt-tip">在星图任务详情页点击插件，选择「开始只读跟踪」。保留专用标签页，审核意见将自动回填到这里。</p>}
      {cacheError && <p role="alert">浏览器存储已满，本次读取未缓存。</p>}
      {row && <>
        <div className="pc-xt-title"><span className={"pc-xt-state "+row.status}>{status[row.status]}</span>
          <h2>{title(row)}</h2>
          <a href={"https://www.xingtu.cn/sup/creator/submission/detail/"+row.taskId} target="_blank" rel="noopener noreferrer">星图原任务 <ExternalLink size={13}/></a>
        </div>
        <div className="pc-xt-meta">任务 {row.taskId}　·　视频 {row.itemId||"尚未读取"}　·　{row.uploadedAt} 上传{seconds ? "　·　"+duration(seconds) : ""}</div>
        {source && <p className="pc-xt-tip">{attached ? "已关联当前成片 #"+source.id : "当前视频未与此记录关联，请先核对送审版本。"}</p>}
        <div className="pc-xt-grid">
          <div><h3>星图内容审核</h3><p>{(row.reason||row.summary||status[row.status]).replace(/\s*在线申诉\s*$/u,"")}</p></div>
          <div><h3>千川商业审核 {ad && <small>{ad.source} · {clock(ad.at)}</small>}</h3><p>{ad?.text||"星图详情尚未提供可核实的商业审核意见。"}</p></div>
        </div>
        {meta.note && <p className="pc-xt-tip">修复备注　{meta.note}</p>}
        {row.warning && <p className="pc-xt-tip" role="alert">{row.warning}</p>}
        <div className="pc-xt-foot">
          <span>{!live?"上次记录":row.archived?"历史版本":row.active?(row.auto?"跟踪中":"只读跟踪中"):"已停止"}
            {"　·　最近读取 "+date(row.checked)+"　·　完整读取 "+row.fullReads+" 次"}
            {live && row.active && !!row.due && (now>row.due+60000?"　·　复查延迟，请检查专用标签页":"　·　预计 "+clock(row.due)+" 复查")}</span>
          {meta.outputId && !attached && <button onClick={()=>onOpen(meta.outputId!)}>打开关联成片 #{meta.outputId}</button>}
          {source?.id && row.itemId && <button onClick={bind}><Link2 size={14}/>{attached?"解除关联":"关联当前成片"}</button>}
          {row.itemId && <button onClick={()=>setDialog("edit")}><PencilLine size={14}/>本机补录</button>}
        </div>
      </>}
    </>}
    {dialog==="edit" && row && <EditNote key={version} row={row} initial={meta} close={()=>setDialog(undefined)} onSave={save}/>}
    {dialog==="detail" && row && <Modal open title="星图审核详情" onClose={()=>setDialog(undefined)}>
      <div className="grid gap-3 text-sm whitespace-pre-wrap break-words">
        <strong>{title(row)}</strong>
        <div className="theme-text-muted">任务 {row.taskId} · 视频 {row.itemId||"待核实"}<br/>{row.uploadedAt} 上传 · {status[row.status]}</div>
        {row.title!==title(row) && <p>{row.title}</p>}
        <p>{row.reason||row.summary}</p>
        {row.previousComplete && <p>上次完整读取（{date(row.previousComplete.at)}）{"\n"}{row.previousComplete.reason}</p>}
        {row.commercial && <p>商业审核 · {row.commercialPrevious?"历史意见":"自动读取"} · {date(row.commercialAt)}{"\n"}{row.commercial}</p>}
        {meta.commercial && <p>商业审核 · 本机补录 · {date(meta.commercialAt)}{"\n"}{meta.commercial}</p>}
        {row.reply && <p>客服回复（待核对）{"\n"}{row.reply}</p>}
        {meta.note && <p>修复备注　{meta.note}</p>}
        <details><summary className="cursor-pointer">跟踪记录 · 完整读取 {row.fullReads} 次</summary>
          {row.history.slice().reverse().map((h,i)=><p key={i} className="mt-2 theme-text-muted">{date(h.at)}　{h.label}</p>)}</details>
        <ModalActions>
          <ModalButton onClick={()=>report({review:row,local:meta},title(row))}>导出本条审核记录</ModalButton>
        </ModalActions>
      </div>
    </Modal>}
  </section>;
}
