import { BrandMark } from "@/components/BrandMark";
import React, { useState } from "react";
import { Navigate, useLocation, useNavigate } from "react-router-dom";
import { motion } from "framer-motion";
import { Lock, User } from "lucide-react";
import { PasswordInput } from "@/components/PasswordInput";
import { ThemeSwitcher } from "@/components/ThemeSwitcher";
import { useAuth } from "@/lib/auth";

export function LoginPage() {
  const { user, login } = useAuth();
  const navigate = useNavigate();
  const requested = useLocation().state?.clipLab;
  const destination = typeof requested === "string" && /^\/clip-lab(?:\/sources|\/library|\/outputs|\/review\/\d+|\/remix\/\d+(?:\/\d+)?)?\/?$/.test(requested)
    ? requested : "/";
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);

  if (user) {
    return <Navigate to={destination} replace />;
  }

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!username.trim() || !password) {
      setError("请输入账号和密码");
      return;
    }
    setError(null);
    setSubmitting(true);
    try {
      await login(username.trim(), password);
      navigate(destination, { replace: true });
    } catch (err) {
      setError(err instanceof Error ? err.message : "登录失败，请检查账号或密码");
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <div className="hm-login min-h-dvh flex items-center justify-center p-4 relative overflow-hidden">


      <div className="fixed top-4 right-4 z-20">
        <ThemeSwitcher variant="pill" />
      </div>

      <motion.div
        initial={{ opacity: 0, y: 20, scale: 0.97 }}
        animate={{ opacity: 1, y: 0, scale: 1 }}
        transition={{ duration: 0.45, ease: [0.2, 0.8, 0.2, 1] }}
        className="relative z-10 w-full max-w-md rounded-3xl theme-card backdrop-blur-2xl p-8"
      >
        <div className="flex flex-col items-center text-center mb-8">
          <BrandMark large />
          <h1 className="text-2xl font-bold mt-4">红脉工坊</h1>
        </div>

        <form onSubmit={handleSubmit} className="space-y-4">
          <div>
            <label htmlFor="username" className="block text-xs font-medium text-[var(--text-muted)] mb-1.5">
              账号
            </label>
            <div className="relative">
              <User className="w-4 h-4 text-[var(--text-muted)] absolute left-3.5 top-1/2 -translate-y-1/2" />
              <input
                type="text"
                id="username" autoComplete="username"
                value={username}
                onChange={(e) => setUsername(e.target.value)}
                placeholder="请输入账号"
                className="w-full pl-10 pr-4 py-3 rounded-xl theme-input text-sm"
              />
            </div>
          </div>

          <div>
            <label htmlFor="password" className="block text-xs font-medium text-[var(--text-muted)] mb-1.5">
              密码
            </label>
            <PasswordInput
              value={password}
              onChange={(e) => setPassword(e.target.value)}
              id="password" autoComplete="current-password"
              placeholder="请输入密码"
              leftIcon={<Lock className="w-4 h-4 text-[var(--text-muted)]" />}
              inputClassName="py-3 rounded-xl theme-input text-sm"
            />
          </div>

          {error && (
            <div className="rounded-xl border badge-rose px-3.5 py-2.5 text-xs">
              {error}
            </div>
          )}

          <button
            type="submit"
            disabled={submitting}
            className="w-full py-3 rounded-xl theme-btn-primary font-semibold text-sm flex items-center justify-center gap-2 disabled:opacity-60 cursor-pointer"
          >
            <span>{submitting ? "正在登录..." : "登录"}</span>
          </button>
        </form>
      </motion.div>
    </div>
  );
}
