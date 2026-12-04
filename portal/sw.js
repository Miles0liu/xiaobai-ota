/* Xiaobai Family iOS OTA — Service Worker
 *
 * Security & freshness contract:
 * - NEVER cache /api/*, /ota/*, /healthz, non-GET requests, or URLs with query strings.
 * - Use network-first for static shell assets so UI updates appear immediately.
 */

const CACHE_NAME = "xb-ota-shell-v1";
const STATIC_ASSETS = [
  "/assets/styles.css",
  "/assets/qrcode.js",
  "/assets/app.js",
  "/assets/icon-192.png",
  "/assets/icon-512.png",
  "/favicon.svg",
  "/manifest.webmanifest",
];

self.addEventListener("install", (event) => {
  event.waitUntil(
    caches
      .open(CACHE_NAME)
      .then((cache) => cache.addAll(STATIC_ASSETS))
      .then(() => self.skipWaiting())
      .catch(() => self.skipWaiting())
  );
});

self.addEventListener("activate", (event) => {
  event.waitUntil(
    caches
      .keys()
      .then((keys) =>
        Promise.all(
          keys.filter((key) => key !== CACHE_NAME).map((key) => caches.delete(key))
        )
      )
      .then(() => self.clients.claim())
  );
});

function isCacheableStaticPath(pathname) {
  if (pathname === "/" || pathname === "/index.html") {
    return true;
  }
  return STATIC_ASSETS.includes(pathname);
}

self.addEventListener("fetch", (event) => {
  const { request } = event;

  if (request.method !== "GET") {
    return;
  }

  let url;
  try {
    url = new URL(request.url);
  } catch (_err) {
    return;
  }

  if (url.origin !== self.location.origin) {
    return;
  }

  // Strictly network-only for all API, OTA manifest/IPA/icon, and health paths.
  if (
    url.pathname.startsWith("/api/") ||
    url.pathname.startsWith("/ota/") ||
    url.pathname === "/healthz" ||
    url.pathname === "/robots.txt"
  ) {
    return;
  }

  // Never intercept or cache URLs with query params (e.g. ?magic=...).
  if (url.search && url.search.length > 0) {
    return;
  }

  if (!isCacheableStaticPath(url.pathname)) {
    return;
  }

  // Network-first strategy: always show latest version when online; fall back to cache offline.
  event.respondWith(
    fetch(request, { cache: "no-cache" })
      .then((response) => {
        if (response && response.ok && response.type === "basic") {
          const clone = response.clone();
          caches.open(CACHE_NAME).then((cache) => cache.put(request, clone)).catch(() => {});
        }
        return response;
      })
      .catch(() => caches.match(request))
  );
});
