// ARIA Minimal PWA Service Worker — network-first shell cache, never buffers /api/* or one-scan /pair links
const SHELL_CACHE = "aria-shell-v6";
const SHELL_URLS = [
  "/",
  "/index.html",
  "/style.css",
  "/atelier.css",
  "/app.js",
  "/atelier.js",
  "/manifest.webmanifest",
  "/icons/icon-192.png",
  "/icons/icon-512.png",
  "/aria_logo.svg",
  "/canvas/markdown.js",
  "/canvas/charts.js",
  "/canvas/diagrams.js",
  "/canvas/widgets.js",
  "/canvas/index.js",
  "/vendor/marked.min.js",
  "/vendor/katex/katex.min.css",
  "/vendor/katex/katex.min.js",
  "/vendor/katex/fonts/KaTeX_AMS-Regular.woff2",
  "/vendor/katex/fonts/KaTeX_Caligraphic-Bold.woff2",
  "/vendor/katex/fonts/KaTeX_Caligraphic-Regular.woff2",
  "/vendor/katex/fonts/KaTeX_Fraktur-Bold.woff2",
  "/vendor/katex/fonts/KaTeX_Fraktur-Regular.woff2",
  "/vendor/katex/fonts/KaTeX_Main-Bold.woff2",
  "/vendor/katex/fonts/KaTeX_Main-BoldItalic.woff2",
  "/vendor/katex/fonts/KaTeX_Main-Italic.woff2",
  "/vendor/katex/fonts/KaTeX_Main-Regular.woff2",
  "/vendor/katex/fonts/KaTeX_Math-BoldItalic.woff2",
  "/vendor/katex/fonts/KaTeX_Math-Italic.woff2",
  "/vendor/katex/fonts/KaTeX_SansSerif-Bold.woff2",
  "/vendor/katex/fonts/KaTeX_SansSerif-Italic.woff2",
  "/vendor/katex/fonts/KaTeX_SansSerif-Regular.woff2",
  "/vendor/katex/fonts/KaTeX_Script-Regular.woff2",
  "/vendor/katex/fonts/KaTeX_Size1-Regular.woff2",
  "/vendor/katex/fonts/KaTeX_Size2-Regular.woff2",
  "/vendor/katex/fonts/KaTeX_Size3-Regular.woff2",
  "/vendor/katex/fonts/KaTeX_Size4-Regular.woff2",
  "/vendor/katex/fonts/KaTeX_Typewriter-Regular.woff2",
  "/vendor/prism/prism-bash.min.js",
  "/vendor/prism/prism-c.min.js",
  "/vendor/prism/prism-clike.min.js",
  "/vendor/prism/prism-core.min.js",
  "/vendor/prism/prism-cpp.min.js",
  "/vendor/prism/prism-java.min.js",
  "/vendor/prism/prism-javascript.min.js",
  "/vendor/prism/prism-json.min.js",
  "/vendor/prism/prism-python.min.js",
  "/vendor/prism/prism-sql.min.js",
  "/vendor/prism/prism-typescript.min.js",
];

self.addEventListener("install", (event) => {
  event.waitUntil(
    caches
      .open(SHELL_CACHE)
      .then((cache) => Promise.allSettled(SHELL_URLS.map((u) => cache.add(u))))
      .then(() => self.skipWaiting())
  );
});

self.addEventListener("activate", (event) => {
  event.waitUntil(
    caches
      .keys()
      .then((keys) => Promise.all(keys.filter((k) => k !== SHELL_CACHE).map((k) => caches.delete(k))))
      .then(() => self.clients.claim())
  );
});

self.addEventListener("fetch", (event) => {
  const req = event.request;
  if (req.method !== "GET") return;
  let url;
  try {
    url = new URL(req.url);
  } catch (_) {
    return;
  }
  if (url.origin !== self.location.origin) return;
  if (url.pathname.startsWith("/api/") || url.pathname === "/pair") return;
  event.respondWith(
    fetch(req)
      .then((res) => {
        if (res && res.ok && res.type === "basic") {
          const copy = res.clone();
          caches.open(SHELL_CACHE).then((cache) => cache.put(req, copy).catch(() => {})).catch(() => {});
        }
        return res;
      })
      .catch(async () => {
        const hit = await caches.match(req);
        if (hit) return hit;
        if (req.mode === "navigate") {
          const fallback = (await caches.match("/index.html")) || (await caches.match("/"));
          if (fallback) return fallback;
        }
        return new Response("Offline — reconnect to your ARIA host.", {
          status: 503,
          headers: { "Content-Type": "text/plain; charset=utf-8" },
        });
      })
  );
});
