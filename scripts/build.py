"""Builds www/index.html (the installable app) from src/app.html, the single source of truth.
The same src/app.html is published as the Claude artifact."""
import os, re, hashlib, json
ROOT = os.path.join(os.path.dirname(__file__), "..")
src = open(os.path.join(ROOT, "src/app.html"), encoding="utf-8").read()
version = hashlib.sha1(src.encode()).hexdigest()[:10]
head = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,minimum-scale=1,maximum-scale=1,user-scalable=no,viewport-fit=cover">
<meta name="description" content="KeepWise shows what you can spend today and what you will keep by month end. Bills, subscriptions, splits, trips and loans in one calm app. Free, and your budget stays on your phone.">
<link rel="canonical" href="https://mykeepwise.com/">
<meta property="og:type" content="website">
<meta property="og:site_name" content="KeepWise">
<meta property="og:url" content="https://mykeepwise.com/">
<meta property="og:title" content="KeepWise: see what you keep at month end">
<meta property="og:description" content="Find subscriptions you forgot, split bills with friends, and keep more each month. Free, and your data stays on your phone.">
<meta property="og:image" content="https://mykeepwise.com/icons/og.png">
<meta property="og:image:width" content="1200">
<meta property="og:image:height" content="630">
<meta property="og:image:alt" content="KeepWise owl logo with the words: See what you keep at month end.">
<meta name="twitter:card" content="summary_large_image">
<meta name="twitter:title" content="KeepWise: see what you keep at month end">
<meta name="twitter:description" content="Find subscriptions you forgot, split bills with friends, and keep more each month. Free.">
<meta name="twitter:image" content="https://mykeepwise.com/icons/og.png">
<link rel="manifest" href="manifest.webmanifest">
<link rel="icon" href="icons/favicon-64.png">
<link rel="apple-touch-icon" href="icons/apple-touch-icon.png">
<meta name="apple-mobile-web-app-capable" content="yes">
<meta name="mobile-web-app-capable" content="yes">
<meta name="apple-mobile-web-app-status-bar-style" content="default">
<meta name="apple-mobile-web-app-title" content="KeepWise">
<style>:root{color-scheme:light}body{margin:0}img{max-width:100%}[hidden]{display:none!important}</style>
</head>
<body>
"""
sw = """
<script>
// Offline support for the installed web app (skipped inside the Capacitor app, which ships its files).
if ("serviceWorker" in navigator && location.protocol === "https:" && !window.Capacitor) {
  // An installed app on the Home Screen can stay open for days: it checks for a new version whenever it comes back
  // to the front, and reloads once when one is ready, so it never keeps showing an old build.
  const hadSW = !!navigator.serviceWorker.controller; let reloaded = false;
  navigator.serviceWorker.addEventListener("controllerchange", () => {
    if (!hadSW || reloaded) return; reloaded = true;
    const typing = document.activeElement && /INPUT|TEXTAREA|SELECT/.test(document.activeElement.tagName);
    if (typing) document.addEventListener("visibilitychange", () => { if (document.visibilityState === "visible") location.reload(); }, {once: true}); else location.reload();
  });
  window.addEventListener("load", () => navigator.serviceWorker.register("sw.js").then(reg => {
    document.addEventListener("visibilitychange", () => { if (document.visibilityState === "visible") reg.update().catch(() => {}); });
  }).catch(() => {}));
}
</script>
</body>
</html>
"""
os.makedirs(os.path.join(ROOT, "www"), exist_ok=True)
open(os.path.join(ROOT, "www/index.html"), "w", encoding="utf-8").write(head + src + sw)
manifest = {
  "name": "KeepWise", "short_name": "KeepWise", "description": "What you keep at month end.",
  "start_url": "./", "scope": "./", "display": "standalone", "orientation": "portrait",
  "background_color": "#f2faf6", "theme_color": "#f2faf6",
  "shortcuts": [{"name": "Ask KeepWise", "short_name": "Ask", "description": "Open KeepWise ready to ask or log spending.", "url": "./?ask", "icons": [{"src": "icons/icon-192.png", "sizes": "192x192", "type": "image/png"}]}],
  "icons": [
    {"src": "icons/icon-192.png", "sizes": "192x192", "type": "image/png"},
    {"src": "icons/icon-512.png", "sizes": "512x512", "type": "image/png"},
    {"src": "icons/maskable-512.png", "sizes": "512x512", "type": "image/png", "purpose": "maskable"}
  ]
}
json.dump(manifest, open(os.path.join(ROOT, "www/manifest.webmanifest"), "w"), indent=2)
open(os.path.join(ROOT, "www/sw.js"), "w").write(f"""// KeepWise service worker, build {version}
const CACHE = "keepwise-{version}";
const SHELL = ["./", "index.html", "manifest.webmanifest", "icons/icon-192.png", "icons/icon-512.png", "icons/apple-touch-icon.png"];
self.addEventListener("install", e => {{ e.waitUntil(caches.open(CACHE).then(c => c.addAll(SHELL)).then(() => self.skipWaiting())); }});
self.addEventListener("activate", e => {{ e.waitUntil(caches.keys().then(ks => Promise.all(ks.filter(k => k !== CACHE).map(k => caches.delete(k)))).then(() => self.clients.claim())); }});
// A nudge from KeepWise: the message carries only a title and a line of text, never anything about money.
self.addEventListener("push", e => {{
  let d = {{}}; try {{ const j = e.data ? e.data.json() : {{}}; d = j.data || j.notification || j; }} catch (x) {{}}
  e.waitUntil(self.registration.showNotification(d.title || "KeepWise", {{body: d.body || "", icon: "icons/icon-192.png", badge: "icons/icon-192.png", tag: d.tag || "keepwise", data: {{url: d.url || "./"}}}}));
}});
self.addEventListener("notificationclick", e => {{
  e.notification.close(); const to = new URL((e.notification.data && e.notification.data.url) || "./", self.location.href).href;
  e.waitUntil(clients.matchAll({{type: "window", includeUncontrolled: true}}).then(ws => {{ for (const w of ws) if ("focus" in w) {{ w.navigate(to).catch(() => {{}}); return w.focus(); }} return clients.openWindow(to); }}));
}});
self.addEventListener("fetch", e => {{
  const req = e.request; if (req.method !== "GET") return;
  const url = new URL(req.url);
  if (req.mode === "navigate") {{  // newest app when online, cached copy offline
    // Only the app page itself is saved as the offline copy, and only a good response: never an error page or another page.
    const isApp = /\/(index\.html)?$/.test(url.pathname);
    e.respondWith(fetch(req).then(r => {{
      if (isApp && r.ok) {{ const copy = r.clone(); caches.open(CACHE).then(c => c.put("index.html", copy)); return r; }}
      if (isApp && r.status >= 500) return caches.match("index.html").then(hit => hit || r);  // host hiccup: show the saved app
      return r;
    }}).catch(() => isApp ? caches.match("index.html") : caches.match(req).then(hit => hit || caches.match("index.html"))));
    return;
  }}
  if (url.origin === location.origin || url.host.endsWith("gstatic.com") || url.host.endsWith("googleapis.com")) {{
    e.respondWith(caches.match(req).then(hit => hit || fetch(req).then(r => {{ if (r.ok) {{ const copy = r.clone(); caches.open(CACHE).then(c => c.put(req, copy)); }} return r; }})));
  }}
}});
""")
import shutil
for f in ("privacy.html", "terms.html", "refund.html", "delete.html", "legal.css"):
    shutil.copy(os.path.join(ROOT, "src/legal", f), os.path.join(ROOT, "www", f))
# The pricing page answers at /pricing, /pricing.html and /pricing/ (it uses absolute links, so it works from any of them)
shutil.copy(os.path.join(ROOT, "src/legal", "pricing.html"), os.path.join(ROOT, "www", "pricing.html"))
os.makedirs(os.path.join(ROOT, "www", "pricing"), exist_ok=True)
shutil.copy(os.path.join(ROOT, "src/legal", "pricing.html"), os.path.join(ROOT, "www", "pricing", "index.html"))
shutil.copy(os.path.join(ROOT, "src/admin/admin.html"), os.path.join(ROOT, "www/admin.html"))
for f in ("404.html", "robots.txt", "sitemap.xml"):   # a friendly page for old links, and a map so search engines find the real pages
    shutil.copy(os.path.join(ROOT, "src/site", f), os.path.join(ROOT, "www", f))
os.makedirs(os.path.join(ROOT, "www/admin"), exist_ok=True)
shutil.copy(os.path.join(ROOT, "src/admin/redirect.html"), os.path.join(ROOT, "www/admin/index.html"))
print("built www/ (version", version + ")")

# Each site address (/features, /signin, ...) gets its own copy of the page, so opening or refreshing it works on
# GitHub Pages and answers 200. <base href="/"> keeps icons, styles and scripts loading from the root.
_page = open(os.path.join(ROOT, "www", "index.html"), encoding="utf-8").read()
_based = _page.replace("<head>", '<head>\n<base href="/">', 1)
for _p in ("features", "how-it-works", "android", "plus", "signin", "start", "app", "business"):
    os.makedirs(os.path.join(ROOT, "www", _p), exist_ok=True)
    open(os.path.join(ROOT, "www", _p, "index.html"), "w", encoding="utf-8").write(_based)
# The Android app gets only what it uses: the app page, its icons and the legal pages. Not the website's extra
# addresses (each a full copy of the page), its pictures or the admin page, which kept the download 4 MB bigger.
_app = os.path.join(ROOT, "www-app"); shutil.rmtree(_app, ignore_errors=True); os.makedirs(os.path.join(_app, "icons"))
for f in ("index.html", "manifest.webmanifest", "privacy.html", "terms.html", "refund.html", "delete.html", "legal.css"):
    if os.path.exists(os.path.join(ROOT, "www", f)): shutil.copy(os.path.join(ROOT, "www", f), os.path.join(_app, f))
for f in ("icon-192.png", "favicon-64.png", "apple-touch-icon.png"):
    shutil.copy(os.path.join(ROOT, "www", "icons", f), os.path.join(_app, "icons", f))
