import { useEffect, useState } from "react";
import { CheckCircle2, LoaderCircle, Save, Sparkles, PlugZap } from "lucide-react";
import { GlassCard } from "@/components/GlassCard";
import { PasswordInput } from "@/components/PasswordInput";
import { useToast } from "@/components/Toast";
import { clipApi, type AiEngineConfig } from "@/lib/clipLab";

const PROVIDER_DEFAULTS = {
  ark: {
    label: "火山引擎方舟 (Doubao VLM)",
    base_url: "https://ark.cn-beijing.volces.com/api/v3",
    model: "doubao-seed-2-1-pro-260915",
    hint: "支持 doubao-seed-2-1-pro-260915 / doubao-seed-2-1-lite-260915 等多模态视觉模型，默认复用根目录 ark_api_key.txt。",
  },
  gemini: {
    label: "Google Gemini",
    base_url: "https://generativelanguage.googleapis.com/v1beta",
    model: "gemini-2.5-flash",
    hint: "原生多模态视频/图片 JSON 理解，需填写 Gemini API Key。",
  },
  openai_compat: {
    label: "OpenAI 兼容 / 本地高配服务器",
    base_url: "http://127.0.0.1:8000/v1",
    model: "Qwen2.5-VL-72B-Instruct",
    hint: "用于未来无缝切换至自建 vLLM / Ollama / 任意 OpenAI 兼容网关。",
  },
} as const;

