export type TourPlacement = "bottom" | "top" | "left" | "right" | "center";

export interface TourStep {
  id: string;
  title: string;
  description: string;
  selector?: string;
  placement?: TourPlacement;
  badge?: string;
}

export type PageTourKey =
  | "dashboard"
  | "clip"
  | "live"
  | "feishu"
  | "materials"
  | "comments"
  | "visibility"
  | "admin_brands"
  | "admin_users"
  | "admin_audit"
  | "admin_settings";

export interface PageTourConfig {
  key: PageTourKey;
  pageTitle: string;
  steps: TourStep[];
}

const STORAGE_PREFIX = "hongmai_onboarding_seen_v1:";

export function resolveTourKey(pathname: string): PageTourKey | null {
  if (/^\/clip-lab\/(sources|library|outputs)\/?$/.test(pathname)) return "clip";
  if (pathname === "/") return "dashboard";
  if (pathname.startsWith("/live")) return "live";
  if (pathname.startsWith("/feishu")) return "feishu";
  if (pathname.startsWith("/materials")) return "materials";
  if (pathname.startsWith("/comments")) return "comments";
  if (pathname.startsWith("/visibility")) return "visibility";
  if (pathname.startsWith("/admin/brands")) return "admin_brands";
  if (pathname.startsWith("/admin/users")) return "admin_users";
  if (pathname.startsWith("/admin/audit")) return "admin_audit";
  if (pathname.startsWith("/admin/settings")) return "admin_settings";
  return null;
}

export function getSeenPageTours(userId: number | string): Record<string, boolean> {
  try {
    const raw = localStorage.getItem(`${STORAGE_PREFIX}${userId}`);
    if (!raw) return {};
    const parsed = JSON.parse(raw);
    return parsed && typeof parsed === "object" ? (parsed as Record<string, boolean>) : {};
  } catch {
    return {};
  }
}

export function hasSeenPageTour(userId: number | string, pageKey: PageTourKey): boolean {
  return Boolean(getSeenPageTours(userId)[pageKey]);
}

export function markPageTourSeen(userId: number | string, pageKey: PageTourKey): void {
  try {
    const current = getSeenPageTours(userId);
    current[pageKey] = true;
    localStorage.setItem(`${STORAGE_PREFIX}${userId}`, JSON.stringify(current));
  } catch {
    // ignore storage errors
  }
}

