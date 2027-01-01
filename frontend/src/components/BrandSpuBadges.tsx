interface BrandSpuBadgesProps {
  brand?: string | null;
  spu?: string | null;
  fallback?: string;
  size?: "xs" | "sm";
  className?: string;
}

export function BrandSpuBadges({
  brand,
  spu,
  fallback,
  size = "xs",
  className = "",
}: BrandSpuBadgesProps) {
  const b = brand?.trim() || "";
  const s = spu?.trim() || "";
  const sizing = size === "sm" ? "text-xs px-2.5 py-0.5" : "text-[11px] px-2 py-0.5";

  if (!b && !s) {
    if (!fallback) return null;
    return <span className={`text-xs theme-text-muted ${className}`}>{fallback}</span>;
  }

  return (
    <span className={`inline-flex items-center gap-1.5 flex-wrap min-w-0 max-w-full ${className}`}>
      {b && (
        <span
          title={`品牌：${b}`}
          className={`inline-flex items-center max-w-full rounded-full border badge-violet font-medium leading-tight ${sizing}`}
        >
          <span className="truncate">{b}</span>
        </span>
      )}
      {s && (
        <span
          title={`商品：${s}`}
          className={`inline-flex items-center max-w-full rounded-full border badge-sky font-medium leading-tight ${sizing}`}
        >
          <span className="truncate">{s}</span>
        </span>
      )}
    </span>
  );
}
