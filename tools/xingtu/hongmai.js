// The workbench uses history navigation. There is no content script reinjection
// when a logged-in user follows the sidebar link from a different route.
(() => {
  "use strict";
  const origin = "http://127.0.0.1:15173";
  const here = () => window === window.top && location.origin === origin &&
    location.pathname === "/clip-lab/precheck" && !location.username && !location.password;
  let subscribed = false;
  let pending = false;
  let again = false;
  chrome.runtime.onMessage.addListener((message, sender, reply) => {
    if (sender.id === chrome.runtime.id && message?.kind === "hongmai-location") {
      reply({precheck: subscribed && here()});
    }
  });
  async function publish() {
    if (!here() || !subscribed || !chrome.runtime?.id) return;
    if (pending) { again = true; return; }
    pending = true;
    try {
      const response = await chrome.runtime.sendMessage({op: "snapshot"});
      if (response?.ok && subscribed && here()) {
        window.postMessage({
          type: "hongmai.xingtu.data.v1",
          records: response.records,
          time: response.time
        }, origin);
      }
    } catch {
      // On extension reload the UI keeps the last verified read and marks it offline.
    } finally {
      pending = false;
      if (again) { again = false; void publish(); }
    }
  }
  window.addEventListener("message", e => {
    if (e.source !== window || e.origin !== origin) return;
    if (e.data?.type === "hongmai.xingtu.close.v1") subscribed = false;
    if (e.data?.type === "hongmai.xingtu.read.v1" && here()) {
      subscribed = true;
      void publish();
    }
  });
  chrome.storage.onChanged.addListener((changes, area) => {
    if (area === "local" && changes.xt2) void publish();
  });
})();
