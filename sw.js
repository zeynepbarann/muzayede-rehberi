/* 16/22 service worker: makes the site installable and shows the last opened page when there is no connection.
   It never keeps the auction data: lists and prices always come fresh from the network. */
const CACHE = "shell-v2";
const SHELL = ["./", "manifest.webmanifest", "icons/icon-192.png?v=2", "icons/icon-512.png?v=2", "favicon.svg?v=2"];

self.addEventListener("install", e => {
  e.waitUntil(caches.open(CACHE).then(c => c.addAll(SHELL)).then(() => self.skipWaiting()));
});

self.addEventListener("activate", e => {
  e.waitUntil(caches.keys().then(keys => Promise.all(keys.filter(k => k !== CACHE).map(k => caches.delete(k)))).then(() => self.clients.claim()));
});

/* pages: network first, the saved copy only when offline */
self.addEventListener("fetch", e => {
  const r = e.request;
  if (r.method !== "GET" || r.mode !== "navigate") return;
  if (new URL(r.url).pathname.startsWith("/l/")) return;   // the auction page (l/) is its own page, never the shell
  e.respondWith(fetch(r).then(res => {
    const copy = res.clone();
    caches.open(CACHE).then(c => c.put("./", copy)).catch(() => {});
    return res;
  }).catch(() => caches.match("./")));
});
