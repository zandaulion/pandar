'use strict';
importScripts('/sw-update.js');
const CACHE = 'price-watch-shell-__BUILD_VERSION__';
const SHELL = ['/', '/index.html', '/style.css', '/theme.js', '/fonts/inter-latin.woff2', '/fonts/inter-latin-ext.woff2', '/app.js', '/categories.js', '/buy.js', '/pwa-update.js', '/sw-update.js', '/manifest.webmanifest', '/icons/192.png', '/icons/512.png', '/icons/180.png'];
self.addEventListener('install', event => {
  event.waitUntil(caches.open(CACHE).then(cache => cache.addAll(SHELL)).then(() => self.skipWaiting()));
});
self.addEventListener('activate', event => {
  event.waitUntil(caches.keys().then(keys => Promise.all(keys.filter(k => k.startsWith('price-watch-shell-') && k !== CACHE).map(k => caches.delete(k)))).then(() => self.clients.claim()).then(() => announceUpdate()));
});
self.addEventListener('fetch', event => {
  const url = new URL(event.request.url);
  if (event.request.method !== 'GET' || url.origin !== self.location.origin || url.pathname.startsWith('/api/')) return;
  if (!SHELL.includes(url.pathname)) return;
  event.respondWith(fetch(event.request).then(response => {
    if (response.ok) { const copy = response.clone(); event.waitUntil(caches.open(CACHE).then(cache => cache.put(event.request, copy))); }
    return response;
  }).catch(() => caches.match(event.request).then(response => response || caches.match('/'))));
});
