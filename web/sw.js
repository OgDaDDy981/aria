// ARIA Minimal PWA Service Worker — caches only static shell, never buffers /api/* or one-scan /pair links
const SHELL_CACHE = "aria-shell-v4";
const SHELL_URLS = ["/manifest.webmanifest", "/icons/icon-192.png", "/icons/icon-512.png", "/aria_logo.svg"];

self.addEventListener("install", (event) => {
  event.waitUntil(
    caches.open(SHELL_CACHE).then((cache) => cache.addAll(SHELL_URLS).catch(() => {})).then(() => self.skipWaiting())
  );
});

self.addEventListener("activate", (event) => {
  event.waitUntil(self.clients.claim());
});

self.addEventListener("fetch", (event) => {
  const url = new URL(event.request.url);
  if (url.pathname.startsWith("/api/") || url.pathname === "/pair") return;
  event.respondWith(
    fetch(event.request).catch(() => caches.match(event.request))
  );
});
