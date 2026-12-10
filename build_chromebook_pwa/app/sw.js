// Fuse Tools service worker: caches the whole app so it works fully offline.
// precache.json (written by fetch_vendor.mjs / the GitHub build) lists every file.
const VERSION = "dev";   // set by build_app.py (version.txt + a code for the tool files)
self.addEventListener("install", e => {
  e.waitUntil((async () => {
    const c = await caches.open(VERSION);
    let list = ["./", "./index.html"];
    try { list = await (await fetch("precache.json", { cache: "no-store" })).json(); } catch (x) {}
    await Promise.all(list.map(u => c.add(new Request(u, { cache: "reload" }))));  // always fetch fresh, never the browser HTTP cache
    self.skipWaiting();
  })());
});
self.addEventListener("activate", e => {
  e.waitUntil(caches.keys().then(ks => Promise.all(ks.filter(k => k !== VERSION).map(k => caches.delete(k)))).then(() => self.clients.claim()));
});
self.addEventListener("fetch", e => {
  if (e.request.method !== "GET") return;
  e.respondWith(caches.match(e.request, { ignoreSearch: true }).then(r => r || fetch(e.request)));
});
