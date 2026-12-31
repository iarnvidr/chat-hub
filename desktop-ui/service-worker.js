// The library is private. Never replay a navigation after sign-out, or save
// an SSO redirect, a transcript or a prompt in browser storage.
self.addEventListener('install', event => event.waitUntil(self.skipWaiting()));
self.addEventListener('activate', event => {
  event.waitUntil(caches.delete('chat-hub-shell-v1').then(() => self.clients.claim()));
});

const offline = `<!doctype html>
<html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Chat Hub · Offline</title>
<style>
body{margin:0;min-height:100dvh;display:grid;place-items:center;background:#111318;color:#edf0f3;font:16px/1.5 system-ui}
main{padding:24px;max-width:22rem}h1{font-size:1.55rem}p{color:#c3ccd4}a{display:inline-block;background:#74d4dd;color:#10202a;padding:12px 20px;border-radius:8px;text-decoration:none;font-weight:600}
</style>
<main><strong>Chat Hub</strong><h1>Can’t reach your library</h1>
<p>Check your connection to the server and try again. Your chats stay on the server.</p>
<a href="./">Try again</a></main></html>`;

self.addEventListener('fetch', event => {
  const request = event.request;
  if (request.method !== 'GET' || request.mode !== 'navigate') return;
  const url = new URL(request.url);
  if (url.origin !== self.location.origin || !['/', '/index.html'].includes(url.pathname)) return;
  event.respondWith(fetch(request).catch(() => new Response(offline, {
    status: 503,
    headers: {'Content-Type': 'text/html; charset=utf-8', 'Cache-Control': 'no-store'},
  })));
});
