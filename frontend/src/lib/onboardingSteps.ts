export type TourPlacement = "bottom" | "top" | "left" | "right" | "center";

export interface TourStep {
  id: string;
  title: string;
  description: string;
  tips?: string[];
  selector?: string;
  placement?: TourPlacement;
  badge?: string;
}

export type PageTourKey =
  | "dashboard"
  | "live"
  | "feishu"
  | "materials"
  | "materials_orders"
  | "materials_automation"
  | "clip_sources"
  | "clip_library"
  | "clip_outputs"
  | "clip_remix"
  | "clip_review"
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

const STORAGE_PREFIX = "hongmai_onboarding_seen_v2:";

export function resolveTourKey(pathname: string, search = ""): PageTourKey | null {
  if (/^\/clip-lab\/sources\/?$/.test(pathname)) return "clip_sources";
  if (/^\/clip-lab\/library\/?$/.test(pathname)) return "clip_library";
  if (/^\/clip-lab\/outputs\/?$/.test(pathname)) return "clip_outputs";
  if (pathname.startsWith("/clip-lab/remix/")) return "clip_remix";
  if (pathname.startsWith("/clip-lab/review/")) return "clip_review";
  if (pathname === "/") return "dashboard";
  if (pathname.startsWith("/live")) return "live";
  if (pathname.startsWith("/feishu")) return "feishu";
  if (pathname.startsWith("/materials")) {
    const tab = new URLSearchParams(search).get("tab");
    if (tab === "orders") return "materials_orders";
    if (tab === "automation") return "materials_automation";
    return "materials";
  }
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
  /* ==================== 剪辑工作台（5 套独立引导） ==================== */
  clip_sources: {
    key: "clip_sources",
    pageTitle: "原片库",
    steps: [
      {
        id: "cs-tabs",
        title: "先认识顶部的三个素材库",
        description: "整个剪辑流程按从左到右的顺序走，点页签就能随时切换：",
        tips: [
          "原片库：存放用来二次裂变的完整爆款视频。",
          "原料库：存放被拆成片段、去掉字幕和声音的替换素材。",
          "裂变成片：查看生成进度、下载成品或做对比迭代。",
        ],
        selector: '[data-tour="clip-tabs"]',
        placement: "bottom",
      },
      {
        id: "cs-tools",
        title: "快速搜索与筛选",
        description: "视频多了可以按文件名、品牌和商品缩小范围，紫色标签是品牌，蓝色标签是商品。",
        tips: [
          "搜文件名：输入关键词后自动过滤。",
          "筛选按钮：还能按平台、处理状态、导入日期和导入人查找。",
        ],
        selector: '[data-tour="clip-tools"]',
        placement: "bottom",
      },
      {
        id: "cs-import",
        title: "导入原片视频",
        description: "点击「导入原片」选择文件，或者直接把视频文件拖到页面里就能上传。",
        tips: [
          "自动分析：上传后系统会自动识别镜头切点和口播内容。",
          "批量管理：点「批量选择」可以一次勾选多条原片进行删除。",
        ],
        selector: '[data-tour="clip-actions"]',
        placement: "bottom",
      },
      {
        id: "cs-card",
        title: "每张原片卡片怎么点？",
        description: "视频显示完成后，点击卡片的不同位置会打开不同功能：",
        tips: [
          "点封面或标题：弹窗放大播放原片，查看分辨率和帧数。",
          "点「一键生成」：系统自动挑最低重复度，直接帮你生成 1 条新成片。",
          "点右下角滑块图标：进入「智能裂变」编辑页，可以自己挑镜头、换画面、改口播。",
        ],
        selector: '[data-tour="clip-sources-card"]',
        placement: "bottom",
      },
      {
        id: "cs-help",
        title: "随时可以重看引导",
        description: "以后如果忘了某个按钮怎么用，随时点右上角的指南针图标就能重新打开本页说明。",
        selector: '[data-tour="topbar-actions"]',
        placement: "bottom",
      },
    ],
  },
  clip_library: {
    key: "clip_library",
    pageTitle: "原料库",
    steps: [
      {
        id: "cl-tabs",
        title: "原料库是干什么的？",
        description: "这里放的是用来「替换原片镜头」的素材片段。原料越丰富，智能裂变能组合出的不重样成片就越多。",
        tips: [
          "整段框架：自带完整口播和节奏的大段素材（如口播/推荐）。",
          "画面镜头：去掉字幕和原声后的干净单镜画面，可随意搭配。",
        ],
        selector: '[data-tour="clip-tabs"]',
        placement: "bottom",
      },
      {
        id: "cl-tools",
        title: "按动作、商品或类型找原料",
        description: "你可以直接搜画面动作、部位或工具名，也能点「筛选」按精细标签过滤。",
        tips: [
          "过滤开关：支持只看可替换片段、过滤节日时效素材或待复核素材。",
          "双色标签：蓝色胶囊表示所属商品，方便确认不串品。",
        ],
        selector: '[data-tour="clip-tools"]',
        placement: "bottom",
      },
      {
        id: "cl-history",
        title: "导入原料与查看拆解进度",
        description: "点「导入原料」上传素材（也支持直接拖拽），点「入库记录」查看每条视频的处理状态。",
        tips: [
          "待分析/处理中：查看自动拆解与云端去字幕进度。",
          "失败重试：遇到报错可点开看原因，并一键重新提交。",
        ],
        selector: '[data-tour="clip-library-history"]',
        placement: "bottom",
      },
      {
        id: "cl-roster",
        title: "维护人物花名册",
        description: "提前录入常用达人或出镜人物，系统拆解分组时会更准确地识别同一人的推荐段落。",
        selector: '[data-tour="clip-library-roster"]',
        placement: "bottom",
      },
      {
        id: "cl-card",
        title: "原料卡片怎么点？",
        description: "卡片左上角标明了类型、是否已去字幕静音，点不同区域可执行不同操作：",
        tips: [
          "点封面或标题：弹窗预览片段，含多时长版本时可自由切换查看。",
          "点「来源：xxx」：一键只看来自同一条原片的所有原料。",
          "点右下角下载图标：直接把这条原料保存到本地。",
        ],
        selector: '[data-tour="clip-library-card"]',
        placement: "bottom",
      },
    ],
  },
  clip_outputs: {
    key: "clip_outputs",
    pageTitle: "裂变成片",
    steps: [
      {
        id: "co-tools",
        title: "切换查看范围和筛选成片",
        description: "默认看自己生成的成片，也可以切到「全部成片」查看团队产出，或按品牌、商品和关键词检索。",
        tips: [
          "筛选按钮：还能按原片、批次、生成类型（裂变/迭代）和状态精准查找。",
        ],
        selector: '[data-tour="clip-tools"]',
        placement: "bottom",
      },
      {
        id: "co-actions",
        title: "切换视图与批量下载/删除",
        description: "右上角提供两种展示方式和批量工具，方便一次处理多条成片：",
        tips: [
          "按批次 / 卡片：按同一次提交的批次折叠整理，或平铺看所有成片。",
          "批量选择：勾选多条后可一键打包下载 ZIP，或批量删除清理空间。",
        ],
        selector: '[data-tour="clip-actions"]',
        placement: "bottom",
      },
      {
        id: "co-card",
        title: "成片卡片怎么点？",
        description: "每张卡片都会显示「原片重复度」，点击对应按钮即可下一步操作：",
        tips: [
          "点封面或标题：弹窗直接播放完整成片。",
          "点「对照」：左右分屏同步播放原片与成片，方便检查替换效果。",
          "点「迭代」：以这条成片为底稿继续微调镜头或口播，生成新版本。",
          "点下载图标：将成片 MP4 保存到本地。",
        ],
        selector: '[data-tour="clip-outputs-card"]',
        placement: "bottom",
      },
      {
        id: "co-help",
        title: "找不到刚提交的任务？",
        description: "排队或生成中的任务会自动刷新进度，无需频繁手动点刷新按钮；右上角指南针可随时重看引导。",
        selector: '[data-tour="topbar-actions"]',
        placement: "bottom",
      },
    ],
  },
  clip_remix: {
    key: "clip_remix",
    pageTitle: "智能裂变",
    steps: [
      {
        id: "cr-header",
        title: "顶部导航与历史版本切换",
        description: "这里显示当前正在编辑的原片/成片名称，右上角可以快速切换版本或重新换方案：",
        tips: [
          "左箭头：返回原片库或裂变成片列表。",
          "最近生成：下拉直接切换到这条原片之前生成的成片做对照。",
          "重新匹配：让系统重新帮你挑一批可替换的原料画面。",
        ],
        selector: '[data-tour="clip-remix-header"]',
        placement: "bottom",
      },
      {
        id: "cr-controls",
        title: "调整重复度上限与生成数量",
        description: "想让成片跟原片差别多大，就拖动这里的滑块（也可以把鼠标放上去滚轮调整）：",
        tips: [
          "重复度上限：调得越低，替换的镜头越多；点旁边的「?」可看限制原因。",
          "最多可生成 N 条：系统自动算出当前不重样的组合上限。",
          "生成 N 条：选好数量后点击按钮，后台会自动排队出片。",
        ],
        selector: '[data-tour="clip-remix-controls"]',
        placement: "bottom",
      },
      {
        id: "cr-player",
        title: "左侧播放器与镜头时间条",
        description: "点击视频画面即可播放或暂停；如果是「成片对照」模式，会左右并排同步播放原片和成片。",
        tips: [
          "彩色时间块：点下方任意一小段色块，画面和右侧镜头列表会立刻联动跳到那里。",
        ],
        selector: '[data-tour="clip-remix-player"]',
        placement: "right",
      },
      {
        id: "cr-shots",
        title: "右侧镜头列表怎么用？",
        description: "这是最核心的编辑区！从上到下按顺序展示了整条视频的每个镜头组与单镜，标签在秒数右侧：",
        tips: [
          "点左侧小箭头 ›：展开查看这个大组里面包含的每一个小镜头。",
          "点镜头标题/口播：播放器自动定位到对应画面或那一句话。",
          "点右上角「全部展开 / 全部收起」：一键展开或收起所有镜头分组。",
        ],
        selector: '[data-tour="clip-remix-shots"]',
        placement: "left",
      },
      {
        id: "cr-shot-row",
        title: "每个镜头右侧的 3 个按钮",
        description: "想精准改某一段的画面或台词，就用这一行最右边的 3 个小图标：",
        tips: [
          "铅笔图标 ✎（最常用）：打开编辑弹窗，可上传本地视频「替换画面」，也能切到「编辑口播」改台词重新配音（弹窗内也自带操作说明）。",
          "播放图标 ▷：只单独播放这一小段镜头确认效果。",
          "小锁图标 🔒：锁住当前画面，重新匹配或批量生成时不会被系统换掉。",
        ],
        selector: '[data-tour="clip-remix-shot-row"]',
        placement: "left",
      },
    ],
  },
  clip_review: {
    key: "clip_review",
    pageTitle: "切点校对",
    steps: [
      {
        id: "cv-header",
        title: "先看顶部保存与确认按钮",
        description: "系统会自动帮你切分好镜头，校对无误后再确认入库，后续裂变才会更准确：",
        tips: [
          "保存草稿：编辑过程中会自动保存，也可按 Ctrl+S 手动保存。",
          "框架校对：如果视频有整段推荐或口播结构，可点此按钮核对分组。",
          "确认切点：全部检查好后一定要点这里，整批确认完才能一键入库。",
        ],
        selector: '[data-tour="clip-review-header"]',
        placement: "bottom",
      },
      {
        id: "cv-monitor",
        title: "左侧预览监视器",
        description: "随时核对当前帧的画面位置，配合键盘快捷键会非常快：",
        tips: [
          "空格键：播放或暂停视频。",
          "左右方向键 ← / →：逐帧往前或往后微调画面。",
        ],
        selector: '[data-tour="clip-review-monitor"]',
        placement: "right",
      },
      {
        id: "cv-shots",
        title: "右侧镜头与口播列表",
        description: "按顺序检查每一段镜头，确认切点是否正好落在换画面或停顿的地方：",
        tips: [
          "点镜头卡片：播放器立刻跳转到该镜头起点。",
          "点小剪刀图标：进入前后帧对比模式，左右挪动切点到最准的一帧。",
          "口播稿：如识别有误可直接点击修改文字。",
        ],
        selector: '[data-tour="clip-review-shots"]',
        placement: "left",
      },
      {
        id: "cv-timeline",
        title: "底部时间轴精细切分",
        description: "如果漏切或多切了某个镜头，可以在这里增删切点：",
        tips: [
          "放大 / 缩小：拉宽时间轴更容易看清画面切换边界。",
          "添加切点（S 键）：停在想拆开的帧上点击即可切一刀。",
          "删除切点（Delete）：合并左右两个相邻镜头，操作错了可点撤销（Ctrl+Z）。",
        ],
        selector: '[data-tour="clip-review-timeline"]',
        placement: "top",
      },
    ],
  },

  /* ==================== 包装台账（3 个页签各自独立引导） ==================== */
  materials: {
    key: "materials",
    pageTitle: "包装台账 · 素材台账",
    steps: [
      {
        id: "mat-tabs",
        title: "三个页签分别管什么？",
        description: "包装台账拆成 3 个页签，点不同页签可以查看各自的新手引导：",
        tips: [
          "素材台账：看导入的所有素材、播放视频、发起手动包装。",
          "包装订单：跟进每笔订单的完成进度和异常重试。",
          "自动化规则：设置定时规则，符合指标的素材自动排队下单。",
        ],
        selector: '[data-tour="materials-tabs"]',
        placement: "bottom",
      },
      {
        id: "mat-header",
        title: "怎么把素材导入进来？",
        description: "右上角提供两种导入方式，以及两种列表视图切换：",
        tips: [
          "导入金牛视频：直接从已授权的金牛视频库里勾选导入。",
          "批量查询导入：粘贴一串素材 ID，预览核对后批量入库。",
          "明细表格 / 预览视图：切换到表格后还能自定义列顺序和隐藏列。",
        ],
        selector: '[data-tour="materials-header"]',
        placement: "bottom",
      },
      {
        id: "mat-filters",
        title: "搜索与多维筛选",
        description: "可以按素材 ID 或素材昵称搜索，配合品牌、商品下拉框快速定位。",
        tips: [
          "筛选按钮：展开后还能按包装状态、金牛标签状态、可见性和导入日期过滤。",
        ],
        selector: '[data-tour="materials-filters"]',
        placement: "bottom",
      },
      {
        id: "mat-table",
        title: "素材列表和右侧预览栏怎么点？",
        description: "每行素材都支持快捷操作，宽屏下右侧会固定显示当前素材的大图预览与详情：",
        tips: [
          "点蓝色素材 ID：一键复制完整 ID。",
          "点封面缩略图：弹窗播放视频。",
          "点素材名称那一行：右侧栏同步切换，直接点「去包装」即可下单。",
          "勾选左侧复选框：可批量去包装、批量改品牌商品归属或删除。",
        ],
        selector: '[data-tour="materials-table"]',
        placement: "top",
      },
    ],
  },
  materials_orders: {
    key: "materials_orders",
    pageTitle: "包装台账 · 包装订单",
    steps: [
      {
        id: "mo-tabs",
        title: "包装订单进度中心",
        description: "这里会按素材把所有手动下单和自动下单聚合在一起，数字角标代表正在执行中或待确认的订单数。",
        selector: '[data-tour="materials-tabs"]',
        placement: "bottom",
      },
      {
        id: "mo-filters",
        title: "按类型、状态和来源查订单",
        description: "想找异常单或某天的订单，先用这里过滤：",
        tips: [
          "包装类型：可区分点赞、文评、图评、收藏等类型。",
          "订单状态：快速筛出执行中、异常、待确认或已完成。",
          "刷新按钮：手动拉取最新的外部执行进度。",
        ],
        selector: '[data-tour="materials-filters"]',
        placement: "bottom",
      },
      {
        id: "mo-list",
        title: "查看明细与异常重试",
        description: "每个卡片代表一条素材的包装汇总：",
        tips: [
          "展开订单：素材超过 3 笔订单时可点展开查看全部。",
          "自动回复进度：文评订单完成后会显示回复进度条。",
          "重试匹配：遇到评论匹配失败的订单，可直接点按钮重新尝试。",
        ],
        selector: '[data-tour="materials-orders-list"]',
        placement: "top",
      },
    ],
  },
  materials_automation: {
    key: "materials_automation",
    pageTitle: "包装台账 · 自动化规则",
    steps: [
      {
        id: "ma-tabs",
        title: "什么是自动化规则？",
        description: "配置好规则后，系统会定时去磁力金牛扫描符合条件的视频，自动帮你发起包装下单，省去天天手动导素材。",
        selector: '[data-tour="materials-tabs"]',
        placement: "bottom",
      },
      {
        id: "ma-toolbar",
        title: "搜索与新建规则",
        description: "点「新建规则」就能设置要扫描的账户、消耗/GMV/ROI 门槛，以及命中后下哪些包装单。",
        tips: [
          "建议：新建规则时先保持关闭状态，试运行确认没问题再开启定时执行。",
        ],
        selector: '[data-tour="materials-automation-toolbar"]',
        placement: "bottom",
      },
      {
        id: "ma-list",
        title: "规则卡片怎么安全使用？",
        description: "推荐按「试运行 → 看结果 → 再开启」三步操作每条规则：",
        tips: [
          "试运行预览：只扫描和展示会命中哪些素材，不会真的花钱下单。",
          "开启开关 / 立即执行：确认结果符合预期后再开启定时或手动跑一次。",
          "运行记录：随时点开历史记录查看每次扫描了多少条、成功下了几单。",
        ],
        selector: '[data-tour="materials-automation-list"]',
        placement: "top",
      },
    ],
  },

  /* ==================== 其余业务与系统页（重写为通俗实操语言） ==================== */
  dashboard: {
    key: "dashboard",
    pageTitle: "总览看板",
    steps: [
      {
        id: "dash-welcome",
        title: "这里是系统总览",
        description: "每天开工先来这里看一眼，直播动态、素材数量、包装订单和余额都在一屏里，点「刷新」可拉取最新数据。",
        selector: '[data-tour="dashboard-header"]',
        placement: "bottom",
      },
      {
        id: "dash-kpi",
        title: "4 个核心数据",
        description: "数字随业务实时变化，不用再逐个页面点开统计：",
        tips: [
          "在播直播间：正在开播 / 总监控数。",
          "台账素材与进行中订单：帮你快速掌握素材储备和待办数量。",
          "嗨创余额：余额偏低时记得及时充值，避免下单中断。",
        ],
        selector: '[data-tour="dashboard-kpi"]',
        placement: "bottom",
      },
      {
        id: "dash-shortcuts",
        title: "常用功能快捷入口",
        description: "点对应按钮就能直接跳转到直播监控、包装台账、剪辑工作台等页面，只显示你有权限的功能。",
        selector: '[data-tour="dashboard-shortcuts"]',
        placement: "top",
      },
      {
        id: "dash-snapshot",
        title: "直播与订单最新动态",
        description: "左侧点开播记录可直接进入直播间，右侧点「进入台账」可跟进异常或进行中的包装订单。",
        selector: '[data-tour="dashboard-snapshot"]',
        placement: "top",
      },
      {
        id: "dash-topbar",
        title: "右上角常用工具",
        description: "平时找不到说明或想切换外观，看这里和左下角：",
        tips: [
          "指南针图标：随时重新查看当前页面的新手引导。",
          "铃铛图标：查看系统公告和站内消息提醒。",
          "头像菜单 / 左下角主题：改密码、退出登录，或切换浅色/深色主题。",
        ],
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
        title: "添加和巡检直播间",
        description: "这里用来盯主播是否开播，并自动向飞书群发提醒。",
        tips: [
          "新增 / 从金牛导入：把要监控的快手直播间加进来。",
          "巡检全部：立刻手动检查一遍所有直播间的开播状态。",
        ],
        selector: '[data-tour="live-header"]',
        placement: "bottom",
      },
      {
        id: "live-batch",
        title: "筛选与批量操作",
        description: "支持按品牌、开播状态和关键词搜索，勾选多张卡片后可以一次批量开启或暂停自动监控。",
        selector: '[data-tour="live-batch-toolbar"]',
        placement: "bottom",
      },
      {
        id: "live-grid",
        title: "直播间卡片怎么用？",
        description: "每张卡片显示主播昵称、当前是否开播、绑定的飞书群以及最近一次检查时间：",
        tips: [
          "绿框卡片：代表正在直播中。",
          "单卡操作：可以单独点探测、编辑绑定飞书群，或直接跳转打开直播间。",
        ],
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
        title: "配置飞书群提醒机器人",
        description: "开播提醒、账号失效告警和余额不足提醒都会发到这里配置好的飞书群，点右上角可新建通知组。",
        selector: '[data-tour="feishu-header"]',
        placement: "bottom",
      },
      {
        id: "feishu-list",
        title: "测试连通与查看发送记录",
        description: "每个通知组对应一个或几个飞书机器人：",
        tips: [
          "发送测试消息：配完 Webhook 记得点一下测试，确认群里真的收得到。",
          "展开机器人：可查看每个群的机器人状态，或编辑停用。",
        ],
        selector: '[data-tour="feishu-groups-list"]',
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
        title: "管理种草评论和自动回复文案",
        description: "包装下单时会从这里随机抽取对应品牌/商品的评论文案，避免每次发的评论都重复。",
        selector: '[data-tour="comments-header"]',
        placement: "bottom",
      },
      {
        id: "cmt-brand",
        title: "按品牌和商品筛选分组",
        description: "紫色是品牌、蓝色是商品。建议给不同商品建专属分组，下单时系统会优先抽本商品文案，不会串品。",
        selector: '[data-tour="comments-brand-filter"]',
        placement: "bottom",
      },
      {
        id: "cmt-groups",
        title: "左侧管理评论分组",
        description: "点任意分组切换右侧内容；点新建可以创建新分组，并指定属于哪个品牌和商品（或不限商品通用）。",
        selector: '[data-tour="comments-groups"]',
        placement: "right",
      },
      {
        id: "cmt-editor",
        title: "右侧编辑和批量导入文案",
        description: "支持一条条新增，也可以一次性批量导入多条评论；每条评论还能配「预设回复」，订单完成后自动回复。",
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
        title: "清理个人主页上的投流视频",
        description: "投流视频如果不想挂在达人个人主页上展示，就在这里批量隐藏或删除（会同步更新包装台账状态）。",
        selector: '[data-tour="visibility-header"]',
        placement: "bottom",
      },
      {
        id: "vis-workbench",
        title: "先选品牌和创作者账号",
        description: "选好对应账号后，可以从金牛视频库直接勾选，或者手动粘贴一串素材 ID 来查询。",
        selector: '[data-tour="visibility-workbench"]',
        placement: "bottom",
      },
      {
        id: "vis-table",
        title: "勾选视频并二次确认删除",
        description: "勾选目标视频后点批量删除，系统会先弹出预检确认框核对条数和风险，确认无误才会真正执行。",
        selector: '[data-tour="visibility-table"]',
        placement: "top",
      },
      {
        id: "vis-logs",
        title: "核对历史执行结果",
        description: "每次删除了多少条、哪几条成功或失败，都会记录在这里，方便事后核查。",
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
        title: "维护品牌和商品基础数据",
        description: "全系统的品牌筛选、商品归属、权限隔离和剪辑素材分类都依赖这里的数据。",
        selector: '[data-tour="brands-header"]',
        placement: "bottom",
      },
      {
        id: "brand-left",
        title: "左侧管理品牌",
        description: "可以新增、编辑品牌名称和颜色，也可以按住拖动图标调整品牌在下拉框里的展示顺序。",
        selector: '[data-tour="brands-left"]',
        placement: "right",
      },
      {
        id: "brand-right",
        title: "右侧管理该品牌的商品（SPU）",
        description: "选中左侧品牌后，在这里维护它旗下的所有商品，支持单个新增或一次性批量导入。",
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
        title: "管理团队成员账号和角色",
        description: "在这里给同事开账号、分配所属品牌范围，或者新建不同岗位的角色。",
        selector: '[data-tour="users-header"]',
        placement: "bottom",
      },
      {
        id: "user-tabs",
        title: "切换用户、角色与权限范围",
        description: "在「用户列表」管理个人账号与单独权限，切到「角色权限」按岗位打包配置功能，在「权限范围」设置平台和品牌可用权限。",
        selector: '[data-tour="users-tabs"]',
        placement: "bottom",
      },
      {
        id: "user-body",
        title: "按左侧权限树快速勾选",
        description: "打开用户权限、角色权限或权限范围弹窗后，可按左侧权限树分类展开或直接搜索权限名；勾选「已授权」或「仅看已选」能快速核对开通了哪些功能。",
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
        title: "后台操作记录留痕",
        description: "谁在什么时间登录、改了配置、下了单或删了数据，都会自动记录在这里，方便出错时排查。",
        selector: '[data-tour="audit-header"]',
        placement: "bottom",
      },
      {
        id: "audit-filters",
        title: "快速查到某一次操作",
        description: "按操作人、模块（如包装台账）、动作类型或日期范围就能秒搜目标记录。",
        selector: '[data-tour="audit-filters"]',
        placement: "bottom",
      },
      {
        id: "audit-table",
        title: "点开查看详情",
        description: "每行可查看脱敏后的请求路径和 IP 地址，点击小箭头能展开看更完整的操作详情。",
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
        title: "按分类切换系统配置",
        description: "外部平台授权、账号扫码登录、短链密钥和运行参数都分好类放在顶栏页签里。",
        selector: '[data-tour="settings-tabs"]',
        placement: "bottom",
      },
      {
        id: "set-web",
        title: "网页扫码登录管理",
        description: "登录快手创作者或磁力金牛网页账号。如果某个账号提示登录失效，点进来重新扫码就行。",
        selector: '[data-tour="settings-web-accounts"]',
        placement: "top",
      },
      {
        id: "set-pools",
        title: "服务账号与密钥池",
        description: "配置短链获取密钥和嗨创下单账号，改完可随时点检测连接或刷新当前余额。",
        selector: '[data-tour="settings-pools"]',
        placement: "bottom",
      },
      {
        id: "set-goods",
        title: "嗨创商品映射",
        description: "搜商品名称或编号，配置点赞、文评、收藏等包装方式对应下单到哪个商品。",
        selector: '[data-tour="settings-goods"]',
        placement: "top",
      },
      {
        id: "set-params",
        title: "运行参数设置",
        description: "调整监控时段、默认抽评条数和余额告警阈值，保存后立即生效。",
        selector: '[data-tour="settings-params"]',
        placement: "bottom",
      },
      {
        id: "set-session-alert",
        title: "账号失效告警群",
        description: "选好接收提醒的飞书群并保存，一旦有授权或登录过期，系统会第一时间发消息提醒你。",
        selector: '[data-tour="settings-session-alert"]',
        placement: "top",
      },
    ],
  },
};