export const PAGE_TOURS: Record<PageTourKey, PageTourConfig> = {
  clip: {
    key: "clip",
    pageTitle: "剪辑工作台",
    steps: [
      { id: "clip-sections", title: "切换素材库", description: "查看原片、剪辑原料和裂变成片。", selector: '.hm-tabs nav', placement: "bottom" },
      { id: "clip-filter", title: "查找视频", description: "按品牌和商品筛选，点击封面预览。", selector: ".hm-catalog-tools", placement: "bottom" },
    ],
  },
  dashboard: {
    key: "dashboard",
    pageTitle: "总览看板",
    steps: [
      {
        id: "dash-welcome",
        title: "总览",
        description:
          "查看直播状态、素材和待处理订单。",
        selector: '[data-tour="dashboard-header"]',
        placement: "bottom",
      },
      {
        id: "dash-kpi",
        title: "核心经营 KPI 指标",
        description:
          "一眼掌握当前直播中数量、素材库总量、包装订单与自动回复执行状态，数据随业务实时更新。",
        selector: '[data-tour="dashboard-kpi"]',
        placement: "bottom",
      },
      {
        id: "dash-shortcuts",
        title: "高频业务快捷入口",
        description:
          "点击对应卡片即可直达直播监控、素材包装台账、包装内容库或视频可见性等常用工作台。",
        selector: '[data-tour="dashboard-shortcuts"]',
        placement: "top",
      },
      {
        id: "dash-snapshot",
        title: "直播与订单实时快照",
        description:
          "实时展示近期开播动态与最新包装订单进度，方便快速排查异常或跳转查看详情。",
        selector: '[data-tour="dashboard-snapshot"]',
        placement: "top",
      },
      {
        id: "dash-topbar",
        title: "常用工具",
        description:
          "右上角查看通知和个人资料，侧边栏下方切换主题。",
        selector: '[data-tour="topbar-actions"]',
        placement: "bottom",
      },
    ],
  },
  live: {
    key: "live",
    pageTitle: "直播监控",
    steps: [
      {
        id: "live-head",
        title: "直播监控",
        description:
          "可新增直播间或从金牛导入。点「巡检全部」检查直播状态。",
        selector: '[data-tour="live-header"]',
        placement: "bottom",
      },
      {
        id: "live-brand",
        title: "按品牌与状态筛选",
        description:
          "可按所属品牌、开播状态或关键词快速定位目标直播间，仅展示您有权限查看的品牌数据。",
        selector: '[data-tour="live-brand-filter"]',
        placement: "bottom",
      },
      {
        id: "live-batch",
        title: "批量巡检与启停工具栏",
        description:
          "勾选多张直播间卡片后，可一键批量开启/暂停自动监控或集中调整巡检参数。",
        selector: '[data-tour="live-batch-toolbar"]',
        placement: "bottom",
      },
      {
        id: "live-grid",
        title: "直播间状态卡片",
        description:
          "每张卡片展示主播昵称、开播状态、关联飞书群与最近探测时间；点击卡片可跳转直播间，也可单独探测或查看日志。",
        selector: '[data-tour="live-room-grid"]',
        placement: "top",
      },
    ],
  },
  feishu: {
    key: "feishu",
    pageTitle: "飞书通知",
    steps: [
      {
        id: "feishu-head",
        title: "飞书通知",
        description:
          "在这里配置不同品牌/业务的飞书群 Webhook 机器人，用于直播开播提醒与嗨创余额不足熔断告警。",
        selector: '[data-tour="feishu-header"]',
        placement: "bottom",
      },
      {
        id: "feishu-brand",
        title: "按品牌筛选通知组",
        description:
          "快速切换查看各个品牌绑定的飞书群，支持新建、编辑或删除通知组。",
        selector: '[data-tour="feishu-brand-filter"]',
        placement: "bottom",
      },
      {
        id: "feishu-list",
        title: "Webhook 连通测试与发送日志",
        description:
          "每个通知组均可一键发送测试消息验证 Webhook 有效性，并可随时查看历史推送记录。",
        selector: '[data-tour="feishu-groups-list"]',
        placement: "top",
      },
    ],
  },
  materials: {
    key: "materials",
    pageTitle: "素材台账",
    steps: [
      {
        id: "mat-head",
        title: "素材台账",
        description:
          "可按素材 ID 批量导入，也可从金牛视频库选择。",
        selector: '[data-tour="materials-header"]',
        placement: "bottom",
      },
      {
        id: "mat-tabs",
        title: "切换视图",
        description:
          "在台账查看素材，在包装订单跟进进度，在自动化规则设置定时任务。",
        selector: '[data-tour="materials-tabs"]',
        placement: "bottom",
      },
      {
        id: "mat-filters",
        title: "多维筛选与自定义列",
        description:
          "选择品牌或商品。点「筛选」可指定账户、状态和日期。切换到「明细表格」后可设置列。",
        selector: '[data-tour="materials-filters"]',
        placement: "bottom",
      },
      {
        id: "mat-table",
        title: "预览与批量操作",
        description:
          "点封面播放，点素材名查看详情。勾选多条素材后可批量操作。",
        selector: '[data-tour="materials-table"]',
        placement: "top",
      },
    ],
  },
  comments: {
    key: "comments",
    pageTitle: "包装内容库",
    steps: [
      {
        id: "cmt-head",
        title: "包装评论内容库",
        description:
          "集中维护各品牌/商品的种草文评、下单咨询文案，并支持配置可选「预设回复」用于订单完成后自动回复。",
        selector: '[data-tour="comments-header"]',
        placement: "bottom",
      },
      {
        id: "cmt-brand",
        title: "品牌与商品 SPU 级联筛选",
        description:
          "按品牌与具体商品筛选分组；下单时系统也会优先匹配本品牌本商品及通用分组，避免串品。",
        selector: '[data-tour="comments-brand-filter"]',
        placement: "bottom",
      },
      {
        id: "cmt-groups",
        title: "左侧评论分组管理",
        description:
          "点击左侧分组即可切换编辑其下属文案，支持新建分组、设定分组归属商品以及启用/停用状态。",
        selector: '[data-tour="comments-groups"]',
        placement: "right",
      },
      {
        id: "cmt-editor",
        title: "右侧文案编辑与批量导入",
        description:
          "支持单条新增、批量导入评论与预设回复文案，并可随时切换启用状态或按关键词检索。",
        selector: '[data-tour="comments-editor"]',
        placement: "left",
      },
    ],
  },
  visibility: {
    key: "visibility",
    pageTitle: "视频可见性",
    steps: [
      {
        id: "vis-head",
        title: "视频可见性",
        description:
          "用于清理投流素材的个人主页曝光：本地上传素材先同步主页再删除，已同步主页素材直接执行删除并同步台账。",
        selector: '[data-tour="visibility-header"]',
        placement: "bottom",
      },
      {
        id: "vis-workbench",
        title: "创作者账号与筛选工作台",
        description:
          "选择品牌与绑定的快手创作者账号，支持按来源、时间范围与素材 ID/名称快速检索金牛视频。",
        selector: '[data-tour="visibility-workbench"]',
        placement: "bottom",
      },
      {
        id: "vis-table",
        title: "批量勾选与预检删除",
        description:
          "勾选目标视频后点击批量删除，系统会先弹出二次预检确认清单，展示逐条执行进度与结果。",
        selector: '[data-tour="visibility-table"]',
        placement: "top",
      },
      {
        id: "vis-logs",
        title: "删除执行审计记录",
        description:
          "下方实时记录每次批量删除的成功/失败条数与明细，方便随时核对回溯。",
        selector: '[data-tour="visibility-logs"]',
        placement: "top",
      },
    ],
  },
  admin_brands: {
    key: "admin_brands",
    pageTitle: "品牌与商品",
    steps: [
      {
        id: "brand-head",
        title: "品牌与商品 SPU 管理",
        description:
          "维护系统内的合作品牌及各品牌旗下的商品 SPU，供内容库分组、自动化规则与账号隔离使用。",
        selector: '[data-tour="brands-header"]',
        placement: "bottom",
      },
      {
        id: "brand-left",
        title: "左侧品牌列表与排序",
        description:
          "可新增/编辑品牌名称、标识色与启停状态，并支持调整品牌展示排序。",
        selector: '[data-tour="brands-left"]',
        placement: "right",
      },
      {
        id: "brand-right",
        title: "右侧商品 SPU 管理",
        description:
          "选中左侧品牌后，可在右侧维护该品牌的商品列表，支持单条新增与批量导入。",
        selector: '[data-tour="brands-right"]',
        placement: "left",
      },
    ],
  },
  admin_users: {
    key: "admin_users",
    pageTitle: "用户与权限",
    steps: [
      {
        id: "user-head",
        title: "用户与权限",
        description:
          "在用户列表管理账号、角色和所属品牌。切到「角色权限」可新建角色。",
        selector: '[data-tour="users-header"]',
        placement: "bottom",
      },
      {
        id: "user-tabs",
        title: "查找用户和角色",
        description:
          "搜索用户名、昵称或角色名称。点「筛选」可按品牌、账号状态或权限模块缩小范围。",
        selector: '[data-tour="users-tabs"]',
        placement: "bottom",
      },
      {
        id: "user-body",
        title: "按模块配置权限",
        description:
          "进入角色后，选择模块或直接搜索权限。勾选「仅看已选」可核对授权范围。超级管理员权限固定。",
        selector: '[data-tour="users-content"]',
        placement: "top",
      },
    ],
  },
  admin_audit: {
    key: "admin_audit",
    pageTitle: "操作日志",
    steps: [
      {
        id: "audit-head",
        title: "全链路操作审计日志",
        description:
          "自动记录登录、改密、下单、删除、配置修改等关键后台操作，保障生产操作可追溯。",
        selector: '[data-tour="audit-header"]',
        placement: "bottom",
      },
      {
        id: "audit-filters",
        title: "多维条件检索",
        description:
          "支持按操作人、模块类型、请求状态码与关键字快速定位审计记录。",
        selector: '[data-tour="audit-filters"]',
        placement: "bottom",
      },
      {
        id: "audit-table",
        title: "审计明细与请求摘要",
        description:
          "每条记录均保留脱敏后的请求/响应摘要与客户端 IP，方便安全排查与责任核对。",
        selector: '[data-tour="audit-table"]',
        placement: "top",
      },
    ],
  },
  admin_settings: {
    key: "admin_settings",
    pageTitle: "系统设置",
    steps: [
      {
        id: "set-head",
        title: "系统设置",
        description: "按类别切换设置。右上角可刷新状态。",
        selector: '[data-tour="settings-tabs"]',
        placement: "bottom",
      },
      {
        id: "set-oauth",
        title: "快手授权",
        description: "先配置磁力引擎应用，再绑定账号。账号过期后可直接重新授权。",
        selector: '[data-tour="settings-oauth"]',
        placement: "bottom",
      },
      {
        id: "set-web",
        title: "网页登录",
        description: "扫码登录磁力金牛或快手创作者。展开对应行可管理账号。",
        selector: '[data-tour="settings-web-accounts"]',
        placement: "top",
      },
      {
        id: "set-pools",
        title: "服务账号",
        description: "添加短链密钥或嗨创账号，随时检测连接和刷新余额。",
        selector: '[data-tour="settings-pools"]',
        placement: "bottom",
      },
      {
        id: "set-goods",
        title: "嗨创商品",
        description: "按名称或编号搜索商品，再设置包装方式。",
        selector: '[data-tour="settings-goods"]',
        placement: "top",
      },
      {
        id: "set-params",
        title: "运行设置",
        description: "调整监控时段、抽评条数和余额提醒。检查频率在高级设置里。",
        selector: '[data-tour="settings-params"]',
        placement: "bottom",
      },
      {
        id: "set-session-alert",
        title: "登录失效提醒",
        description: "选择接收账号失效提醒的飞书群，点击保存提醒。",
        selector: '[data-tour="settings-session-alert"]',
        placement: "top",
      },
    ],
  },
};
