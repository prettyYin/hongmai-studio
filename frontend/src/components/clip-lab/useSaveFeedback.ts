import { useCallback, useEffect, useState } from "react";

// Each successful save restarts the timer. Opening an existing draft is silent.
export function useSaveFeedback() {
  const [savedAt, setSavedAt] = useState(0);
  const markSaved = useCallback(() => setSavedAt(Date.now()), []);
  const clearSaved = useCallback(() => setSavedAt(0), []);
  useEffect(() => {
    if (!savedAt) return;
    const timer = window.setTimeout(clearSaved, 2000);
    return () => window.clearTimeout(timer);
  }, [savedAt, clearSaved]);
  return { justSaved: !!savedAt, markSaved, clearSaved };
}
