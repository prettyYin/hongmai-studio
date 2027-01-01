import { useState, type ReactNode } from "react";
import { mediaUrl } from "@/lib/mediaRefresh";

interface Props {
  src?: string | null;
  className: string;
  alt: string;
  fallback: ReactNode;
  onFailure?: () => void;
}

// Key by source so errors from an earlier image cannot hide a replacement.
export function MediaImage(props: Props) {
  const src = mediaUrl(props.src, window.location.origin);
  return src ? <ImageAttempt {...props} key={src} src={src} /> : props.fallback;
}

function ImageAttempt({ src, alt, className, fallback, onFailure }: Props & { src: string }) {
  const [failed, setFailed] = useState(false);
  if (failed) return fallback;
  return <img src={src} className={className} alt={alt} referrerPolicy="no-referrer"
    onError={() => { setFailed(true); onFailure?.(); }} />;
}
