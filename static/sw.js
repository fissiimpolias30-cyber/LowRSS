"use strict";

(function () {
  var version = "";
  try {
    version = new URL(self.location.href).searchParams.get("v") || "";
  } catch (error) {
    version = "";
  }
  var suffix = version ? "?v=" + encodeURIComponent(version) : "";
  var CACHE_NAME = "lowrss-shell" + (version ? "-" + version : "-v1");
  var SHELL_URLS = [
    "/",
    "/static/style.css" + suffix,
    "/static/app.js" + suffix,
    "/static/favicon.svg" + suffix,
    "/manifest.webmanifest",
  ];

  self.addEventListener("install", function (event) {
    event.waitUntil(
      caches
        .open(CACHE_NAME)
        .then(function (cache) {
          return cache.addAll(SHELL_URLS);
        })
        .then(function () {
          return self.skipWaiting();
        })
    );
  });

  self.addEventListener("activate", function (event) {
    event.waitUntil(
      caches
        .keys()
        .then(function (keys) {
          return Promise.all(
            keys
              .filter(function (key) {
                return key !== CACHE_NAME;
              })
              .map(function (key) {
                return caches.delete(key);
              })
          );
        })
        .then(function () {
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

    // API и страницы статей всегда берутся из сети без кэширования,
    // чтобы не показывать устаревшие данные.
    if (
      url.pathname.indexOf("/api/") === 0 ||
      url.pathname.indexOf("/article/") === 0
    ) {
      event.respondWith(fetch(request));
      return;
    }

    // Навигация: сеть в приоритете, при офлайне отдаём сохранённую оболочку.
    if (request.mode === "navigate") {
      event.respondWith(
        fetch(request)
          .then(function (response) {
            if (response && response.ok && url.pathname === "/") {
              var copy = response.clone();
              caches.open(CACHE_NAME).then(function (cache) {
                cache.put("/", copy);
              });
            }
            return response;
          })
          .catch(function () {
            return caches
              .match("/", { ignoreSearch: true })
              .then(function (cached) {
                return (
                  cached ||
                  new Response("LowRSS офлайн", {
                    status: 503,
                    headers: { "Content-Type": "text/plain; charset=utf-8" },
                  })
                );
              });
          })
      );
      return;
    }

    // Статика и манифест: кэш в приоритете, при промахе — сеть и обновление кэша.
    if (
      url.pathname.indexOf("/static/") === 0 ||
      url.pathname === "/manifest.webmanifest"
    ) {
      event.respondWith(
        caches.match(request).then(function (cached) {
          if (cached) {
            return cached;
          }
          return fetch(request)
            .then(function (response) {
              if (
                response &&
                response.ok &&
                response.type === "basic"
              ) {
                var copy = response.clone();
                caches.open(CACHE_NAME).then(function (cache) {
                  cache.put(request, copy);
                });
              }
              return response;
            })
            .catch(function () {
              return new Response("", {
                status: 503,
                statusText: "Offline",
              });
            });
        })
      );
    }
  });
})();
