import { Power, QrCode } from "lucide-react";
import { PermissionGate } from "@/components/PermissionGate";
import { StatusBadge } from "@/components/StatusBadge";
import { formatBalance } from "@/lib/format";
import { PERMS } from "@/lib/permissions";
import type { CredentialPoolItem } from "@/types/api";

const actions = {
  sandbase: { update: PERMS.SYS_SANDBASE_UPDATE, remove: PERMS.SYS_SANDBASE_DELETE },
  yunyeka: { update: PERMS.SYS_HAICHUANG_UPDATE, remove: PERMS.SYS_HAICHUANG_DELETE },
  kuaishou_dsp_web: { update: PERMS.SYS_DSP_WEB_UPDATE, remove: PERMS.SYS_DSP_WEB_DELETE },
};

interface Props {
  provider: keyof typeof actions;
  items: CredentialPoolItem[];
  testingId: number | null;
  onEdit: (item: CredentialPoolItem) => void;
  onTest: (item: CredentialPoolItem) => void;
  onToggle: (item: CredentialPoolItem) => void;
  onRemove: (item: CredentialPoolItem) => void;
  onRelogin?: (item: CredentialPoolItem) => void;
}

function status(item: CredentialPoolItem) {
  if (!item.is_active || item.status === "disabled") return <StatusBadge variant="slate">已停用</StatusBadge>;
  if (item.status === "exhausted") return <StatusBadge variant="amber">额度不足</StatusBadge>;
  if (item.status === "error") return <StatusBadge variant="crimson">异常</StatusBadge>;
  return <StatusBadge variant="emerald">可用</StatusBadge>;
}

function identifier(item: CredentialPoolItem) {
  if (item.provider === "sandbase") return item.masked_summary?.api_key;
  if (item.provider === "yunyeka") return [
    item.public_identifier || item.masked_summary?.tokenId, item.masked_summary?.tokenKey,
  ].filter(Boolean).join(" · ");
  return [item.meta?.brand_name, item.meta?.oauth_account_name, item.public_identifier].filter(Boolean).join(" · ");
}

const button = "theme-btn-secondary inline-flex items-center gap-1.5 text-xs px-3 h-8 rounded-lg cursor-pointer disabled:opacity-50";

export function ServiceAccounts({ provider, items, testingId, onEdit, onTest, onToggle, onRemove, onRelogin }: Props) {
  const perm = actions[provider];
  return <div className="max-h-80 overflow-y-auto divide-y divide-[var(--border-subtle)]">
    {items.map(item => (
      <div key={item.id} className="flex flex-wrap py-3 gap-x-4 gap-y-2 items-center">
        <div className="min-w-0 flex-auto">
          <div className="flex flex-wrap items-center gap-2 text-sm">
            <span className="font-semibold break-all">{item.label}</span>
            {status(item)}
            {provider === "yunyeka" && item.meta?.balance != null &&
              <span className="theme-text-muted">余额 {formatBalance(item.meta.balance as number | string)}</span>}
          </div>
          <div className="mt-1 text-xs theme-text-muted break-all">{identifier(item)}</div>
          {item.last_error && <p className="text-xs mt-1 break-all text-[var(--badge-rose-text)]">{item.last_error}</p>}
        </div>
        <div className="flex flex-wrap items-center gap-2">
          {onRelogin && <PermissionGate perm={PERMS.SYS_DSP_WEB_RELOGIN}>
            <button type="button" className={button} onClick={() => onRelogin(item)}><QrCode size={14} />重新扫码</button>
          </PermissionGate>}
          <PermissionGate perm={perm.update}>
            <button type="button" className={button} onClick={() => onEdit(item)}>编辑</button>
            <button type="button" className={button} onClick={() => onTest(item)} disabled={testingId === item.id}>
              {testingId === item.id ? "检测中…" : provider === "yunyeka" ? "刷新余额" : "检测"}
            </button>
            <button type="button" className={button} onClick={() => onToggle(item)}
              aria-label={(item.is_active ? "停用" : "启用") + item.label} title={item.is_active ? "停用" : "启用"}>
              <Power size={14} />
            </button>
          </PermissionGate>
          <PermissionGate perm={perm.remove}>
            <button type="button" className="text-xs text-[var(--badge-rose-text)] px-2 py-2 cursor-pointer" onClick={() => onRemove(item)}>移除</button>
          </PermissionGate>
        </div>
      </div>
    ))}
  </div>;
}
