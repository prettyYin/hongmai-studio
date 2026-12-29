import { useState, type ReactNode } from "react";
import { ChevronDown, Circle, Ellipsis, KeyRound, Link2, Pencil, Plus, QrCode, UserRound } from "lucide-react";
import { GlassCard } from "@/components/GlassCard";
import { PermissionGate } from "@/components/PermissionGate";
import { useAuth } from "@/lib/auth";
import { PERMS } from "@/lib/permissions";
import { formatDateTime } from "@/lib/format";
import type { KuaishouOAuthAccountItem } from "@/types/api";

const secondary = "theme-btn-secondary inline-flex items-center justify-center gap-2 rounded-xl px-3.5 h-9 text-sm font-medium whitespace-nowrap cursor-pointer";
const link = "inline-flex items-center gap-1.5 text-sm font-medium hover:text-[var(--accent-1)] cursor-pointer";
const row = "grid items-center gap-3 md:grid-cols-[1.2fr_1fr_1fr_11rem] md:px-3";

function Status({ tone, children }: { tone: "good" | "warning" | "neutral"; children: ReactNode }) {
  const color = tone === "good" ? "text-[var(--tone-emerald-text)]"
    : tone === "warning" ? "text-[var(--tone-amber-text)]" : "theme-text-muted";
  return <span className="inline-flex items-center gap-2 text-sm whitespace-nowrap">
    <Circle className={color} fill="currentColor" size={9} aria-hidden />{children}
  </span>;
}

interface AuthorizationProps {
  accounts: KuaishouOAuthAccountItem[];
  configured: boolean;
  loading: boolean;
  onApp: () => void;
  onClear: () => void;
  onBind: () => void;
  onManage: (item: KuaishouOAuthAccountItem, reauthorize: boolean) => void;
  onSync: (id: number) => void;
  onRenew: (id: number) => void;
  onRemove: (id: number) => void;
}

export function AuthorizationSettings({
  accounts, configured, loading, onApp, onClear, onBind, onManage, onSync, onRenew, onRemove,
}: AuthorizationProps) {
  const { can } = useAuth();
  const [expanded, setExpanded] = useState<number | null>(null);
  return <GlassCard data-tour="settings-oauth" className="p-4 sm:px-6 sm:py-5 space-y-4">
    <div className="flex items-center justify-between gap-3">
      <h2 className="font-bold text-lg sm:text-xl">快手授权</h2>
      {configured && <PermissionGate perm={PERMS.SYS_OAUTH_CREATE}>
        <button type="button" onClick={onBind}
          className="theme-btn-primary rounded-xl inline-flex gap-1.5 items-center px-3 sm:px-5 h-9 text-sm font-semibold cursor-pointer">
          <Plus size={16} />绑定账号
        </button>
      </PermissionGate>}
    </div>
    <div className="flex flex-wrap items-center gap-x-3 sm:gap-x-5 gap-y-2 rounded-xl bg-[var(--surface-alt)] border border-[var(--border-subtle)] px-3 sm:px-4 py-3.5">
      <span className="inline-flex items-center gap-2 text-sm sm:text-base font-semibold">
        <KeyRound size={18} className="theme-text-accent" />磁力引擎应用
      </span>
      <Status tone={configured ? "good" : "neutral"}>{configured ? "已配置" : loading ? "加载中" : "未配置"}</Status>
      {can(PERMS.SYS_OAUTH_UPDATE) ?
        <button type="button" className={configured ? link + " ml-auto" : "ml-auto theme-btn-primary rounded-xl px-3 h-9 text-sm cursor-pointer"} onClick={onApp} disabled={loading}>
          {configured ? <><Pencil size={15} />编辑</> : "配置应用"}
        </button> : configured && can(PERMS.SYS_OAUTH_DELETE) &&
          <button type="button" className={link + " ml-auto text-[var(--badge-rose-text)]"} onClick={onClear}>清除配置</button>}
    </div>
    {accounts.length === 0 ? (
      <p className="text-center py-4 theme-text-muted text-sm">
        {loading ? "正在加载…" : configured ? "暂无授权账号" : "配置应用后即可绑定快手账号"}
      </p>
    ) : <div>
      <div className={row + " hidden md:grid theme-table-head text-sm rounded-t-xl py-2"}>
        <span>账号</span><span>所属品牌</span><span>授权状态</span><span>操作</span>
      </div>
      {accounts.map(acc => {
        const open = expanded === acc.id;
        const expired = acc.status === "expired";
        const status = acc.status === "valid" ? "正常" : expired ? "已过期" : acc.status === "expiring" ? "即将过期" : "异常";
        return <div key={acc.id} className="border-b border-[var(--border-subtle)]">
          <div className={row + " grid-cols-[minmax(0,1fr)_auto] py-3 md:py-2.5 text-sm md:text-[15px]"}>
            <span className="font-medium break-all">{acc.account_name}</span>
            <span className="max-md:row-start-2 max-md:text-xs max-md:text-[var(--text-muted)] break-all">{acc.brand_name || "通用"}</span>
            <span className="max-md:col-start-2 max-md:row-start-1 max-md:justify-self-end">
              <Status tone={acc.status === "valid" ? "good" : "warning"}>{status}</Status>
            </span>
            <div className="flex items-center gap-2 justify-end md:justify-start">
              <PermissionGate perm={PERMS.SYS_OAUTH_UPDATE}>
                <button type="button" className={secondary + " min-w-24"} onClick={() => onManage(acc, expired)}>
                  {expired ? "重新授权" : "管理"}
                </button>
              </PermissionGate>
              <button type="button" aria-label={acc.account_name + "更多操作"} aria-expanded={open}
                onClick={() => setExpanded(open ? null : acc.id)}
                className="w-9 h-9 grid place-items-center rounded-xl cursor-pointer hover:bg-[var(--surface-hover)] aria-expanded:bg-[var(--surface-hover)]">
                <Ellipsis size={21} />
              </button>
            </div>
          </div>
          {open && <div className="p-3 rounded-xl mb-3 bg-[var(--surface-alt)] space-y-3 text-sm">
            <div className="flex flex-wrap items-center gap-x-4 gap-y-2">
              <span className="theme-text-muted mr-auto text-xs">{acc.next_auto_refresh_at
                ? "下次续期 " + formatDateTime(acc.next_auto_refresh_at) : "已启用自动续期"}</span>
              <PermissionGate perm={PERMS.SYS_OAUTH_UPDATE}>
                {expired && <button type="button" className={link} onClick={() => onManage(acc, false)}>编辑账号</button>}
                <button type="button" className={link} onClick={() => onSync(acc.id)}>同步广告主</button>
                <button type="button" className={link} onClick={() => onRenew(acc.id)}>立即续期</button>
              </PermissionGate>
              <PermissionGate perm={PERMS.SYS_OAUTH_DELETE}>
                <button type="button" className="text-[var(--badge-rose-text)] cursor-pointer" onClick={() => onRemove(acc.id)}>解除授权</button>
              </PermissionGate>
            </div>
            {acc.last_error && <p className="text-xs break-all text-[var(--badge-rose-text)]">{acc.last_error}</p>}
            <details>
              <summary className="cursor-pointer">广告主（{acc.advertiser_count}）</summary>
              <div className="mt-2 grid gap-2 sm:grid-cols-2 lg:grid-cols-3 max-h-56 overflow-y-auto">
                {(acc.advertisers?.length ? acc.advertisers : acc.advertiser_ids.map(advertiser_id =>
                  ({ advertiser_id, advertiser_name: null, company_name: null }))).map(adv =>
                  <div className="text-xs break-all" key={adv.advertiser_id} title={adv.company_name || undefined}>
                    {adv.advertiser_name || adv.company_name || "未获取昵称"}
                    <span className="theme-text-muted ml-2">{adv.advertiser_id}</span>
                  </div>)}
                {!acc.advertiser_count && <span className="theme-text-muted text-xs">暂无广告主</span>}
              </div>
            </details>
          </div>}
        </div>;
      })}
    </div>}
  </GlassCard>;
}

