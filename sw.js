/* 论文速刷：联网时总是取最新；断网时用上次缓存的页面和数据 */
const CACHE = "papers-v1";
const SHELL = ["./", "index.html", "assets/style.css", "assets/app.js", "assets/icons/icon.svg", "manifest.webmanifest"];
const KEEP = /\/(index\.html|assets\/|manifest\.webmanifest|data\/papers\.json|data\/digest\/)|\/$/;

self.addEventListener("install", (e) => {
  e.waitUntil(caches.open(CACHE).then((c) => c.addAll(SHELL)).then(() => self.skipWaiting()));
});
self.addEventListener("activate", (e) => {
  e.waitUntil(caches.keys().then((ks) => Promise.all(ks.filter((k) => k !== CACHE).map((k) => caches.delete(k))))
    .then(() => self.clients.claim()));
});
self.addEventListener("fetch", (e) => {
  const req = e.request;
  const url = new URL(req.url);
  if (req.method !== "GET" || url.origin !== location.origin) return;
  const key = url.origin + url.pathname; // 忽略 ?t= 这类防缓存参数
  e.respondWith(
    fetch(req).then((res) => {
      if (res.ok && KEEP.test(url.pathname)) {
        const copy = res.clone();
        caches.open(CACHE).then((c) => c.put(key, copy));
      }
      return res;
    }).catch(() => caches.match(key).then((r) => r || caches.match(req, { ignoreSearch: true })))
  );
});
