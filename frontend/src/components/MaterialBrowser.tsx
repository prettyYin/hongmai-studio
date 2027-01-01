import type { RefreshMedia } from "@/lib/mediaRefresh";
import { MediaImage } from "./MediaImage";
import { BrandSpuBadges } from "./BrandSpuBadges";
import { packagingState } from "@/lib/workspaceFilters";
import { useState, type MouseEvent } from "react";
import { CirclePlay, Copy, Film, Link, Play } from "lucide-react";
import { PermissionGate } from "./PermissionGate";
import { VisibilityStatusBadge, RenameStatusBadge } from "./StatusBadge";
import { VideoPreviewCell } from "./VideoPreviewCell";
import { formatDateTime } from "@/lib/format";
import { PERMS } from "@/lib/permissions";
import type { MaterialRecord } from "@/types/api";

interface Props {
  rows: MaterialRecord[];
  selected: Set<string>;
  all: boolean;
  onToggle: (id: string) => void;
  onAll: () => void;
  onDetails: (row: MaterialRecord) => void;
  onPlay: (row: MaterialRecord) => void;
  onCopyId: (event: MouseEvent, id: string) => void;
  onCopy: (event: MouseEvent, url?: string | null) => void;
  onRefresh: RefreshMedia;
  onPackage: (event: MouseEvent, row: MaterialRecord) => void;
}

function Packaging({ item }: { item: MaterialRecord }) {
  const state = packagingState(item);
  const color = {
    未包装: "theme-text-muted",
    包装中: "text-[var(--tone-sky-text)]",
    已包装: "text-[var(--tone-emerald-text)]",
    下单异常: "text-[var(--tone-rose-text)]",
  };
  return <span className={`hm-pkg-col ${color[state]}`}>{state}</span>;
}

export function MaterialBrowser({ rows, selected, all, onToggle, onAll, onDetails, onPlay, onCopy, onCopyId, onRefresh, onPackage }: Props) {
  const [focusId, setFocusId] = useState<number | null>(null);
  const item = rows.find(m => m.id === focusId) ?? rows[0];
  const name = (m: MaterialRecord) => m.photo_name || m.photo_id;
  const brand = (m: MaterialRecord) => m.brand_name || "未关联品牌";
  const product = (m: MaterialRecord) => m.spu_name || "未关联商品";
  const focus = (m: MaterialRecord) => {
    setFocusId(m.id);
    if (!window.matchMedia("(min-width: 1120px)").matches) onDetails(m);
  };

  return <section className="hm-browser" data-tour="materials-table" aria-label="素材列表">
    <div className="hm-list">
      <div className="hm-record hm-fields">
        <label><input type="checkbox" aria-label="全选本页" checked={all}
          ref={el => { if (el) el.indeterminate = !all && rows.some(m => selected.has(m.photo_id)); }}
          onChange={onAll} /><span>全选本页</span></label>
        <span>素材 ID</span><span>素材名称</span><span>品牌</span><span>商品</span><span>包装状态</span><span>导入时间</span>
      </div>
      {rows.map(m => <div className="hm-record" key={m.id} data-current={item.id === m.id}
        data-selected={selected.has(m.photo_id)}>
        <label><input aria-label={"选择 " + name(m)} type="checkbox" checked={selected.has(m.photo_id)}
          onChange={() => { setFocusId(m.id); onToggle(m.photo_id); }} /></label>
        <button type="button" className="hm-photo-id" aria-label={"复制素材 ID " + m.photo_id}
          title="复制素材 ID" onClick={e => onCopyId(e, m.photo_id)}>
          <span>{m.photo_id}</span><Copy size={14} aria-hidden />
        </button>
        <div className="hm-thumb">
          <VideoPreviewCell photoId={m.photo_id} photoName={m.photo_name} coverUrl={m.cover_url}
            videoUrl={m.video_url} onRequestRefreshMedia={onRefresh} onOpenModal={() => onPlay(m)} />
        </div>
        <button className="hm-record-main" onClick={() => focus(m)} type="button" title={name(m)}>
          <strong>{name(m)}</strong>
          <span className="hm-brand-col min-w-0" title={brand(m)}>
            {m.brand_name ? <BrandSpuBadges brand={m.brand_name} size="xs" className="flex-nowrap" /> : <span className="theme-text-muted text-xs">—</span>}
          </span>
          <span className="hm-spu-col min-w-0" title={product(m)}>
            {m.spu_name ? <BrandSpuBadges spu={m.spu_name} size="xs" className="flex-nowrap" /> : <span className="theme-text-muted text-xs">未关联商品</span>}
          </span>
          <Packaging item={m} /><time title={formatDateTime(m.created_at)}>{formatDateTime(m.created_at).slice(5,16)}</time>
        </button>
        <div className="hm-row-actions">
          <button type="button" aria-label="播放" title="播放" onClick={() => onPlay(m)}><CirclePlay /></button>
          <button type="button" aria-label="复制短链" title="复制短链" disabled={!m.short_url} onClick={e => onCopy(e, m.short_url)}><Link /></button>
          <button type="button" onClick={() => onDetails(m)}>详情</button>
        </div>
      </div>)}
    </div>
    <aside className="hm-inspector" aria-label="素材预览">
      <button type="button" className="hm-poster" aria-label="播放素材" key={item.id} onClick={() => onPlay(item)}>
        <MediaImage src={item.cover_url} alt={name(item)} fallback={<Film />} className="object-contain"
          onFailure={() => void onRefresh(item.photo_id)} />
        <span><Play fill="currentColor" /></span>
      </button>
      <div className="hm-inspector-actions">
        <h2>{name(item)}</h2>
        <button type="button" disabled={!item.short_url} className="theme-btn-secondary" onClick={e => onCopy(e, item.short_url)}>
          <Link size={16} />复制短链
        </button>
      </div>
      <dl>
        <dt>素材 ID</dt><dd>{item.photo_id}</dd>
        <dt>品牌</dt><dd><BrandSpuBadges brand={item.brand_name} fallback="未关联品牌" size="sm" /></dd>
        <dt>商品</dt><dd><BrandSpuBadges spu={item.spu_name} fallback="未关联商品" size="sm" /></dd>
        <dt>可见性</dt><dd><VisibilityStatusBadge status={item.visibility_status} /></dd>
        <dt>金牛标签</dt><dd><RenameStatusBadge status={item.rename_status} /></dd>
      </dl>
      <div className="hm-inspector-actions">
        <button type="button" className="theme-btn-secondary" onClick={() => onDetails(item)}>查看详情</button>
        <PermissionGate perm={PERMS.ORDER_CREATE}>
          <button type="button" className="theme-btn-primary" onClick={e => onPackage(e, item)}>去包装</button>
        </PermissionGate>
      </div>
    </aside>
  </section>;
}