interface WebLoginProps {
  creator?: boolean;
  count: number;
  issues: number;
  loading: boolean;
  onScan: () => void;
  onManual: () => void;
  children: ReactNode;
}

export function WebLoginRow({ creator, count, issues, loading, onScan, onManual, children }: WebLoginProps) {
  const [open, setOpen] = useState(false);
  const { can } = useAuth();
  const canAdd = can(creator ? PERMS.SYS_CREATOR_CREATE : PERMS.SYS_DSP_WEB_CREATE);
  const name = creator ? "快手创作者" : "磁力金牛";
  const Icon = creator ? UserRound : Link2;
  return <div className="border-b border-[var(--border-subtle)]">
    <div className="grid items-center gap-2 py-3 sm:py-2.5 grid-cols-[1fr_auto] sm:grid-cols-[2fr_2fr_auto]">
      <span className="text-sm sm:text-base font-semibold flex items-center gap-2.5"><Icon size={19} />{name}</span>
      <div className="max-sm:row-start-2">
        <Status tone={issues ? "warning" : count ? "good" : "neutral"}>
          {issues ? issues + " 个待处理" : count ? "已绑定 " + count + " 个" : loading ? "加载中" : "未绑定"}
        </Status>
      </div>
      <div className="flex gap-1.5 justify-end items-center max-sm:row-span-2 max-sm:col-start-2 max-sm:row-start-1">
        {canAdd && <button type="button" onClick={onScan} className={secondary} aria-label={name + "扫码登录"}>
          <QrCode size={16} />扫码登录
        </button>}
        {(canAdd || count > 0) && <button type="button" onClick={() => setOpen(!open)} aria-expanded={open}
          aria-label={name + "账号管理"} title="账号管理" className="inline-flex items-center gap-1 text-sm cursor-pointer h-9 px-1 hover:text-[var(--accent-1)]">
          {count > 0 && <span className="hidden lg:inline">管理</span>}
          <ChevronDown size={16} className={open ? "rotate-180" : ""} />
        </button>}
      </div>
    </div>
    {open && <div className="space-y-3 pb-4">
      {count > 0 && children}
      {canAdd && <button type="button" onClick={onManual} className={link + " theme-text-muted"}>使用 Cookie 登录</button>}
    </div>}
  </div>;
}
