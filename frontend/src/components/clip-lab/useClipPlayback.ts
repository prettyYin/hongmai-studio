import { useEffect, useState } from "react";
import { API_BASE, apiRequest } from "@/lib/api";
import { useAuth } from "@/lib/auth";
import type { UserProfile } from "@/types/api";

const path = "/api/v1/clip-lab/playback";
type Grant = { base: string; refreshAt: number };
// A refreshed profile or a new login must obtain its own media grant.
const sessions = new WeakMap<UserProfile, Grant>();

export function useClipPlayback() {
  const { user } = useAuth();
  const [base, setBase] = useState(() => {
    const grant = user && sessions.get(user);
    return grant && grant.refreshAt > Date.now() ? grant.base : "";
  });
  const [error, setError] = useState("");
  const [attempt, setAttempt] = useState(0);

  useEffect(() => {
    if (!user) return;
    const profile = user;
    const controller = new AbortController();
    const { signal } = controller;
    let pending = false;
    let timer: number;
    async function refresh() {
      if (pending) return;
      clearTimeout(timer);
      let grant = sessions.get(profile);
      if (!grant || grant.refreshAt <= Date.now()) {
        pending = true;
        try {
          const session = await apiRequest<{ user_id: number; expires_in: number }>(
            path + "/session", { signal, credentials: "include" },
          );
          if (signal.aborted) return;
          if (session.user_id !== profile.id) throw new Error("账号已切换，请刷新页面");
          grant = {
            base: API_BASE + path + "/" + profile.id,
            refreshAt: Date.now() + Math.max(1, session.expires_in - 120) * 1000,
          };
          sessions.set(profile, grant);
        } catch (e) {
          if (!signal.aborted) {
            setError(e instanceof Error ? e.message : "预览加载失败");
            timer = window.setTimeout(refresh, 15000);
          }
          return;
        } finally {
          pending = false;
        }
      }
      setError("");
      setBase(grant.base);
      timer = window.setTimeout(refresh, grant.refreshAt - Date.now());
    }
    const resume = () => { if (!document.hidden) void refresh(); };
    void refresh();
    document.addEventListener("visibilitychange", resume);
    return () => {
      controller.abort();
      clearTimeout(timer);
      document.removeEventListener("visibilitychange", resume);
    };
  }, [user, attempt]);

  function retry() {
    if (user) sessions.delete(user);
    setError("");
    setBase("");
    setAttempt(n => n + 1);
  }
  return { base, error, retry };
}
