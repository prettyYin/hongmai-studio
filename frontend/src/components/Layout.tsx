import { createPortal } from "react-dom";
import { BrandMark } from "@/components/BrandMark";
import React, { useCallback, useEffect, useState } from "react";
import { NavLink, Outlet, useLocation } from "react-router-dom";

import {
  Bell,
  Compass,
  EyeOff,
  FileSearch,
  Layers,
  LayoutDashboard,
  Menu,
  MessageSquareText,
  Radio,
  Scissors,
  Settings,
  ShieldCheck,
  Tags,
  X,
} from "lucide-react";

import { ForcePasswordResetModal } from "@/components/ForcePasswordResetModal";
import { AnnouncementBell } from "@/components/AnnouncementBell";
import { NotificationBell } from "@/components/NotificationBell";
import { OnboardingTour } from "@/components/OnboardingTour";
import { PageViewport } from "@/components/Pagination";
import { ThemeSwitcher } from "@/components/ThemeSwitcher";
import { UserProfileMenu } from "@/components/UserProfileMenu";
import { useAuth } from "@/lib/auth";
import {
  hasSeenPageTour,
  markPageTourSeen,
  resolveTourKey,
} from "@/lib/onboardingSteps";
import { PERMS, SYSTEM_ANY_READ_PERMS, type PermCode } from "@/lib/permissions";

interface NavItem {
  to: string;
  label: string;
  badge?: string;
  icon: React.ReactNode;
  perm?: PermCode | PermCode[];
  section?: "main" | "admin";
}

const NAV_ITEMS: NavItem[] = [
  { to: "/", label: "总览", icon: <LayoutDashboard className="w-4 h-4" />, section: "main" },
  {
    to: "/live",
    label: "直播监控",
    icon: <Radio className="w-4 h-4" />,
    perm: PERMS.LIVE_READ,
    section: "main",
  },
  {
    to: "/feishu",
    label: "飞书通知",
    icon: <Bell className="w-4 h-4" />,
    perm: PERMS.FEISHU_READ,
    section: "main",
  },
  {
    to: "/materials",
    label: "包装台账",
    icon: <Layers className="w-4 h-4" />,
    perm: [PERMS.MATERIAL_READ, PERMS.ORDER_READ, PERMS.AUTOMATION_READ],
    section: "main",
  },
  {
    to: "/clip-lab/sources",
    label: "剪辑工作台",
    icon: <Scissors className="w-4 h-4" />,
    perm: PERMS.CLIP_LAB_READ,
    section: "main",
  },
  {
    to: "/comments",
    label: "包装内容库",
    icon: <MessageSquareText className="w-4 h-4" />,
    perm: PERMS.COMMENT_READ,
    section: "main",
  },
  {
    to: "/visibility",
    label: "视频可见性",
    icon: <EyeOff className="w-4 h-4" />,
    perm: PERMS.VISIBILITY_READ,
    section: "main",
  },
  {
    to: "/admin/brands",
    label: "品牌与商品",
    icon: <Tags className="w-4 h-4" />,
    perm: PERMS.BRAND_READ,
    section: "admin",
  },
  {
    to: "/admin/users",
    label: "用户与权限",
    icon: <ShieldCheck className="w-4 h-4" />,
    perm: PERMS.RBAC_READ,
    section: "admin",
  },
  {
    to: "/admin/audit",
    label: "操作日志",
    icon: <FileSearch className="w-4 h-4" />,
    perm: PERMS.AUDIT_READ,
    section: "admin",
  },
  {
    to: "/admin/settings",
    label: "系统设置",
    icon: <Settings className="w-4 h-4" />,
    perm: SYSTEM_ANY_READ_PERMS,
    section: "admin",
  },
];

