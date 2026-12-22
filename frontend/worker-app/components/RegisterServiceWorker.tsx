"use client";

import { useEffect } from "react";

export function RegisterServiceWorker() {
  useEffect(() => {
    if (!("serviceWorker" in navigator) || process.env.NODE_ENV !== "production") return;
    navigator.serviceWorker.register("/app/sw.js", { scope: "/app/" }).catch(() => undefined);
    // Assets loaded before the worker took control are handed over for the offline shell.
    navigator.serviceWorker.ready.then((reg) => {
      const urls = performance.getEntriesByType("resource")
        .map((e) => e.name)
        .filter((u) => new URL(u).pathname.startsWith("/app/_next/static/"));
      reg.active?.postMessage({ type: "precache", urls });
    }).catch(() => undefined);
  }, []);
  return null;
}
