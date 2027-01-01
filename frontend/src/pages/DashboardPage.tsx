import { WorkspaceTitle } from "@/components/Layout";
import { useCallback, useEffect, useState } from "react";
import { useNavigate } from "react-router-dom";
import { motion } from "framer-motion";
import {
  Scissors,
  Bell,
  Clock,
  EyeOff,
  Layers,
  MessageSquareText,
  PackageCheck,
  Radio,
  RefreshCw,
  Wallet,
} from "lucide-react";
import { GlassCard } from "@/components/GlassCard";
import { LiveStatusBadge, OrderStatusBadge } from "@/components/StatusBadge";
import { api, unwrapList } from "@/lib/api";
import { useAuth } from "@/lib/auth";
import { formatBalance, formatDateTime, getPackagingKindLabel } from "@/lib/format";
import { PERMS } from "@/lib/permissions";
import type {
  LiveRoom,
  MaterialRecord,
  PackagingOrder,
  YunyekaAccountInfo,
} from "@/types/api";

const containerVariants = {
  hidden: { opacity: 0 },
  visible: {
    opacity: 1,
    transition: { staggerChildren: 0.06 },
  },
};

const itemVariants = {
  hidden: { opacity: 0, y: 14 },
  visible: { opacity: 1, y: 0, transition: { duration: 0.35 } },
};

