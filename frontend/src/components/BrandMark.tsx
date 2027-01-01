import { Activity, SquareActivity } from "lucide-react";
import { useEffect, useRef } from "react";
import { useTheme } from "@/lib/theme";

export function BrandMark({ large = false }: { large?: boolean }) {
  const icon = useRef<SVGSVGElement>(null);
  const { theme } = useTheme();

  // Favicons have no access to the page's CSS variables.
  useEffect(() => {
    if (!icon.current) return;
    const svg = icon.current.cloneNode(true) as SVGSVGElement;
    const colors = getComputedStyle(document.documentElement);
    svg.removeAttribute("class");
    svg.setAttribute("stroke", colors.getPropertyValue("--text-on-accent").trim());
    // SVG image decoders ignore the border-radius of the root SVG.
    const tile = svg.querySelector("rect")!;
    tile.setAttribute("stroke", "none");
    tile.setAttribute("rx", "4.5");
    tile.setAttribute("fill", colors.getPropertyValue("--accent-1").trim());
    const link = document.querySelector<HTMLLinkElement>('link[rel="icon"]');
    if (link) link.href = "data:image/svg+xml," + encodeURIComponent(new XMLSerializer().serializeToString(svg));
  }, [theme]);

  return <span className={large ? "hm-mark hm-mark-large" : "hm-mark"} aria-hidden="true">
    <Activity size={large ? 28 : 20} />
    <SquareActivity ref={icon} className="hidden" size={32} viewBox="3 3 18 18" strokeWidth={1.5} />
  </span>;
}
