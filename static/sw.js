/* CollegeConnect A&P Study — static-only service worker.
   Never caches HTML pages with user/session state or authenticated routes. */
const CACHE_NAME = "ap-study-static-v1";
const OFFLINE_URL = "/offline";
const PRECACHE_URLS = [
  "/static/css/app.css",
  "/static/icons/icon-192.png",
  "/static/icons/icon-512.png",
  "/static/icons/icon.svg",
  "/static/icons/apple-touch-icon.png",
  "/manifest.webmanifest",
  "/offline",
];

const NEVER_CACHE_PREFIXES = [
  "/admin",
  "/api",
  "/access",
  "/logout",
  "/stats",
  "/progress",
  "/review",
  "/quiz",
  "/exam",
  "/share",
];

function pathOf(requestUrl) {
  try {
    return new URL(requestUrl, self.location.origin).pathname;
  } catch (err) {
    return "";
  }
}

function isNeverCachePath(pathname) {
  return NEVER_CACHE_PREFIXES.some(function (prefix) {
    return pathname === prefix || pathname.indexOf(prefix + "/") === 0;
  });
}

function isStaticAsset(pathname) {
  return (
    pathname === "/manifest.webmanifest" ||
    pathname === "/offline" ||
    pathname.indexOf("/static/css/") === 0 ||
    pathname.indexOf("/static/icons/") === 0 ||
    pathname.indexOf("/static/js/") === 0
  );
}

self.addEventListener("install", function (event) {
  event.waitUntil(
    caches.open(CACHE_NAME).then(function (cache) {
      return cache.addAll(PRECACHE_URLS);
    }).then(function () {
      return self.skipWaiting();
    })
  );
});

self.addEventListener("activate", function (event) {
  event.waitUntil(
    caches.keys().then(function (keys) {
      return Promise.all(
        keys.filter(function (key) {
          return key !== CACHE_NAME;
        }).map(function (key) {
          return caches.delete(key);
        })
      );
    }).then(function () {
      return self.clients.claim();
    })
  );
});

self.addEventListener("fetch", function (event) {
  var request = event.request;
  if (request.method !== "GET") {
    return;
  }

  var url = new URL(request.url);
  if (url.origin !== self.location.origin) {
    return;
  }

  var pathname = url.pathname;
  var isNavigate = request.mode === "navigate" || request.destination === "document";

  if (isNeverCachePath(pathname) || !isStaticAsset(pathname)) {
    if (isNavigate) {
      event.respondWith(
        fetch(request).catch(function () {
          return caches.match(OFFLINE_URL);
        })
      );
    }
    return;
  }

  event.respondWith(
    caches.match(request).then(function (cached) {
      if (cached) {
        return cached;
      }
      return fetch(request).then(function (response) {
        var cacheControl = (response && response.headers && response.headers.get("Cache-Control")) || "";
        if (
          response &&
          response.ok &&
          response.status === 200 &&
          !response.redirected &&
          !response.headers.has("Set-Cookie") &&
          !/no-store/i.test(cacheControl) &&
          response.type === "basic"
        ) {
          var copy = response.clone();
          caches.open(CACHE_NAME).then(function (cache) {
            cache.put(request, copy);
          });
        }
        return response;
      }).catch(function () {
        if (isNavigate) {
          return caches.match(OFFLINE_URL);
        }
        return caches.match(request);
      });
    })
  );
});
