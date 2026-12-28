// Shows push alerts for the owner. It does not store pages or data on the device.
self.addEventListener("install", () => self.skipWaiting());
self.addEventListener("activate", (e) => e.waitUntil(self.clients.claim()));
self.addEventListener("push", (e) => {
  let d = {};
  try { d = e.data.json(); } catch { /* shown as a general alert below */ }
  e.waitUntil(self.registration.showNotification(d.title || "New document issued", {
    body: d.body || "Open the app to see it.", tag: d.tag, icon: "/static/icon-192.png", data: { url: d.url || "/" },
  }));
});
self.addEventListener("notificationclick", (e) => {
  e.notification.close();
  const url = new URL(e.notification.data.url, self.location.origin);
  if (url.origin !== self.location.origin) return;
  e.waitUntil(self.clients.matchAll({ type: "window", includeUncontrolled: true }).then(async (open) => {
    if (open.length) { await open[0].focus(); return open[0].navigate(url.href); }
    return self.clients.openWindow(url.href);
  }));
});
