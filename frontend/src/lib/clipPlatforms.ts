import { useEffect, useState } from "react";
import { api } from "@/lib/api";
import type { PlatformBrief } from "@/types/api";

const FALLBACK_PLATFORMS: PlatformBrief[] = [
  { id: -1, code: "douyin", name: "抖音", accent_color: "#fe2c55" },
  { id: -2, code: "kuaishou", name: "快手", accent_color: "#ff5000" },
  { id: -3, code: "xiaohongshu", name: "小红书", accent_color: "#ff2442" },
  { id: -4, code: "wechat_channels", name: "视频号", accent_color: "#07c160" },
  { id: -5, code: "tmall", name: "天猫", accent_color: "#ff0036" },
];

let cachedPlatforms: PlatformBrief[] | null = null;
let inflight: Promise<PlatformBrief[]> | null = null;

export function invalidateClipPlatformsCache() {
  cachedPlatforms = null;
}

export async function fetchClipPlatforms(): Promise<PlatformBrief[]> {
  if (cachedPlatforms) return cachedPlatforms;
  if (!inflight) {
    inflight = api
      .get<PlatformBrief[]>("/api/v1/platforms/options")
      .then((rows) => {
        cachedPlatforms = Array.isArray(rows) && rows.length ? rows : FALLBACK_PLATFORMS;
        return cachedPlatforms;
      })
      .catch(() => FALLBACK_PLATFORMS)
      .finally(() => {
        inflight = null;
      });
  }
  return inflight;
}

export function useClipPlatforms() {
  const [platforms, setPlatforms] = useState<PlatformBrief[]>(cachedPlatforms ?? FALLBACK_PLATFORMS);
  useEffect(() => {
    let active = true;
    void fetchClipPlatforms().then((rows) => {
      if (active) setPlatforms(rows);
    });
    return () => {
      active = false;
    };
  }, []);
  return platforms;
}

export function platformLabel(code: string | undefined, platforms: PlatformBrief[]): string {
  const key = (code || "kuaishou").toLowerCase();
  const hit = platforms.find((p) => p.code.toLowerCase() === key);
  if (hit) return hit.name;
  return FALLBACK_PLATFORMS.find((p) => p.code === key)?.name || code || "快手";
}

export function platformColor(code: string | undefined, platforms: PlatformBrief[]): string {
  const key = (code || "kuaishou").toLowerCase();
  return (
    platforms.find((p) => p.code.toLowerCase() === key)?.accent_color
    || FALLBACK_PLATFORMS.find((p) => p.code === key)?.accent_color
    || "#64748b"
  );
}

export function lastPlatformKey(userId?: number): string {
  return `hongmai.clipLab.lastPlatform.v1:${userId ?? "anon"}`;
}
