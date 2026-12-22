// Minimal offline support (§9): app shell cache-first, never caches API data
// (the agenda snapshot lives in localStorage and is cleared on logout).
const CACHE = "worker-app-v2";
const SHELL = ["/app/", "/app/manifest.webmanifest", "/app/icon.svg"];

self.addEventListener("install", (event) => {
  event.waitUntil(caches.open(CACHE).then((c) => c.addAll(SHELL)).then(() => self.skipWaiting()));
});

self.addEventListener("activate", (event) => {
  event.waitUntil(
    caches.keys().then((keys) => Promise.all(keys.filter((k) => k !== CACHE).map((k) => caches.delete(k))))
      .then(() => self.clients.claim()),
  );
});

self.addEventListener("message", (event) => {
  const urls = (event.data && event.data.type === "precache" && event.data.urls) || [];
  const safe = urls.filter((u) => new URL(u).origin === self.location.origin && new URL(u).pathname.startsWith("/app/_next/static/"));
  event.waitUntil(caches.open(CACHE).then((c) => c.addAll(safe)).catch(() => undefined));
});

self.addEventListener("fetch", (event) => {
  const url = new URL(event.request.url);
  if (event.request.method !== "GET" || url.origin !== self.location.origin || !url.pathname.startsWith("/app/")) return;
  if (event.request.mode === "navigate") {
    event.respondWith(fetch(event.request).catch(() => caches.match("/app/", { ignoreSearch: true })));
    return;
  }
  event.respondWith(
    caches.match(event.request).then((hit) => hit || fetch(event.request).then((res) => {
      if (res.ok && url.pathname.startsWith("/app/_next/static/")) {
        const copy = res.clone();
        caches.open(CACHE).then((c) => c.put(event.request, copy));
      }
      return res;
    })),
  );
});
