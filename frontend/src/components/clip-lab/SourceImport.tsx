import { useRef, useState } from "react";
import { ChevronDown, FileVideo2, FolderUp, UploadCloud, X } from "lucide-react";
import { BrandSpuPicker, type BrandSpuOption } from "@/components/BrandSpuPicker";
import { Modal, ModalActions, ModalButton } from "@/components/Modal";
import { useToast } from "@/components/Toast";
import { useClipUploads, type Batch } from "@/components/ClipUploadQueue";
import type { BrandTreeItem } from "@/types/api";
import { formatUploadSpeed, uploadPercent, uploadResult } from "@/lib/clipProgress";
import { ProgressBar } from "./ClipProgress";

export function formatBytes(bytes: number) {
  if (bytes < 1024 ** 2) return Math.ceil(bytes / 1024) + " KB";
  if (bytes < 1024 ** 3) return (bytes / 1024 ** 2).toFixed(1) + " MB";
  return (bytes / 1024 ** 3).toFixed(2) + " GB";
}

function problem(file: File) {
  if (!file.size) return "空文件";
  if (!file.type.startsWith("video/") && !/\.(mp4|mov|m4v|mkv|webm|avi|flv|ts|mts|m2ts|mpeg|mpg|wmv|mxf|ogv|3gp)$/i.test(file.name)) {
    return "请选择视频文件";
  }
  return "";
}

const captions = {
  pending: "待上传", running: "上传中", done: "已导入", duplicate: "视频已存在，无需重复导入",
  error: "上传失败", cancelled: "已取消",
};

type FilterBatch = (batch: Batch) => void;

export function ImportProgress({ onFilter, material = false }: { onFilter?: FilterBatch; material?: boolean }) {
  const { batch, failures } = useClipUploads();
  const destination = material ? "material" : "benchmark";
  return <>
    {batch?.destination === destination && <BatchProgress key={batch.id} batch={batch} onFilter={onFilter} uploading />}
    {failures.filter(item => item.destination === destination).map(item =>
      <BatchProgress key={item.id} batch={item} onFilter={onFilter} uploading={false} />)}
  </>;
}

function BatchProgress({ batch, uploading, onFilter }: { batch: Batch; uploading: boolean; onFilter?: FilterBatch }) {
  const { busy, dismiss, retry, cancel } = useClipUploads();
  const [expanded, setExpanded] = useState<boolean>();
  const material = batch.destination === "material";
  const resolved = batch.items.filter(item => item.state === "done" || item.state === "duplicate");
  const errors = batch.items.filter(item => item.state === "error").length;
  const visible = expanded ?? errors > 0;
  const percent = uploadPercent(batch.items);
  const speed = uploading && batch.speedBytesPerSec ? formatUploadSpeed(batch.speedBytesPerSec) : "";
  const total = batch.items.filter(item => item.state !== "cancelled").length;
  return <section className="glass-panel rounded-2xl overflow-hidden">
    <div className="flex flex-wrap items-center gap-3 px-4 py-3 text-sm">
      <button className="flex flex-wrap gap-2 items-center" aria-expanded={visible} onClick={() => setExpanded(!visible)}>
        <FolderUp size={17} className="theme-text-accent" />
        {batch.product} {uploading ? <>
          上传中 <span className="theme-text-accent tabular-nums">{percent}%</span>
          {speed && <span className="theme-text-muted tabular-nums">{speed}</span>}
          <span className="theme-text-muted tabular-nums">{resolved.length} / {total} 条</span>
          {errors > 0 && <span className="text-[var(--badge-rose-text)]">{errors} 条失败</span>}
        </> : <span role="status" className="text-[var(--tone-rose-text)]">{uploadResult(batch.destination, batch.items).message}</span>}
        <ChevronDown size={15} className={visible ? "rotate-180" : ""} />
      </button>
      {onFilter && (uploading || resolved.length > 0) && <button className="ml-auto text-xs theme-text-accent" onClick={() => onFilter(batch)}>
        {material ? "查看进度与校对" : "查看本批"}
      </button>}
      {!uploading && <button className={onFilter && resolved.length ? "theme-text-muted" : "ml-auto theme-text-muted"}
        aria-label="关闭批次明细" onClick={() => dismiss(batch.id)}><X size={16} /></button>}
    </div>
    {uploading && <ProgressBar label="视频上传进度" percent={percent} />}
    {visible && <div className="max-h-48 overflow-auto px-4 pb-2">{batch.items.map((item, i) =>
      (uploading || item.state === "error") &&
      <div key={i} className="flex gap-3 py-2 text-xs items-center border-t border-[var(--border-subtle)]">
        <span className="truncate flex-1" title={item.file.name}>{item.file.name}</span>
        <span className="theme-text-muted max-w-[50%] break-words">
          {item.state === "error"
            ? item.error
            : item.state === "duplicate" && item.existingName
              ? `与已上传《${item.existingName}》${item.existingCreator ? `（${item.existingCreator}）` : ""}内容一致，已跳过`
              : captions[item.state]}
          {item.state === "running" && " " + uploadPercent([item]) + "%"}
        </span>
        {item.state === "error" && <button className="theme-text-accent disabled:opacity-50" disabled={busy && !uploading}
          onClick={() => retry(batch, i)}>续传</button>}
        {item.state === "pending" && <button onClick={() => cancel(i)}>取消</button>}
      </div>)}</div>}
  </section>;
}

