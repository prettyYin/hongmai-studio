import React from "react";
import { BrowserRouter, Navigate, Outlet, Route, Routes, useLocation } from "react-router-dom";
import { ConfirmProvider } from "@/components/ConfirmDialog";
import { ClipUploadQueue } from "@/components/ClipUploadQueue";
import { Layout } from "@/components/Layout";
import { RequirePermission } from "@/components/PermissionGate";
import { ToastProvider } from "@/components/Toast";
import { AuthProvider, useAuth } from "@/lib/auth";
import { PERMS, SYSTEM_ANY_READ_PERMS } from "@/lib/permissions";
import { ThemeProvider } from "@/lib/theme";
import { DashboardPage } from "@/pages/DashboardPage";
import { LoginPage } from "@/pages/LoginPage";

const AdminUsersRolesPage = React.lazy(() => import("@/pages/AdminUsersRolesPage").then(m => ({ default: m.AdminUsersRolesPage })));
const AuditLogsPage = React.lazy(() => import("@/pages/AuditLogsPage").then(m => ({ default: m.AuditLogsPage })));
const BrandsSpuPage = React.lazy(() => import("@/pages/BrandsSpuPage").then(m => ({ default: m.BrandsSpuPage })));
const CommentLibraryPage = React.lazy(() => import("@/pages/CommentLibraryPage").then(m => ({ default: m.CommentLibraryPage })));
const ClipSourcesPage = React.lazy(() => import("@/pages/ClipSourcesPage").then(m => ({ default: m.ClipSourcesPage })));
const ClipLibraryPage = React.lazy(() => import("@/pages/ClipLibraryPage").then(m => ({ default: m.ClipLibraryPage })));
const ClipRemixPage = React.lazy(() => import("@/pages/ClipRemixPage").then(m => ({ default: m.ClipRemixPage })));
const ClipOutputsPage = React.lazy(() => import("@/pages/ClipOutputsPage").then(m => ({ default: m.ClipOutputsPage })));
const ClipReviewPage = React.lazy(() => import("@/pages/ClipReviewPage").then(m => ({ default: m.ClipReviewPage })));
const CreatorVisibilityPage = React.lazy(() => import("@/pages/CreatorVisibilityPage").then(m => ({ default: m.CreatorVisibilityPage })));
const FeishuGroupsPage = React.lazy(() => import("@/pages/FeishuGroupsPage").then(m => ({ default: m.FeishuGroupsPage })));
const LiveMonitorPage = React.lazy(() => import("@/pages/LiveMonitorPage").then(m => ({ default: m.LiveMonitorPage })));
const MaterialsLedgerPage = React.lazy(() => import("@/pages/MaterialsLedgerPage").then(m => ({ default: m.MaterialsLedgerPage })));
const SystemSettingsPage = React.lazy(() => import("@/pages/SystemSettingsPage").then(m => ({ default: m.SystemSettingsPage })));

function RequireAuth({ children }: { children: React.ReactNode }) {
  const { user, loading } = useAuth();
  const location = useLocation();
  if (loading) {
    return (
      <div className="min-h-screen bg-[var(--bg-primary)] flex items-center justify-center text-sm text-[var(--text-muted)]">
        正在加载红脉工坊...
      </div>
    );
  }
  if (!user) {
    return <Navigate to="/login" replace state={{ clipLab: location.pathname }} />;
  }
  return <>{children}</>;
}

function ClipWorkspace() {
  const { isPureViewer } = useAuth();
  // The source, library and output APIs exclude demo visitors even with read access.
  if (isPureViewer) return <Navigate to="/" replace />;
  return <RequirePermission perm={PERMS.CLIP_LAB_READ}><Outlet /></RequirePermission>;
}

function ClipReviewRoute() {
  const { can } = useAuth();
  return can(PERMS.CLIP_LAB_IMPORT) || can(PERMS.CLIP_LAB_ANNOTATE)
    ? <ClipReviewPage /> : <Navigate to="/clip-lab/library" replace />;
}

export function App() {
  return (
    <ThemeProvider>
      <ToastProvider>
        <ConfirmProvider>
          <AuthProvider>
          <BrowserRouter>
            <Routes>
              <Route path="/login" element={<LoginPage />} />
              <Route
                path="/"
                element={
                  <RequireAuth>
                    <ClipUploadQueue><Layout /></ClipUploadQueue>
                  </RequireAuth>
                }
              >
                <Route index element={<DashboardPage />} />
                <Route path="clip-lab" element={<ClipWorkspace />}>
                  <Route index element={<Navigate to="/clip-lab/sources" replace />} />
                  <Route path="sources" element={<ClipSourcesPage />} />
                  <Route path="library" element={<ClipLibraryPage />} />
                  <Route path="review/:sourceId" element={<ClipReviewRoute />} />
                  <Route path="outputs" element={<ClipOutputsPage />} />
                  <Route path="remix/:sourceId/:jobId?" element={<ClipRemixPage />} />
                </Route>
                <Route
                  path="live"
                  element={
                    <RequirePermission perm={PERMS.LIVE_READ}>
                      <LiveMonitorPage />
                    </RequirePermission>
                  }
                />
                <Route
                  path="feishu"
                  element={
                    <RequirePermission perm={PERMS.FEISHU_READ}>
                      <FeishuGroupsPage />
                    </RequirePermission>
                  }
                />
                <Route
                  path="materials"
                  element={
                    <RequirePermission
                      perm={[PERMS.MATERIAL_READ, PERMS.ORDER_READ, PERMS.AUTOMATION_READ]}
                    >
                      <MaterialsLedgerPage />
                    </RequirePermission>
                  }
                />
                <Route
                  path="comments"
                  element={
                    <RequirePermission perm={PERMS.COMMENT_READ}>
                      <CommentLibraryPage />
                    </RequirePermission>
                  }
                />
                <Route
                  path="visibility"
                  element={
                    <RequirePermission perm={PERMS.VISIBILITY_READ}>
                      <CreatorVisibilityPage />
                    </RequirePermission>
                  }
                />
                <Route
                  path="admin/brands"
                  element={
                    <RequirePermission perm={PERMS.BRAND_READ}>
                      <BrandsSpuPage />
                    </RequirePermission>
                  }
                />
                <Route
                  path="admin/users"
                  element={
                    <RequirePermission perm={PERMS.RBAC_READ}>
                      <AdminUsersRolesPage />
                    </RequirePermission>
                  }
                />
                <Route
                  path="admin/audit"
                  element={
                    <RequirePermission perm={PERMS.AUDIT_READ}>
                      <AuditLogsPage />
                    </RequirePermission>
                  }
                />
                <Route
                  path="admin/settings"
                  element={
                    <RequirePermission perm={SYSTEM_ANY_READ_PERMS}>
                      <SystemSettingsPage />
                    </RequirePermission>
                  }
                />
                <Route path="*" element={<Navigate to="/" replace />} />
              </Route>
            </Routes>
          </BrowserRouter>
        </AuthProvider>
        </ConfirmProvider>
      </ToastProvider>
    </ThemeProvider>
  );
}

export default App;