export function Layout() {
  const { user, isPureViewer, can } = useAuth();
  const location = useLocation();
  const [mobileOpen, setMobileOpen] = useState(false);

  const visibleMain = NAV_ITEMS.filter((n) => n.section === "main" && can(n.perm) && !(isPureViewer && n.perm === PERMS.CLIP_LAB_READ));
  const visibleAdmin = NAV_ITEMS.filter((n) => n.section === "admin" && can(n.perm));
  const mustResetPassword = Boolean(user?.must_change_password && !isPureViewer);

  const currentTourKey = resolveTourKey(location.pathname, location.search);
  const [announcementPopupOpen, setAnnouncementPopupOpen] = useState(false);
  const [tourOpen, setTourOpen] = useState(false);
  const [tourRunId, setTourRunId] = useState(0);

  useEffect(() => {
    setTourOpen(false);
    if (!user?.id || !currentTourKey || mustResetPassword || announcementPopupOpen) return;
    if (hasSeenPageTour(user.id, currentTourKey)) return;

    const timer = window.setTimeout(() => {
      setTourRunId((n) => n + 1);
      setTourOpen(true);
    }, 380);
    return () => window.clearTimeout(timer);
  }, [user?.id, currentTourKey, mustResetPassword, announcementPopupOpen]);

  const handleCloseTour = useCallback(() => {
    if (user?.id && currentTourKey) {
      markPageTourSeen(user.id, currentTourKey);
    }
    setTourOpen(false);
  }, [user?.id, currentTourKey]);

  const handleStartTour = useCallback(() => {
    if (!currentTourKey) return;
    setTourRunId((n) => n + 1);
    setTourOpen(true);
  }, [currentTourKey]);

  const [heading, setHeading] = useState<HTMLHeadingElement | null>(null);
  const [tabs, setTabs] = useState<HTMLDivElement | null>(null);
  const [compact, setCompact] = useState(false);
  const closeButton = React.useRef<HTMLButtonElement>(null);
  useEffect(() => {
    if (!mobileOpen) return;
    const previous = document.activeElement;
    closeButton.current?.focus();
    const escape = (e: KeyboardEvent) => {
      if (e.key === "Escape" && !document.querySelector('[role="dialog"]')) setMobileOpen(false);
    };
    const wide = window.matchMedia("(min-width: 1024px)");
    const close = () => setMobileOpen(false);
    wide.addEventListener("change", close);
    document.addEventListener("keydown", escape);
    return () => {
      document.removeEventListener("keydown", escape);
      wide.removeEventListener("change", close);
      if (previous instanceof HTMLElement) previous.focus();
    };
  }, [mobileOpen]);

  const toggle = () => window.matchMedia("(min-width: 1024px)").matches
    ? setCompact(value => !value)
    : setMobileOpen(true);
  const shortcuts: Record<string, string> = { "/": "总览", "/live": "直播", "/materials": "包装", "/clip-lab/sources": "剪辑" };
  function link(item: NavItem, short = false) {
    const active = item.to === "/clip-lab/sources" ? location.pathname.startsWith("/clip-lab/") : location.pathname === item.to;
    return <NavLink key={item.to} to={item.to} title={item.label} aria-label={item.label}
      className={active ? "is-current" : ""} onClick={() => setMobileOpen(false)}>
      {item.icon}<span>{short ? shortcuts[item.to] : item.label}</span>
    </NavLink>;
  }
  return (
    <div className="hm-shell" data-compact={compact} data-open={mobileOpen}>
      {mobileOpen && <div className="hm-scrim" onClick={() => setMobileOpen(false)} />}
      <aside className="hm-rail" aria-label="工作区">
        <div className="hm-brand">
          <BrandMark /><strong>红脉工坊</strong>
          <button type="button" ref={closeButton} aria-label="关闭菜单" onClick={() => setMobileOpen(false)}><X /></button>
        </div>
        <nav aria-label="主导航">
          {visibleMain.map(n => link(n))}
          {visibleAdmin.length > 0 && <h2>系统管理</h2>}
          {visibleAdmin.map(n => link(n))}
        </nav>
        <div className="hm-tools"><ThemeSwitcher variant="compact" /></div>
      </aside>
      <div className="hm-work" inert={mobileOpen}>
        <header className="hm-topbar">
          <div className="hm-heading">
            <button type="button" onClick={toggle} title="切换侧边栏" aria-label="切换侧边栏"><Menu size={21} /></button>
            <h1 ref={setHeading} />
          </div>
          <div ref={setTabs} className="hm-tabs" />
          <div data-tour="topbar-actions" className="hm-account">
            {currentTourKey && <button type="button" title="新手引导" aria-label="新手引导"
              className="hm-guide" onClick={handleStartTour}><Compass /></button>}
            {isPureViewer ? <span>只读</span> : <><AnnouncementBell blocked={mustResetPassword} onPopupOpenChange={setAnnouncementPopupOpen} /><NotificationBell /></>}
            <div className="hm-profile"><UserProfileMenu onTour={currentTourKey ? handleStartTour : undefined} /></div>
          </div>
        </header>
        <HeaderSlots.Provider value={{ heading, tabs }}>
          <PageViewport className="hm-main">
            <div className="hm-page" key={location.pathname} data-route={location.pathname}>
              <PageBoundary>
                <React.Suspense fallback={<div className="hm-loading" role="status">加载中</div>}>
                  <Outlet />
                </React.Suspense>
              </PageBoundary>
            </div>
          </PageViewport>
        </HeaderSlots.Provider>
        <nav className="hm-dock" aria-label="快捷导航">
          {visibleMain.filter(n => shortcuts[n.to]).map(n => link(n, true))}
          <button type="button" onClick={toggle}><Menu /><span>全部</span></button>
        </nav>
      </div>

      {mustResetPassword && <ForcePasswordResetModal />}
      <OnboardingTour
        open={tourOpen && !mustResetPassword && !announcementPopupOpen}
        pageKey={currentTourKey}
        runId={tourRunId}
        onClose={handleCloseTour}
      />
    </div>
  );
}


// A stale asset after a release must not leave the user without navigation.
class PageBoundary extends React.Component<React.PropsWithChildren, { failed: boolean }> {
  state = { failed: false };
  static getDerivedStateFromError() { return { failed: true }; }
  render() {
    if (!this.state.failed) return this.props.children;
    return <div className="hm-loading" role="alert">
      页面加载失败
      <button className="theme-btn-secondary px-4 py-2" onClick={() => window.location.reload()}>重新加载</button>
    </div>;
  }
}

// Pages own their title and tab state, the workspace owns their fixed positions.
const HeaderSlots = React.createContext<{ heading: HTMLElement | null; tabs: HTMLElement | null } | null>(null);

export function WorkspaceTitle({ children }: { children: React.ReactNode }) {
  const slots = React.useContext(HeaderSlots);
  return slots ? slots.heading && createPortal(children, slots.heading) : <h1>{children}</h1>;
}

export function WorkspaceTabs({ children }: { children: React.ReactNode }) {
  const slots = React.useContext(HeaderSlots);
  return slots ? slots.tabs && createPortal(children, slots.tabs) : children;
}