export function DashboardPage() {
  const { can, isPureViewer } = useAuth();
  const navigate = useNavigate();

  const [loading, setLoading] = useState(true);
  const [rooms, setRooms] = useState<LiveRoom[]>([]);
  const [materialsTotal, setMaterialsTotal] = useState(0);
  const [orders, setOrders] = useState<PackagingOrder[]>([]);
  const [yunyekaInfo, setYunyekaInfo] = useState<YunyekaAccountInfo | null>(null);

  const loadDashboard = useCallback(async () => {
    setLoading(true);
    try {
      const tasks: Promise<void>[] = [];

      if (can(PERMS.LIVE_READ)) {
        tasks.push(
          api
            .get<LiveRoom[] | { items: LiveRoom[]; total: number }>("/api/v1/live/rooms")
            .then((r) => setRooms(unwrapList(r).items))
            .catch(() => undefined)
        );
      }

      if (can(PERMS.MATERIAL_READ)) {
        tasks.push(
          api
            .get<MaterialRecord[] | { items: MaterialRecord[]; total: number }>(
              "/api/v1/materials",
              { page: 1, page_size: 1 }
            )
            .then((r) => setMaterialsTotal(unwrapList(r).total))
            .catch(() => undefined)
        );
      }

      if (can(PERMS.ORDER_READ)) {
        tasks.push(
          api
            .get<PackagingOrder[] | { items: PackagingOrder[]; total: number }>(
              "/api/v1/packaging/orders",
              { page: 1, page_size: 20 }
            )
            .then((r) => setOrders(unwrapList(r).items))
            .catch(() => undefined)
        );
      }

      if (can([PERMS.MATERIAL_READ, PERMS.ORDER_READ, PERMS.AUTOMATION_READ])) {
        tasks.push(
          api
            .get<YunyekaAccountInfo>("/api/v1/packaging/yunyeka/info")
            .then((info) => setYunyekaInfo(info))
            .catch(() => undefined)
        );
      }

      await Promise.all(tasks);
    } finally {
      setLoading(false);
    }
  }, [can]);

  useEffect(() => {
    void loadDashboard();
  }, [loadDashboard]);

  const liveActiveCount = rooms.filter((r) => r.current_status === "live").length;
  const pendingOrdersCount = orders.filter((o) =>
    ["pending", "processing", "waiting_manual"].includes(o.status)
  ).length;

  const kpis = [
    {
      label: "在播直播间",
      value: can(PERMS.LIVE_READ) ? `${liveActiveCount} / ${rooms.length}` : "—",
      icon: <Radio className="w-5 h-5" />,
      accent: "badge-emerald",
    },
    {
      label: "台账素材",
      value: can(PERMS.MATERIAL_READ) ? String(materialsTotal) : "—",
      icon: <Layers className="w-5 h-5" />,
      accent: "badge-amber",
    },
    {
      label: "进行中订单",
      value: can(PERMS.ORDER_READ) ? String(pendingOrdersCount) : "—",
      icon: <PackageCheck className="w-5 h-5" />,
      accent: "badge-sky",
    },
    {
      label: "嗨创余额",
      value: can([PERMS.MATERIAL_READ, PERMS.ORDER_READ, PERMS.AUTOMATION_READ])
        ? formatBalance(yunyekaInfo?.userBalance)
        : "—",
      icon: <Wallet className="w-5 h-5" />,
      accent: "badge-crimson",
    },
  ];

  const shortcuts = [
    {
      label: "直播监控",
      to: "/live",
      icon: <Radio className="w-5 h-5 text-[var(--tone-emerald-text)]" />,
      visible: can(PERMS.LIVE_READ),
    },
    {
      label: "飞书通知",
      to: "/feishu",
      icon: <Bell className="w-5 h-5 text-[var(--tone-amber-text)]" />,
      visible: can(PERMS.FEISHU_READ),
    },
    {
      label: "包装台账",
      to: "/materials",
      icon: <Layers className="w-5 h-5 text-[var(--accent-1)]" />,
      visible: can([PERMS.MATERIAL_READ, PERMS.ORDER_READ, PERMS.AUTOMATION_READ]),
    },
    {
      label: "剪辑工作台",
      to: "/clip-lab/sources",
      icon: <Scissors className="w-5 h-5" />,
      visible: !isPureViewer && can(PERMS.CLIP_LAB_READ),
    },
    {
      label: "包装内容库",
      to: "/comments",
      icon: <MessageSquareText className="w-5 h-5 text-[var(--tone-sky-text)]" />,
      visible: can(PERMS.COMMENT_READ),
    },
    {
      label: "视频可见性",
      to: "/visibility",
      icon: <EyeOff className="w-5 h-5 text-[var(--accent-3)]" />,
      visible: can(PERMS.VISIBILITY_READ),
    },
  ].filter((s) => s.visible);

  return (
    <div className="hm-overview space-y-5">
      {/* Header */}
      <div
        data-tour="dashboard-header"
        className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-4"
      >
        <WorkspaceTitle>总览</WorkspaceTitle>
        <button
          type="button"
          onClick={() => void loadDashboard()}
          disabled={loading}
          className="inline-flex items-center gap-2 px-4 py-2 rounded-xl theme-btn-secondary text-sm self-start sm:self-auto cursor-pointer"
        >
          <RefreshCw className={`w-4 h-4 ${loading ? "animate-spin" : ""}`} />
          刷新
        </button>
      </div>

      {/* KPI Grid */}
      <motion.div
        data-tour="dashboard-kpi"
        variants={containerVariants}
        initial="hidden"
        animate="visible"
        className="grid grid-cols-1 sm:grid-cols-2 xl:grid-cols-4 gap-4"
      >
        {kpis.map((k) => (
          <motion.div key={k.label} variants={itemVariants}>
            <GlassCard hoverable className="p-5 h-full">
              <div className="flex items-start justify-between gap-3">
                <div>
                  <div className="text-xs text-[var(--text-muted)]">{k.label}</div>
                  <div className="text-2xl font-extrabold text-[var(--text-main)] mt-2 tracking-tight">
                    {k.value}
                  </div>
                </div>
                <div
                  className={`w-11 h-11 rounded-xl border ${k.accent} flex items-center justify-center shrink-0`}
                >
                  {k.icon}
                </div>
              </div>
            </GlassCard>
          </motion.div>
        ))}
      </motion.div>

      {/* Quick Shortcuts */}
      <div data-tour="dashboard-shortcuts" className="space-y-3">
        <h2 className="text-sm font-semibold text-[var(--text-muted)] uppercase tracking-wider">
          快速入口
        </h2>
        <motion.div
          variants={containerVariants}
          initial="hidden"
          animate="visible"
          className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 gap-4"
        >
          {shortcuts.map((s) => (
            <motion.div key={s.to} variants={itemVariants}>
              <button className="hm-shortcut" type="button" onClick={() => navigate(s.to)}>
                {s.icon}{s.label}
              </button>
            </motion.div>
          ))}
        </motion.div>
      </div>

      {/* Live & Orders Snapshot */}
      <div data-tour="dashboard-snapshot" className="grid grid-cols-1 lg:grid-cols-2 gap-6">
        {can(PERMS.LIVE_READ) && (
          <GlassCard className="p-5">
            <div className="flex items-center justify-between mb-4">
              <h3 className="text-base font-bold text-[var(--text-main)] flex items-center gap-2">
                <Radio className="w-4 h-4 text-[var(--tone-emerald-text)]" />
                直播动态
              </h3>
              <button
                type="button"
                onClick={() => navigate("/live")}
                className="text-xs text-[var(--accent-1)] hover:underline cursor-pointer"
              >
                查看全部
              </button>
            </div>
            {rooms.length === 0 ? (
              <div className="text-xs text-[var(--text-muted)] py-8 text-center">暂无监控直播间</div>
            ) : (
              <div className="space-y-2.5">
                {rooms.slice(0, 5).map((r) => (
                  <div
                    key={r.id}
                    onClick={() => window.open(r.live_url, "_blank", "noopener,noreferrer")}
                    className="flex items-center justify-between gap-3 px-3.5 py-2.5 rounded-xl bg-[var(--surface)] hover:bg-[var(--surface-hover)] border border-[var(--border-subtle)] cursor-pointer transition-colors"
                  >
                    {r.avatar_url && <img alt="" className="hm-room-image" src={r.avatar_url} referrerPolicy="no-referrer"
                      onError={e => { e.currentTarget.hidden = true; }} />}
                    <div className="min-w-0">
                      <div className="text-sm font-semibold text-[var(--text-main)] truncate">
                        {r.anchor_name}
                      </div>
                      <div className="text-[11px] text-[var(--text-muted)] truncate">
                        {r.kuaishou_id || r.user_id || r.input_raw}
                      </div>
                    </div>
                    <LiveStatusBadge status={r.current_status} />
                  </div>
                ))}
              </div>
            )}
          </GlassCard>
        )}

        {can(PERMS.ORDER_READ) && (
          <GlassCard className="p-5">
            <div className="flex items-center justify-between mb-4">
              <h3 className="text-base font-bold text-[var(--text-main)] flex items-center gap-2">
                <Clock className="w-4 h-4 text-[var(--accent-3)]" />
                近期订单
              </h3>
              <button
                type="button"
                onClick={() => navigate("/materials")}
                className="text-xs text-[var(--accent-1)] hover:underline cursor-pointer"
              >
                进入台账
              </button>
            </div>
            {orders.length === 0 ? (
              <div className="text-xs text-[var(--text-muted)] py-8 text-center">暂无包装订单</div>
            ) : (
              <div className="space-y-2.5">
                {orders.slice(0, 5).map((o) => (
                  <div
                    key={o.id}
                    onClick={() => navigate("/materials")}
                    className="flex items-center justify-between gap-3 px-3.5 py-2.5 rounded-xl bg-[var(--surface)] hover:bg-[var(--surface-hover)] border border-[var(--border-subtle)] cursor-pointer transition-colors"
                  >
                    <div className="min-w-0">
                      <div className="text-sm font-medium text-[var(--text-main)] flex items-center gap-2">
                        <span className="font-mono text-xs text-[var(--accent-1)]">
                          素材ID: {o.photo_id}
                        </span>
                        <span className="text-xs text-[var(--text-muted)]">
                          ({getPackagingKindLabel(o.packaging_kind, o.package_type)} {" "}
                          {o.order_num || o.comment_count}条)
                        </span>
                      </div>
                      <div className="text-[11px] text-[var(--text-muted)] mt-0.5">
                        {formatDateTime(o.created_at)}
                      </div>
                    </div>
                    <OrderStatusBadge status={o.status} />
                  </div>
                ))}
              </div>
            )}
          </GlassCard>
        )}
      </div>
    </div>
  );
}