export function AiEngineSettings() {
  const { showToast } = useToast();
  const [cfg, setCfg] = useState<AiEngineConfig | null>(null);
  const [provider, setProvider] = useState<"ark" | "gemini" | "openai_compat">("ark");
  const [baseUrl, setBaseUrl] = useState("");
  const [model, setModel] = useState("");
  const [apiKey, setApiKey] = useState("");
  const [timeoutSec, setTimeoutSec] = useState(180);
  const [saving, setSaving] = useState(false);
  const [testing, setTesting] = useState(false);
  const [testInfo, setTestInfo] = useState<string>("");
  const [testingMk, setTestingMk] = useState(false);
  const [mkInfo, setMkInfo] = useState<string>("");
  const [error, setError] = useState("");

  useEffect(() => {
    clipApi.getAiConfig().then(data => {
      setCfg(data);
      setProvider(data.provider);
      setBaseUrl(data.base_url);
      setModel(data.model);
      setTimeoutSec(data.timeout_seconds);
    }).catch(e => {
      setError(e instanceof Error ? e.message : "仅管理员可读取 AI 拆片引擎配置");
    });
  }, []);

  if (error) return null;

  function switchProvider(next: "ark" | "gemini" | "openai_compat") {
    setProvider(next);
    setBaseUrl(PROVIDER_DEFAULTS[next].base_url);
    setModel(PROVIDER_DEFAULTS[next].model);
    setApiKey("");
    setTestInfo("");
  }

  async function save() {
    setSaving(true);
    try {
      const updated = await clipApi.saveAiConfig({
        provider,
        base_url: baseUrl.trim(),
        model: model.trim(),
        api_key: apiKey.trim() || undefined,
        timeout_seconds: timeoutSec,
      });
      setCfg(updated);
      setApiKey("");
      showToast("AI 拆片引擎配置已保存并即时生效", "success");
    } catch (e) {
      showToast(e instanceof Error ? e.message : "保存失败", "error");
    } finally {
      setSaving(false);
    }
  }

  async function test() {
    setTesting(true);
    setTestInfo("");
    try {
      const res = await clipApi.testAiConfig({
        provider,
        base_url: baseUrl.trim(),
        model: model.trim(),
        api_key: apiKey.trim() || undefined,
      });
      const msg = `连通成功 · ${res.model} · ${res.elapsed_ms}ms`;
      setTestInfo(msg);
      showToast(msg, "success");
    } catch (e) {
      const msg = e instanceof Error ? e.message : "连通性测试失败";
      setTestInfo(`测试失败：${msg}`);
      showToast(msg, "error");
    } finally {
      setTesting(false);
    }
  }

  async function testMediaKit() {
    setTestingMk(true);
    setMkInfo("");
    try {
      const res = await clipApi.testMediaKit();
      const msg = `AI MediaKit 鉴权通过 · ${res.elapsed_ms}ms`;
      setMkInfo(msg);
      showToast(msg, "success");
    } catch (e) {
      const msg = e instanceof Error ? e.message : "AI MediaKit 连通性测试失败";
      setMkInfo(`测试失败：${msg}`);
      showToast(msg, "error");
    } finally {
      setTestingMk(false);
    }
  }

  return (
    <GlassCard className="p-4 sm:p-6 space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-2">
          <Sparkles size={18} className="theme-text-accent" />
          <h2 className="text-base font-semibold">红脉工坊 v1.0 · AI 多模态拆片引擎</h2>
        </div>
        {cfg && (
          <span className="text-xs px-2.5 py-1 rounded-full border border-[var(--border-subtle)] theme-text-muted">
            当前来源：{cfg.source === "db" ? "系统设置" : cfg.source === "env" ? "环境变量" : "本地文件"}
            {cfg.api_key_configured ? ` · 密钥 ${cfg.api_key_masked}` : " · 未配置密钥"}
          </span>
        )}
      </div>
      <p className="text-xs theme-text-muted">{PROVIDER_DEFAULTS[provider].hint}</p>

      <div className="grid gap-3 md:grid-cols-2">
        <label className="space-y-1 text-xs theme-text-muted">
          <span>模型提供商</span>
          <select className="theme-select w-full h-10 rounded-xl px-3 text-sm" value={provider}
            onChange={e => switchProvider(e.target.value as "ark" | "gemini" | "openai_compat")}>
            {Object.entries(PROVIDER_DEFAULTS).map(([k, v]) => (
              <option key={k} value={k}>{v.label}</option>
            ))}
          </select>
        </label>
        <label className="space-y-1 text-xs theme-text-muted">
          <span>模型名 / Endpoint ID</span>
          <input className="theme-input w-full h-10 rounded-xl px-3 text-sm" value={model}
            onChange={e => setModel(e.target.value)} placeholder="例如 doubao-seed-2-1-pro-260915" />
        </label>
        <label className="space-y-1 text-xs theme-text-muted">
          <span>API Base URL</span>
          <input className="theme-input w-full h-10 rounded-xl px-3 text-sm" value={baseUrl}
            onChange={e => setBaseUrl(e.target.value)} />
        </label>
        <label className="space-y-1 text-xs theme-text-muted">
          <span>请求超时（秒）</span>
          <input type="number" min={30} max={600} className="theme-input w-full h-10 rounded-xl px-3 text-sm"
            value={timeoutSec} onChange={e => setTimeoutSec(Number(e.target.value) || 180)} />
        </label>
      </div>

      <label className="block space-y-1 text-xs theme-text-muted">
        <span>API Key（留空表示保留当前已配置密钥）</span>
        <PasswordInput value={apiKey} onChange={e => setApiKey(e.target.value)}
          placeholder={cfg?.api_key_masked ? `已保存 ${cfg.api_key_masked}，输入新密钥可覆盖` : "请输入 API Key"} />
      </label>

      <div className="flex flex-wrap items-center gap-2 pt-1">
        <button type="button" className="theme-btn-primary inline-flex items-center gap-1.5 rounded-xl h-9 px-4 text-sm font-medium disabled:opacity-50"
          disabled={saving || !model.trim()} onClick={() => void save()}>
          {saving ? <LoaderCircle size={15} className="animate-spin" /> : <Save size={15} />}
          保存配置
        </button>
        <button type="button" className="theme-btn-secondary inline-flex items-center gap-1.5 rounded-xl h-9 px-3.5 text-sm disabled:opacity-50"
          disabled={testing || !model.trim()} onClick={() => void test()}>
          {testing ? <LoaderCircle size={15} className="animate-spin" /> : <PlugZap size={15} />}
          测试多模态连通性
        </button>
        {testInfo && (
          <span className={"inline-flex items-center gap-1 text-xs " + (testInfo.startsWith("连通成功") ? "text-[var(--tone-emerald-text)]" : "text-[var(--tone-rose-text)]")}>
            {testInfo.startsWith("连通成功") && <CheckCircle2 size={14} />}
            {testInfo}
          </span>
        )}
      </div>

      {cfg && (
        <div className="pt-3 border-t border-[var(--border-subtle)] flex flex-wrap items-center justify-between gap-2">
          <div className="text-xs space-y-0.5">
            <div className="font-medium theme-text-main">火山 AI MediaKit（原料库分层无痕去字幕引擎）</div>
            <div className="theme-text-muted">
              {cfg.mediakit_configured
                ? `已配置密钥 ${cfg.mediakit_key_masked} · 来源：${cfg.mediakit_source === "db" ? "系统设置" : cfg.mediakit_source === "env" ? "环境变量" : "本地 ai_mediakit.txt"}`
                : "未配置 ai_mediakit.txt / MEDIAKIT_API_KEY"}
              {cfg.mediakit_endpoint ? ` · ${cfg.mediakit_endpoint}` : ""}
            </div>
          </div>
          <div className="flex items-center gap-2">
            <button type="button" className="theme-btn-secondary inline-flex items-center gap-1.5 rounded-xl h-8 px-3 text-xs disabled:opacity-50"
              disabled={testingMk || !cfg.mediakit_configured} onClick={() => void testMediaKit()}>
              {testingMk ? <LoaderCircle size={13} className="animate-spin" /> : <PlugZap size={13} />}
              测试去字幕连通
            </button>
            {mkInfo && (
              <span className={"inline-flex items-center gap-1 text-xs " + (mkInfo.startsWith("AI MediaKit 鉴权通过") ? "text-[var(--tone-emerald-text)]" : "text-[var(--tone-rose-text)]")}>
                {mkInfo.startsWith("AI MediaKit 鉴权通过") && <CheckCircle2 size={13} />}
                {mkInfo}
              </span>
            )}
          </div>
        </div>
      )}
    </GlassCard>
  );
}