interface ImportProps {
  material?: boolean;
  tree: BrandTreeItem[];
  selectedBrand: number | null;
  selectedSpu: number | null;
  memoryKey: string;
  initialFiles: File[];
  onClose: () => void;
  onSubmit: (brand: number, spu: number) => void;
}

export function SourceImport({ tree, selectedBrand, selectedSpu, memoryKey, initialFiles, onClose, onSubmit, material = false }: ImportProps) {
  const { submit, busy } = useClipUploads();
  const { showToast } = useToast();
  const picker = useRef<HTMLInputElement>(null);
  const products = tree.flatMap(brand => brand.spus.map(spu => ({ brand, spu })));
  const choices = products.filter(p => !selectedBrand || selectedBrand === p.brand.id);
  // A catalog import can reuse an old numeric ID for a different product.
  const productKey = memoryKey + ":v2";
  const [lastSpu] = useState(() => localStorage.getItem(productKey));
  const identity = ({ brand, spu }: BrandSpuOption) => JSON.stringify([brand.id, brand.name, spu.id, spu.name]);
  const preferred = choices.find(p => selectedSpu ? p.spu.id === selectedSpu : identity(p) === lastSpu)
    ?? (choices.length === 1 ? choices[0] : undefined);
  const [picked, setProductId] = useState<number>();
  const productId = picked ?? preferred?.spu.id ?? 0;
  const product = products.find(p => p.spu.id === productId);
  const [files, setFiles] = useState<File[]>(initialFiles);
  const [dragging, setDragging] = useState(false);

  function append(list: FileList | null) {
    const incoming = Array.from(list ?? []);
    if (incoming.length) setFiles(prev => [...prev, ...incoming]);
  }
  function send() {
    if (!files.length || !product || busy) return;
    if (files.some(problem)) {
      showToast("请先移除列表中标记的无效文件", "warning");
      return;
    }
    const { brand, spu } = product;
    submit(files, brand.id, spu.id, spu.name, material ? "material" : "benchmark");
    localStorage.setItem(productKey, identity(product));
    onSubmit(brand.id, spu.id);
  }
  return <Modal open onClose={onClose} title={material ? "导入原料视频" : "导入对标视频"}>
    <BrandSpuPicker label="导入到" products={products} selected={product} onSelect={setProductId} />
    <input ref={picker} type="file" multiple hidden accept="video/*,.mkv,.mov,.m4v,.webm" onChange={e => {
      append(e.target.files);
      e.target.value = "";
    }} />
    <button type="button" onClick={() => picker.current?.click()}
      onDragOver={e => { e.preventDefault(); setDragging(true); }}
      onDragLeave={() => setDragging(false)}
      onDrop={e => { e.preventDefault(); setDragging(false); append(e.dataTransfer.files); }}
      className={"@container flex w-full flex-col items-center justify-center gap-2 my-5 rounded-xl border border-dashed hover:bg-[var(--surface-hover)] " +
        "min-h-36 sm:min-h-[168px] px-3 pt-3 pb-6 text-balance " +
        (dragging ? "border-[var(--accent-1)] bg-[var(--surface-hover)]" : "border-[var(--border-strong)]")}>
      <UploadCloud size={28} className="theme-text-accent" />
      <span className="text-sm">拖入视频，或<span className="theme-text-accent">选择文件</span></span>
      <span className="text-xs theme-text-muted @max-3xs:min-h-8">{material ? "可多选 自动切割和入库，可在入库记录中校对" : "可多选 分析完成后即可一键生成"}</span>
    </button>
    {files.length > 0 && <>
      <div className="flex justify-between text-xs theme-text-muted mb-1">
        <span>已选 {files.length} 条 {formatBytes(files.reduce((sum, f) => sum + f.size, 0))}</span>
        <button onClick={() => setFiles([])}>清空</button>
      </div>
      <div className="max-h-44 overflow-auto">
        {files.map((file, i) => <div className="flex gap-2 py-2 text-sm items-center" key={i}>
          <FileVideo2 size={16} className="theme-text-muted" />
          <span className="flex-1 truncate" title={file.name}>{file.name}</span>
          {problem(file) ? <span className="text-xs text-[var(--badge-rose-text)]">{problem(file)}</span>
            : <span className="text-xs theme-text-muted">{formatBytes(file.size)}</span>}
          <button aria-label={"移除 " + file.name} onClick={() => setFiles(files.filter((_, k) => k !== i))}><X size={15} /></button>
        </div>)}
      </div>
    </>}
    <ModalActions className="pt-4">
      {files.length > 0 && <span className="text-xs theme-text-muted mr-auto max-sm:basis-full">已导入的视频不会重复处理</span>}
      <ModalButton onClick={onClose}>取消</ModalButton>
      <ModalButton variant="primary" disabled={busy || !product || !files.length} onClick={send}>
        确认导入{files.length > 0 ? " " + files.length + " 条" : ""}
      </ModalButton>
    </ModalActions>
  </Modal>;
}
