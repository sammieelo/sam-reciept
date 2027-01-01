import { scan } from "./scan.js";

// ---------------------------------------------------------------- helpers
const $ = (sel, root = document) => root.querySelector(sel);
const $$ = (sel, root = document) => [...root.querySelectorAll(sel)];
const view = $("#view"), bar = $("#bar"), dialog = $("#dialog");
const escapes = { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" };

class Html { constructor(s) { this.s = s; } toString() { return this.s; } }
const put = (v) => Array.isArray(v) ? v.map(put).join("") : v instanceof Html ? v.s
  : v === null || v === undefined || v === false ? "" : String(v).replace(/[&<>"']/g, (c) => escapes[c]);
// Every value placed in a template is escaped unless it is itself an html`` template.
const html = (parts, ...values) => new Html(parts.reduce((out, p, i) => out + put(values[i - 1]) + p));
const render = (el, content) => { el.innerHTML = put(content); return el; };

let zone = "Africa/Lagos", me = null, business = {}, stream = null, alerts = { unread: 0, items: [] }, leaving = null;

class ApiError extends Error { constructor(message, status) { super(message); this.status = status; } }

async function api(path, body, raw) {
  let res;
  try {
    res = await fetch("/api/" + path, body === undefined ? {} : {
      method: "POST", headers: { "content-type": "application/json", "x-desk": "1" }, body: JSON.stringify(body),
    });
  } catch {
    throw new ApiError("No connection to the server. Check your internet and try again.", 0);
  }
  if (res.ok && raw) return res.blob();
  const data = await res.json().catch(() => ({}));
  if (res.status === 401 && me) {
    signedOut();
    throw new ApiError("You have been signed out. Sign in again to continue.", 401);
  }
  if (!res.ok) throw new ApiError(data.error || "Something went wrong. Try again.", res.status);
  return data;
}

function toast(text, title, href) {
  const el = document.createElement(href ? "a" : "div");
  el.className = "toast";
  if (href) el.href = href;
  render(el, html`${title && html`<b>${title}</b>`}${text}`);
  $("#toasts").append(el);
  while ($("#toasts").children.length > 3) $("#toasts").firstElementChild.remove();
  setTimeout(() => el.remove(), href ? 8000 : 4000);
}

// Runs a form's work with its button disabled and any error shown inside the form.
function onSubmit(form, work) {
  form.addEventListener("submit", async (e) => {
    e.preventDefault();
    const button = e.submitter || $("button.primary", form);
    $(".error", form)?.remove();
    if (button) button.disabled = true;
    try { await work(Object.fromEntries(new FormData(form)), button); }
    catch (err) { showError(form, err); }
    finally { if (button) button.disabled = false; }
  });
}
function showError(form, err) {
  $(".error", form)?.remove();
  const p = document.createElement("p");
  p.className = "error"; p.setAttribute("role", "alert"); p.textContent = err.message;
  const main = $("button.primary, button.solid", form), anchor = main?.closest(".actions") || main;
  anchor ? anchor.before(p) : form.append(p);
  p.scrollIntoView({ block: "nearest" });
}

function openDialog(content, wide) {
  dialog.className = wide ? "wide" : "";
  render(dialog, content);
  if (!dialog.open) dialog.showModal();
  $$("[data-close]", dialog).forEach((b) => b.addEventListener("click", () => dialog.close()));
  return dialog;
}
function showPdf(blob) {
  const url = URL.createObjectURL(blob);
  if (matchMedia("(max-width: 860px)").matches) {
    openDialog(html`<h2>Preview ready</h2><p>Your phone opens PDFs in its own viewer.</p>
      <div class="actions stack"><a class="button primary" href="${url}" target="_blank">Open preview</a><button data-close>Close</button></div>`);
  } else {
    openDialog(html`<iframe src="${url}#toolbar=0&navpanes=0" title="PDF preview"></iframe><div class="actions"><button data-close>Close preview</button></div>`, true);
  }
  dialog.addEventListener("close", () => setTimeout(() => URL.revokeObjectURL(url), 60000), { once: true });
}
const copy = async (text, done) => {
  try { await navigator.clipboard.writeText(text); toast(done); }
  catch { openDialog(html`<h2>Copy this</h2><p class="code" style="font-size:15px;overflow-wrap:anywhere">${text}</p><div class="actions stack"><button data-close>Close</button></div>`); }
};
const newId = () => [...crypto.getRandomValues(new Uint8Array(16))].map((b) => b.toString(16).padStart(2, "0")).join("");
const when = (iso) => iso ? new Date(iso).toLocaleString("en-GB", { dateStyle: "medium", timeStyle: "short", timeZone: zone }) + (zone === "Africa/Lagos" ? " WAT" : "") : "Never";
const stateTag = (s) => html`<span class="state ${s}">${s[0].toUpperCase() + s.slice(1)}</span>`;
const typeName = { invoice: "Invoice", receipt: "Receipt", credit_note: "Credit note" };

// ---------------------------------------------------------------- sign-in and setup
function signedOut() {
  me = null; stream?.close(); stream = null; leaving = null;
  if (dialog.open) dialog.close();
  render(bar, ""); render($("#tabs"), ""); $(".panel")?.remove();
  showLogin();
}

function showLogin() {
  view.className = "narrow";
  render(view, html`<section class="card pad">
    ${business.logo && html`<img src="/logo/${business.logo}" alt="" style="max-height:60px;max-width:180px;margin-bottom:22px">`}
    <h1>Sign in to ${business.name || "your account"}</h1>
    <form class="stack">
      <label>Login code <input name="code" autocomplete="username" autocapitalize="characters" spellcheck="false" placeholder="XXXX-XXXX" required></label>
      <label>PIN or passcode, if you have one <input name="pin" type="password" autocomplete="current-password"></label>
      <label class="check"><input type="checkbox" id="showpin"> Show what I type</label>
      <button class="primary">Sign in</button>
      <p class="soft">Staff: if you lost your code, ask the owner for a new one. Owner: double-click owner-login in the receipt-desk folder.</p>
    </form></section>`);
  $("input", view).focus();
  $("#showpin").onchange = (e) => { $("[name=pin]", view).type = e.target.checked ? "text" : "password"; };
  onSubmit($("form", view), async (data) => {
    me = (await api("login", data)).user;
    if (location.hash.startsWith("#/setup")) location.hash = "";
    startApp();
  });
}

function showSetup(info) {
  view.className = "narrow";
  const d = info.defaults;
  render(view, html`<section class="card pad"><h1>Set up ${d.business_name || "your business"}</h1>
    <form class="stack">
      <label>Setup key, shown where the server is running <input name="key" value="${location.hash.split("/")[2] || ""}" autocomplete="off" required></label>
      <label>Business name <input name="business_name" maxlength="80" value="${d.business_name}" required></label>
      <label>Phone <input name="phone" type="tel" maxlength="40" value="${d.phone}"></label>
      <label>Address <textarea name="address" rows="2" maxlength="250">${d.address}</textarea></label>
      <label>Your name <input name="owner_name" maxlength="60" required></label>
      <label>Your email, for alerts <input name="owner_email" type="email"></label>
      <label>Tax rate, %. Leave at 0 if you do not charge VAT <input name="tax_rate" inputmode="decimal" value="0"></label>
      <label>Owner passcode, 8 or more characters <input name="passcode" type="password" minlength="8" autocomplete="new-password" required></label>
      <button class="primary">Finish setup</button>
    </form></section>`);
  onSubmit($("form", view), async (data) => {
    const { login_code } = await api("setup", data);
    showCode("Your owner login code", login_code, "Use this code with your passcode to sign in.", async () => {
      const s = await api("session");
      me = s.user; business = s.business; zone = s.timezone; location.hash = "#/settings"; startApp();
    });
  });
}

function showCode(title, code, note, after) {
  openDialog(html`<h2>${title}</h2><p class="code">${code}</p>
    <p class="stack">${note} It is stored only in scrambled form, so it cannot be shown again. Write it down or send it privately now.</p>
    <div class="actions stack" style="display:flex"><button class="primary" data-close>I have saved it</button><button data-copy>Copy code</button></div>`);
  $("[data-copy]", dialog).onclick = () => copy(code, "Code copied");
  if (after) dialog.addEventListener("close", after, { once: true });
}

// ---------------------------------------------------------------- shell and routing
const pages = [
  ["overview", "Overview", overviewPage, true], ["issue", "Issue", issuePage], ["register", "Register", registerPage],
  ["devices", "Devices", devicesPage], ["stock", "Stock", stockPage], ["accounts", "Accounts", accountsPage, true], ["staff", "Staff", staffPage, true],
  ["audit", "Audit log", auditPage, true], ["settings", "Settings", settingsPage, true],
];
const paths = {
  overview: "M4 20V11M10 20V4M16 20v-6M21 20H3", issue: "M12 5v14M5 12h14", register: "M6 3h12v18l-3-2-3 2-3-2-3 2zM9 8h6M9 12h6",
  devices: "M8 2h8a1 1 0 0 1 1 1v18a1 1 0 0 1-1 1H8a1 1 0 0 1-1-1V3a1 1 0 0 1 1-1zM11 18.5h2", staff: "M9 11a3.5 3.5 0 1 0 0-7 3.5 3.5 0 0 0 0 7zM3 20c0-4 2.5-6 6-6s6 2 6 6M16 4.5a3.5 3.5 0 0 1 0 6.5M18 14.5c2 .8 3 2.7 3 5.5",
  audit: "M12 3l8 3v6c0 5-3.5 8-8 9-4.5-1-8-4-8-9V6zM9 12l2 2 4-4", settings: "M4 7h9M17 7h3M4 17h3M11 17h9M15 4.5v5M9 14.5v5",
  stock: "M3 8l9-5 9 5v9l-9 5-9-5zM3 8l9 5 9-5M12 13v9", accounts: "M3 9l9-5 9 5zM5 9v8M10 9v8M14 9v8M19 9v8M3 20h18", more: "M5 12h.01M12 12h.01M19 12h.01", bell: "M6 9a6 6 0 0 1 12 0c0 6 2 7 2 8H4c0-1 2-2 2-8M10 20.5a2.2 2.2 0 0 0 4 0",
};
const icon = (id) => html`<svg viewBox="0 0 24 24" aria-hidden="true"><path d="${paths[id]}"/></svg>`;

function startApp() {
  if (me.role === "owner") {
    loadAlerts();
    stream?.close();
    stream = new EventSource("/api/events");
    stream.addEventListener("alert", () => loadAlerts(true));
    stream.onopen = () => loadAlerts(true);
  }
  route();
}

function drawBar(current) {
  const allowed = pages.filter((p) => !p[3] || me.role === "owner");
  const link = ([id, name]) => html`<a href="#/${id}" ${id === current && html`aria-current="page"`}>${icon(id)}${name}</a>`;
  const badge = alerts.unread > 0 && html`<b>${alerts.unread > 99 ? "99+" : alerts.unread}</b>`;
  render(bar, html`<a class="brand" href="#/issue"><img class="${!business.logo && "mark"}" src="${business.logo ? "/logo/" + business.logo : "/static/icon-192.png"}" alt="">${business.name}</a>
    <nav aria-label="Main">${allowed.map(link)}</nav>
    <div class="who">${me.role === "owner" && html`<button id="bell" aria-label="Alerts, ${alerts.unread} unread">${icon("bell")}<span>Alerts</span>${badge}</button>`}
      <div>${me.name}<small>${me.issuer_code}</small></div><button id="out">Sign out</button></div>`);
  const main = me.role === "owner" ? allowed.filter((p) => ["overview", "issue", "register", "stock"].includes(p[0])) : allowed, rest = allowed.filter((p) => !main.includes(p));
  render($("#tabs"), html`${main.map(link)}<button id="more" ${rest.some((p) => p[0] === current) && html`aria-current="page"`}>${icon("more")}More</button>`);
  $("#out").onclick = signOut;
  $("#more").onclick = () => {
    openDialog(html`<h2>${me.name} (${me.issuer_code})</h2><div class="more">${rest.map(([id, name]) => html`<a class="button" href="#/${id}">${icon(id)}${name}</a>`)}
      <button id="out2">Sign out</button><button data-close>Close</button></div>`);
    $("#out2").onclick = signOut;
  };
  if ($("#bell")) $("#bell").onclick = togglePanel;
}
async function signOut() {
  await pushOff().catch(() => {}); // a signed-out device should stop receiving customer details
  await api("logout", {}).catch(() => {});
  if (me) signedOut();
}

async function route() {
  if (!me) return;
  const [, name = "", arg] = location.hash.split("/");
  $(".panel")?.remove();
  if (dialog.open) dialog.close();
  leaving = null; view.onclick = view.onchange = null;
  const page = name === "doc" ? ["register", "", documentPage] : pages.find((p) => p[0] === name && (!p[3] || me.role === "owner"));
  if (!page) { location.replace("#/" + (me.role === "owner" && !name ? "overview" : "issue")); return; }
  drawBar(page[0]);
  view.className = "";
  const here = location.hash;
  try { await page[2](arg, () => location.hash === here && me); }
  catch (e) {
    if (e.status !== 401) render(view, html`<section class="card pad"><h1>This page could not be opened</h1><p class="stack">${e.message}</p></section>`);
  }
  if (location.hash === here) window.scrollTo(0, 0);
}
window.addEventListener("hashchange", (e) => {
  if (leaving && leaving() && !confirm("Leave without issuing? What you typed will be lost.")) {
    const stay = leaving; leaving = null;
    history.replaceState(null, "", e.oldURL);
    leaving = stay;
    return;
  }
  route();
});
window.addEventListener("beforeunload", (e) => { if (leaving && leaving()) e.preventDefault(); });

// ---------------------------------------------------------------- owner alerts
let lastSeen = null;
async function loadAlerts(live) {
  let next;
  try { next = await api("notifications"); } catch { return; }
  if (live && lastSeen !== null) {
    for (const n of next.items.filter((n) => n.id > lastSeen && n.body.issuer_code !== me?.issuer_code).slice(0, 3).reverse()) {
      const b = n.body, title = `${b.number} ${n.event}: ${b.amount_label}`;
      toast([`${b.staff_name} (${b.issuer_code}) for ${b.customer}`, b.devices, b.warning].filter(Boolean).join(". "), title, `#/doc/${n.doc_id}`);
    }
  }
  lastSeen = next.items[0]?.id ?? 0;
  alerts = next;
  document.title = (alerts.unread ? `(${alerts.unread}) ` : "") + (business.name || "Receipts");
  const bell = $("#bell");
  if (bell) {
    $("b", bell)?.remove();
    bell.setAttribute("aria-label", `Alerts, ${alerts.unread} unread`);
    if (alerts.unread) bell.insertAdjacentHTML("beforeend", put(html`<b>${alerts.unread > 99 ? "99+" : alerts.unread}</b>`));
  }
}
function togglePanel() {
  if ($(".panel")) { $(".panel").remove(); return; }
  const panel = document.createElement("section");
  panel.className = "panel card";
  render(panel, html`<h2>Alerts</h2>
    ${alerts.undelivered > 0 && html`<p class="error" style="margin-top:12px">${alerts.undelivered} email, phone or webhook alerts have not been delivered. Check the alert settings.</p>`}
    <div class="pushbox" style="margin-top:12px"></div>
    ${alerts.items.length ? html`<ul>${alerts.items.map((n) => html`<li class="${!n.read_at && "new"}"><a href="#/doc/${n.doc_id}">${n.body.number} ${n.event}, ${n.body.amount_label}
      <small>${n.body.staff_name} (${n.body.issuer_code}) for ${n.body.customer}</small>${n.body.devices && html`<small>${n.body.devices}</small>`}${n.body.warning && html`<small style="color:var(--red)">${n.body.warning}</small>`}<small>${n.body.issuance_code}, ${when(n.created_at)}</small></a></li>`)}</ul>`
      : html`<p class="soft" style="margin-top:12px">You will see every receipt and invoice here the moment it is issued.</p>`}`);
  document.body.append(panel);
  drawPush($(".pushbox", panel), true);
  if (alerts.unread) api("notifications/read", { up_to: alerts.items[0].id }).then(() => loadAlerts()).catch(() => {});
}

// Push alerts arrive on this phone or computer even when the app is closed.
const canPush = () => "serviceWorker" in navigator && "PushManager" in window && "Notification" in window;
const pushSub = async () => canPush() ? (await navigator.serviceWorker.getRegistration("/"))?.pushManager.getSubscription() : null;
async function pushOn() {
  if (await Notification.requestPermission() !== "granted") throw new Error("Notifications are blocked for this site. Allow them in your browser settings, then try again.");
  const { key } = await api("push");
  const raw = Uint8Array.from(atob(key.replace(/-/g, "+").replace(/_/g, "/")), (c) => c.charCodeAt(0));
  await navigator.serviceWorker.register("/sw.js");
  const reg = await navigator.serviceWorker.ready;
  await (await reg.pushManager.getSubscription())?.unsubscribe();
  const sub = await reg.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: raw });
  await api("push", sub.toJSON());
}
async function pushOff() {
  const sub = await pushSub();
  if (!sub) return;
  await api("push/remove", { endpoint: sub.endpoint }).catch(() => {});
  await sub.unsubscribe();
}
async function drawPush(box, quiet) {
  if (!canPush()) {
    if (!quiet) render(box, html`<p class="notice">Phone alerts need this app on its https address. On an iPhone or iPad, open it in Safari, tap Share, choose Add to Home Screen, and open it from there.</p>`);
    return;
  }
  const on = await pushSub().catch(() => null);
  if (on && quiet) return;
  render(box, html`<button type="button">${on ? "Turn off alerts on this device" : "Turn on alerts on this device"}</button>`);
  $("button", box).onclick = async (e) => {
    e.target.disabled = true;
    try { await (on ? pushOff() : pushOn()); toast(on ? "Alerts are off on this device" : "This device will now get an alert for every sale"); }
    catch (err) { toast(err.name === "AbortError" ? "This browser could not reach its notification service. Try again later." : err.message); }
    drawPush(box, quiet);
  };
}
document.addEventListener("click", (e) => { if (!e.target.closest(".panel, #bell")) $(".panel")?.remove(); });
// A plugged-in barcode scanner presses Enter after the number. In a form that has Scan fields, that moves on instead of submitting.
document.addEventListener("keydown", (e) => {
  if (e.key !== "Enter" || !e.target.closest?.(".scanrow") || e.target.tagName !== "INPUT" || !e.target.form?.querySelector("[name=kind]")) return;
  e.preventDefault();
  const fields = $$("input:not([type=hidden], [type=radio])", e.target.form).filter((i) => i.offsetParent);
  fields[fields.indexOf(e.target) + 1]?.focus();
});
document.addEventListener("keydown", (e) => { if (e.key === "Escape") $(".panel")?.remove(); });

// ---------------------------------------------------------------- scanning
// Barcode fields: a Scan button for the camera. A plugged-in barcode scanner types straight into the field.
const scanButton = (what) => html`<button type="button" class="scan" data-scan="${what}">Scan</button>`;
const takeImei = (raw) => { const m = raw.replace(/[^\d]/g, " ").split(" ").map((s) => s.slice(0, 15)).find(imeiOk); return m || ""; };
const takeSerial = (raw) => { const s = raw.toUpperCase(); return /^[A-Z0-9][A-Z0-9\-\/]{4,24}$/.test(s) && !imeiOk(s) && !/^\d{12,14}$/.test(s) ? s : ""; };
document.addEventListener("click", async (e) => {
  const what = e.target.dataset?.scan;
  if (!what) return;
  const input = $("input", e.target.parentElement);
  try {
    const value = await scan(what === "serial" ? "Scan the serial number" : "Scan the IMEI", what === "serial" ? takeSerial : what === "either" ? (raw) => takeImei(raw) || takeSerial(raw) : takeImei);
    if (!value) return;
    input.value = value;
    input.dispatchEvent(new Event("input", { bubbles: true }));
    toast(`Read ${value}. Check it matches.`);
  } catch (err) { toast(err.message); }
});

// ---------------------------------------------------------------- issue
// Exact decimal arithmetic for the on-screen total; the server recalculates everything.
const scaled = (text, places) => {
  const m = /^(\d*)(?:\.(\d*))?$/.exec(String(text).replace(/[,\s]/g, ""));
  if (!m || (!m[1] && !m[2]) || (m[2] || "").length > places) return null;
  return BigInt((m[1] || "0") + (m[2] || "").padEnd(places, "0"));
};
const divide = (n, d) => (2n * n + d) / (2n * d);
const money = (minor, f) => {
  const s = minor.toString().padStart(f.places + 1, "0"), cut = s.length - f.places;
  return f.symbol + s.slice(0, cut).replace(/\B(?=(\d{3})+$)/g, ",") + (f.places ? "." + s.slice(cut) : "");
};

const imeiOk = (s) => /^\d{15}$/.test(s) && !/^(\d)\1+$/.test(s) &&
  [...s].reduce((sum, c, i) => { const n = c * (i % 2 ? 2 : 1); return sum + (n > 9 ? n - 9 : n); }, 0) % 10 === 0;
const longDay = (d) => d.toLocaleDateString("en-GB", { day: "numeric", month: "long", year: "numeric", timeZone: "UTC" });
function warrantyEnd(iso, tier, f) {
  const [y, m, d] = iso.split("-").map(Number);
  if (tier === "used") return longDay(new Date(Date.UTC(y, m - 1, d + f.warranty_used_days)));
  const last = new Date(Date.UTC(y, m + f.warranty_new_months, 0)).getUTCDate();
  return longDay(new Date(Date.UTC(y, m - 1 + f.warranty_new_months, Math.min(d, last))));
}

// A drawing area that works with a finger, stylus or mouse, and stays sharp on any screen.
function signaturePad(canvas, changed) {
  const pen = canvas.getContext("2d");
  let strokes = [], live = null;
  const draw = () => {
    const box = canvas.getBoundingClientRect(), k = Math.min(devicePixelRatio || 1, 2);
    if (!box.width) return;
    canvas.width = box.width * k; canvas.height = box.height * k;
    pen.setTransform(k, 0, 0, k, 0, 0);
    pen.lineWidth = 2.4; pen.lineCap = pen.lineJoin = "round"; pen.strokeStyle = "#182230";
    for (const s of strokes) {
      pen.beginPath();
      pen.moveTo(s[0][0], s[0][1]);
      for (let i = 1; i < s.length - 1; i++) pen.quadraticCurveTo(s[i][0], s[i][1], (s[i][0] + s[i + 1][0]) / 2, (s[i][1] + s[i + 1][1]) / 2);
      const end = s[s.length - 1];
      pen.lineTo(end[0] + (s.length === 1 ? 0.1 : 0), end[1]);
      pen.stroke();
    }
  };
  const at = (e) => { const b = canvas.getBoundingClientRect(); return [e.clientX - b.left, e.clientY - b.top]; };
  canvas.addEventListener("pointerdown", (e) => { if (live || e.button) return; e.preventDefault(); canvas.setPointerCapture(e.pointerId); live = e.pointerId; strokes.push([at(e)]); draw(); });
  canvas.addEventListener("pointermove", (e) => {
    if (e.pointerId !== live) return;
    strokes[strokes.length - 1].push(...(e.getCoalescedEvents?.() || [e]).map(at)); draw();
  });
  const stop = (e) => { if (e.pointerId === live) { live = null; changed(); } };
  canvas.addEventListener("pointerup", stop); canvas.addEventListener("pointercancel", stop);
  new ResizeObserver(draw).observe(canvas);
  return { clear() { strokes = []; draw(); changed(); }, signed: () => strokes.some((s) => s.length > 2), data: () => canvas.toDataURL("image/png") };
}

async function issuePage(arg, current) {
  const f = await api("form");
  const invoice = arg && /^\d+$/.test(arg) ? await api("documents/" + arg) : null;
  if (!current()) return;
  let requestId = newId(), dirty = false, count = 0;
  const zero = f.places ? "0." + "0".repeat(f.places) : "0";
  const inStock = (kind) => f.stock.filter((s) => s.kind === kind);
  const stockPick = (kind) => inStock(kind).length > 0 && html`<label class="${kind === "device" ? "wide" : "desc"}">Choose from stock <select class="fromstock"><option value="">Not in the list, I will type it</option>${inStock(kind).map((s) =>
    html`<option value="${s.id}">${s.name}${s.storage && `, ${s.storage}`}${s.imei ? `, IMEI ending ${s.imei.slice(-4)}` : s.serial ? `, serial ${s.serial}` : ""}${kind === "item" ? `, ${s.qty} left` : ""}, ${s.price_label}</option>`)}</select></label>`;
  const idFields = html`<div class="wide scanrow sold"><label>IMEI, 15 digits <input class="imei num" style="text-align:left" inputmode="numeric" maxlength="20" autocomplete="off" placeholder="Dial *#06# to see it"></label>${scanButton("imei")}</div>
      <div class="wide scanrow sold"><label>Serial number <input class="serial" maxlength="40" autocomplete="off" autocapitalize="characters" spellcheck="false"></label>${scanButton("serial")}</div>`;
  const batteryInput = html`Battery health, % <input class="battery num" style="text-align:left" inputmode="numeric" maxlength="4" autocomplete="off" placeholder="84">`;
  const conditionInput = html`Condition and notes <input class="condition" maxlength="200" autocomplete="off" placeholder="Sealed box, or marks and past repairs">`;
  // The invoice names only the phone. Which one was handed over is filled in here, with the first payment.
  const handoverCard = (p) => html`<fieldset class="item handover" data-kind="device" data-tier="${p.tier}"><div class="title"><h3 style="font-size:15px">${p.model}, ${p.tier_label.toLowerCase()}</h3></div>
    <div class="fields keep">${stockPick("device")}${idFields}${p.tier === "used" && html`<label class="wide">${batteryInput}</label>`}<label class="wide">${conditionInput}</label></div><p class="hint" aria-live="polite"></p></fieldset>`;
  const unnamed = invoice ? invoice.phones.length > 0 && !invoice.phones_known.length : false, soldDevices = invoice ? [...invoice.devices_full, ...invoice.phones_known] : [];
  const deviceCard = () => { const n = ++count; return html`<fieldset class="item device" data-kind="device">
    <div class="title"><h3 style="font-size:15px">Device</h3><button type="button" class="quiet x">Remove</button></div>
    <div class="fields keep">${stockPick("device")}
      <label class="wide">Phone or device model <input class="model" maxlength="80" placeholder="iPhone 11, 128GB, black" autocomplete="off"></label>
      <div class="wide pick" role="radiogroup" aria-label="Warranty tier"><label><input type="radio" name="tier${n}" value="new">Brand-new</label><label><input type="radio" name="tier${n}" value="used">Used</label></div>
      ${idFields}
      <label class="wide sold">Date of purchase <input class="bought" type="date" value="${f.today}" max="${f.today}"></label>
      <label class="wide charge" hidden>${batteryInput}</label>
      <label class="wide sold">${conditionInput}</label>
      <label class="wide">Price, ${f.symbol} <input class="price num" inputmode="decimal" autocomplete="off" placeholder="${zero}"></label></div>
    <p class="hint" aria-live="polite"></p></fieldset>`; };
  const otherCard = () => html`<fieldset class="item other" data-kind="other"><div class="title"><h3 style="font-size:15px">Accessory or service</h3><button type="button" class="quiet x">Remove</button></div>
    <div class="fields">${stockPick("item")}<label class="desc">Description <input class="name" maxlength="300" autocomplete="off"></label><label>Qty <input class="qty num" inputmode="decimal" value="1"></label>
    <label>Price each, ${f.symbol} <input class="price num" inputmode="decimal" autocomplete="off" placeholder="${zero}"></label></div></fieldset>`;

  render(view, html`<form class="issue" novalidate><div class="head">
      ${invoice ? html`<div><h1>Receipt for ${invoice.number}</h1><p class="soft">${invoice.customer} owes ${invoice.balance} of ${invoice.total}.</p></div>`
      : html`<h1>New receipt</h1><div class="pick kind" role="radiogroup" aria-label="Document type"><label><input type="radio" name="type" value="receipt" checked>Receipt</label><label><input type="radio" name="type" value="invoice">Invoice</label></div>`}</div>
    <div class="cols"><div class="cards">
      ${!invoice && html`<section class="card pad"><h2>Customer</h2><div class="fields">
          <label class="wide">Full name <input name="c_name" list="people" maxlength="120" autocomplete="off"></label>
          <label>Phone <input name="c_phone" type="tel" maxlength="40" autocomplete="off"></label>
          <label>Email (optional) <input name="c_email" type="email" maxlength="200" autocomplete="off"></label>
          <label class="wide">Address (optional) <input name="c_address" maxlength="250" autocomplete="off"></label></div>
          <datalist id="people">${f.customers.map((c) => html`<option value="${c.name}">`)}</datalist></section>
        <section class="card pad"><h2>What was sold</h2><div id="rows">${deviceCard()}</div>
          <div class="actions"><button type="button" id="addDevice">Add another device</button><button type="button" id="addOther">Add accessory or service</button></div></section>`}
      ${invoice && (unnamed || soldDevices.length > 0) && html`<section class="card pad" id="handover"><h2>${unnamed ? "Phone the customer is taking" : "Devices on this invoice"}</h2>${unnamed ? invoice.phones.map(handoverCard) : deviceFacts(soldDevices, true)}
        <label style="max-width:240px">Date of purchase <input name="purchase_date" type="date" value="${f.today}" max="${f.today}"></label>
        <p class="hint soft" style="margin-top:8px">Warranty runs from this date. Later instalments keep the date on the first receipt.</p></section>`}
      <section class="card pad"><h2 id="paytitle">Payment</h2><div class="stack">
        <div class="stack" data-for="receipt"><div class="two"><label>Paid by <select name="method">${f.methods.map((m) => html`<option>${m}</option>`)}</select></label>
          <label>Amount received, ${f.symbol} <input name="amount_paid" class="num" inputmode="decimal" placeholder="Full amount"></label></div>
          <label>Payment reference (optional) <input name="reference" maxlength="60"></label></div>
        <div class="stack" data-for="invoice" hidden><label>Due date <input name="due_date" type="date" value="${f.due}" min="${f.today}"></label>
</div>
        <label id="into">Payment details: account the customer pays into <select name="account"></select></label>
        <p class="warn" id="noaccount" hidden>No bank account is switched on. ${me.role === "owner" ? html`Add or switch one on under <a href="#/accounts">Accounts</a>.` : "Ask the owner to switch one on."}</p>
        <label>Note on the document (optional) <input name="note" maxlength="300"></label></div></section>
      <section class="card pad" id="sign"><div class="title"><h2>Customer signature</h2><button type="button" class="quiet" id="clear">Clear</button></div>
        <div class="terms">${f.warranty.map(([head, text]) => html`<p>${head && html`<b>${head}</b>`}${text}</p>`)}</div>
        <p class="warn" id="resign" hidden style="margin-bottom:12px">The details changed, so the signature was cleared. Ask the customer to check them and sign again.</p>
        <div class="signbox"><canvas aria-label="Signature area"></canvas><span>I have checked the details, received the item as described and accept the warranty terms</span></div></section>
    </div>
    <aside class="aside"><section class="card pad"><h2>Summary</h2><div class="sums" aria-live="polite"></div>
      <div class="stack">${f.email_ready && html`<label class="check"><input type="checkbox" name="email_customer"> Email the PDF to the customer</label>`}
        <div class="actions"><button class="primary">Issue receipt</button><button type="button" id="preview">Preview PDF</button></div></div></section></aside></div></form>`);

  const form = $("form", view), rows = $("#rows");
  const kind = () => invoice ? "receipt" : form.elements.type.value;
  const pad = signaturePad($("canvas", form), () => { if (pad.signed()) { $("#resign").hidden = true; $("#sign .error")?.remove(); } dirty = dirty || pad.signed(); });
  $("#clear").onclick = () => { pad.clear(); $("#resign").hidden = true; };
  const tierOf = (card) => $("input[type=radio]:checked", card)?.value || "";
  const bare = (text) => text.replace(/[\s\-/]/g, "");

  function totals() {
    let subtotal = 0n;
    $$(".item", rows || document.createElement("i")).forEach((r) => {
      const q = r.dataset.kind === "device" ? 1000n : scaled($(".qty", r).value, 3), p = scaled($(".price", r).value, f.places);
      if (q !== null && p !== null) subtotal += divide(q * p, 1000n);
    });
    const tax = divide(subtotal * scaled(f.tax_rate, 3), 100000n);
    return { subtotal, tax, total: subtotal + tax };
  }
  function refresh() {
    const type = kind();
    $$("[data-for]", form).forEach((el) => { el.hidden = el.dataset.for !== type; });
    $("#sign").hidden = type === "invoice"; // the customer signs when taking the phone, on the receipt
    $("button.primary", form).textContent = `Issue ${type}`;
    if (!invoice) $("h1", form).textContent = `New ${type}`;
    $$(".sold", rows || document.createElement("i")).forEach((el) => { el.hidden = type === "invoice"; });
    $$(".handover .hint", form).forEach((hint) => {
      const imei = bare($(".imei", hint.parentElement).value);
      render(hint, imei.length >= 15 && !imeiOk(imei) ? html`<span class="bad">This IMEI is not valid. Dial *#06# and compare every digit.</span>` : "");
    });
    if (rows) $("#rows").previousElementSibling.textContent = type === "invoice" ? "Items" : "What was sold";
    $$(".device", form).forEach((card) => {
      const imei = bare($(".imei", card).value), tier = tierOf(card), bought = $(".bought", card).value;
      $(".charge", card).hidden = tier !== "used" || type === "invoice";
      if (type === "invoice") { render($(".hint", card), "The invoice will show new or used. You add the IMEI when the customer pays, and it goes on the receipt."); return; }
      render($(".hint", card), imei.length >= 15 && !imeiOk(imei) ? html`<span class="bad">This IMEI is not valid. Dial *#06# and compare every digit.</span>`
        : tier && bought ? html`Warranty valid to <b>${warrantyEnd(bought, tier, f)}</b>` : "Choose brand-new or used to set the warranty.");
    });
    const cash = type === "receipt" && form.method.value === "Cash";
    $("#into").hidden = cash || !f.accounts.length;
    $("#noaccount").hidden = cash || f.accounts.length > 0;
    let list;
    const got = form.amount_paid.value.trim();
    if (invoice) {
      const owed = scaled(invoice.balance_plain, f.places), paid = got ? scaled(got, f.places) : owed;
      list = [["Owed", invoice.balance], ["Paid", paid === null ? "" : money(paid, f), 1]];
      if (paid !== null && paid < owed) list.push(["Balance due", money(owed - paid, f)]);
    } else {
      const s = totals();
      list = [["Subtotal", money(s.subtotal, f)]];
      if (Number(f.tax_rate)) list.push([`${f.tax_label} (${f.tax_rate}%)`, money(s.tax, f)]);
      if (type === "receipt" && got) {
        const paid = scaled(got, f.places);
        list.push(["Total", money(s.total, f)], ["Paid", paid === null ? "" : money(paid, f), 1]);
        if (paid !== null && paid < s.total) list.push(["Balance due", money(s.total - paid, f)]);
      } else list.push([type === "receipt" ? "Paid" : "Total due", money(s.total, f), 1]);
    }
    render($(".sums", form), list.map(([k, v, main]) => html`<div class="${main && "main"}"><span>${k}</span><span>${v}</span></div>`));
  }
  function payload() {
    const v = form.elements, base = { type: kind(), request_id: requestId, note: v.note.value,
      account: $("#into").hidden ? "" : v.account.value,
      email_customer: !!v.email_customer?.checked, signature: kind() === "receipt" && pad.signed() ? pad.data() : "" };
    if (base.type === "receipt") Object.assign(base, { method: v.method.value, reference: v.reference.value, amount_paid: v.amount_paid.value });
    else base.due_date = v.due_date.value;
    if (invoice) return { ...base, invoice_id: invoice.id, purchase_date: v.purchase_date?.value,
      devices: $$(".handover", form).map((r) => Object.fromEntries(["imei", "serial", "battery", "condition"].map((c) => [c, $("." + c, r)?.value.trim() || ""]))) };
    const get = (r, c) => $("." + c, r).value.trim();
    return { ...base,
      customer: { name: v.c_name.value, phone: v.c_phone.value, email: v.c_email.value, address: v.c_address.value },
      items: $$(".item", rows).map((r) => r.dataset.kind === "device"
        ? (get(r, "model") || get(r, "imei") || get(r, "serial") || get(r, "price")) && { price: get(r, "price"), device: base.type === "invoice" ? { model: get(r, "model"), tier: tierOf(r) } : { model: get(r, "model"), serial: get(r, "serial"), imei: get(r, "imei"), tier: tierOf(r), battery: tierOf(r) === "used" ? get(r, "battery") : "", condition: get(r, "condition"), purchase_date: get(r, "bought") } }
        : (get(r, "name") || get(r, "price")) && { stock_id: $(".fromstock", r)?.value || "", description: get(r, "name"), qty: get(r, "qty"), price: get(r, "price") }).filter(Boolean) };
  }
  // The customer signed what was on screen, so any later change to it needs a new signature.
  function changed(name) {
    dirty = true;
    if (name !== "email_customer" && pad.signed()) { pad.clear(); $("#resign").hidden = false; }
    refresh();
  }
  form.addEventListener("input", (e) => {
    if (e.target.name === "c_name") {
      const known = f.customers.find((c) => c.name === e.target.value);
      if (known) for (const k of ["phone", "email", "address"]) form.elements["c_" + k].value ||= known[k].replace(/\n/g, ", ");
    }
    changed(e.target.name);
  });
  // Shows typed amounts with thousands separators once the field is left.
  form.addEventListener("focusout", (e) => {
    if (!e.target.matches(".price, [name=amount_paid]")) return;
    const n = scaled(e.target.value, f.places);
    if (n !== null) e.target.value = money(n, { ...f, symbol: "" });
  });
  form.addEventListener("keydown", (e) => { if (e.key === "Enter" && e.target.tagName === "INPUT") e.preventDefault(); }); // never issue by accident
  function fromStock(e) {
    if (!e.target.matches(".fromstock")) return;
    const s = f.stock.find((x) => x.id === +e.target.value), card = e.target.closest(".item"), put = (c, v) => { const el = $("." + c, card); if (el) el.value = v; };
    if (!s) return;
    if (s.kind === "device") {
      put("model", [s.name, s.storage].filter(Boolean).join(", ")); put("imei", s.imei); put("serial", s.serial); put("condition", s.condition); put("battery", s.battery ?? "");
      const tier = $(`input[value=${s.tier}]`, card); if (tier) tier.checked = true;
      if (card.dataset.tier && card.dataset.tier !== s.tier) toast(`That one is ${s.tier_label.toLowerCase()}, but the invoice says ${card.dataset.tier === "new" ? "brand-new" : "used"}. Check before you issue.`);
    } else put("name", s.name);
    put("price", money(scaled(s.price, f.places), { ...f, symbol: "" }));
    changed();
  }
  if ($("#handover")) $("#handover").addEventListener("change", fromStock);
  if (rows) {
    const add = (card) => {
      if (rows.children.length >= 100) return;
      rows.insertAdjacentHTML("beforeend", put(card)); changed();
      $("input", rows.lastElementChild).focus();
    };
    $("#addDevice").onclick = () => add(deviceCard());
    $("#addOther").onclick = () => add(otherCard());
    rows.addEventListener("change", fromStock);
    rows.addEventListener("click", (e) => {
      if (!e.target.closest(".x")) return;
      e.target.closest(".item").remove(); changed();
    });
  }
  function fillAccounts() {
    render(form.account, html`${f.accounts.length !== 1 && html`<option value="">Choose the account</option>`}${f.accounts.map((a) => html`<option value="${a.number}">${a.bank}, ${a.number}, ${a.name}</option>`)}`);
  }
  fillAccounts();
  leaving = () => dirty;
  refresh();

  $("#preview").onclick = async (e) => {
    $(".error", form)?.remove();
    e.target.disabled = true;
    try { showPdf(await api("documents/preview", payload(), true)); } catch (err) { showError($(".aside", form), err); }
    e.target.disabled = false;
  };
  onSubmit(form, async () => {
    const data = payload(), hasDevice = invoice ? unnamed || soldDevices.length > 0 : data.items.some((i) => i.device);
    try { await api("documents/preview", data, true); } // catches mistakes before asking for confirmation
    catch (err) {
      const fresh = await api("form").catch(() => null); // the owner may have switched accounts while this form was open
      if (fresh && JSON.stringify(fresh.accounts) !== JSON.stringify(f.accounts)) { f.accounts = fresh.accounts; fillAccounts(); refresh(); }
      throw err;
    }
    if (data.type === "receipt" && hasDevice && f.require_signature && !data.signature) {
      showError($("#sign"), new Error("The customer needs to sign here before you can issue this receipt."));
      $(".signbox", form).scrollIntoView({ block: "center" });
      return;
    }
    const amount = $(".sums .main span:last-child", form).textContent, to = invoice ? invoice.customer : data.customer.name.trim();
    const confirmIssue = (warning) => {
      openDialog(html`<h2>Issue this ${data.type} for ${amount}?</h2>${warning && html`<p class="warn" style="margin-bottom:12px">${warning}</p>`}
        <p>It will be recorded under ${me.name} (${me.issuer_code}) for ${to}. After this it cannot be edited, only voided with a reason.</p>
        <form class="stack"><div class="actions"><button class="primary">${warning ? "Yes, issue it again" : `Issue ${data.type}`}</button><button type="button" data-close>Go back</button></div></form>`);
      onSubmit($("form", dialog), async () => {
        let doc;
        try { doc = await api("documents", { ...data, confirm_repeat: !!warning }); }
        catch (err) { if (err.status === 409 && !warning) { confirmIssue(err.message + " The owner will be told."); return; } throw err; }
        dirty = false; requestId = newId();
        dialog.close();
        toast(`${doc.number} issued`);
        location.hash = `#/doc/${doc.id}`;
      });
    };
    confirmIssue("");
  });
}

function deviceFacts(list, short) {
  return list.map((d) => html`<dl class="facts" style="margin-bottom:12px"><div><dt>Model</dt><dd><b style="font-weight:600">${d.model}</b></dd></div>
    ${d.imei && html`<div><dt>IMEI</dt><dd>${d.imei}</dd></div>`}${d.serial && html`<div><dt>Serial number</dt><dd>${d.serial}</dd></div>`}
    ${d.tier === "Used" && html`<div><dt>Battery health</dt><dd>${d.battery ? d.battery + "%" : "Not recorded"}</dd></div>`}<div><dt>Condition</dt><dd>${d.condition}</dd></div>${short ? html`<div><dt>Tier</dt><dd>${d.tier}</dd></div>` : html`<div><dt>Purchased</dt><dd>${d.purchase_label}</dd></div>
    <div><dt>Warranty, ${d.tier.toLowerCase()}</dt><dd>Valid to ${d.warranty_label}</dd></div>`}</dl>`);
}

// ---------------------------------------------------------------- devices
async function devicesPage(arg, current) {
  const owner = me.role === "owner";
  render(view, html`<div class="head"><h1>Devices</h1></div><div class="cards">
    <form class="card pad"><div class="scanrow"><label>${owner ? "Search by IMEI, serial number, model or customer" : "Full IMEI or serial number"} <input name="q" type="search" autocomplete="off" autofocus></label>${scanButton("either")}</div>
      <p class="soft" style="margin-top:10px">Compare the phone in your hand with the record before accepting a return or warranty claim. If the numbers differ, it is not the device you sold.</p></form>
    <div id="results"></div></div>`);
  const labels = { covered: "Under warranty", expired: "Warranty ended", void: "Receipt voided", refunded: "Refunded" };
  let latest = 0, timer;
  async function load() {
    const run = ++latest, q = $("form", view).q.value.trim();
    if (!q && !owner) { render($("#results"), ""); return; }
    const { rows } = await api("devices?q=" + encodeURIComponent(q));
    if (run !== latest || !current()) return;
    render($("#results"), rows.length ? html`<div class="found">${rows.map((d) => html`<article class="card pad"><div class="title"><h2>${d.model}</h2><span class="state ${d.state}">${labels[d.state]}</span></div>
      <dl class="facts">${[["IMEI", d.imei], ["Serial number", d.serial], ["Tier", d.tier], ["Battery health when sold", d.tier === "Used" && (d.battery ? d.battery + "%" : "Not recorded")], ["Condition when sold", d.condition], ["Purchased", d.purchased], ["Warranty valid to", d.warranty],
        ["Customer", d.customer], ["Sold by", d.staff], ["Receipt", d.doc_id ? html`<a href="#/doc/${d.doc_id}">${d.number}</a>` : d.number]].filter((r) => r[1]).map(([k, v]) => html`<div><dt>${k}</dt><dd>${v}</dd></div>`)}</dl></article>`)}</div>`
      : html`<div class="card empty"><p>${q ? "No receipt has this device. Check every digit. If it still does not appear, this shop's records show no sale of it." : "Devices appear here once you issue a receipt for one."}</p></div>`);
  }
  const go = () => load().catch((e) => { if (me && current()) render($("#results"), html`<p class="error">${e.message}</p>`); });
  $("form", view).addEventListener("input", () => { clearTimeout(timer); timer = setTimeout(go, 250); });
  $("form", view).addEventListener("submit", (e) => { e.preventDefault(); go(); });
  await go();
}

// ---------------------------------------------------------------- one document
const dialCodes = { NGN: "234", GHS: "233", KES: "254", ZAR: "27", GBP: "44", UGX: "256", TZS: "255", RWF: "250", EGP: "20", INR: "91" };
const shareText = (d) => `Hello ${d.customer}, here is your ${typeName[d.type].toLowerCase()} ${d.number} for ${d.amount} from ${business.name}: ${d.share_url}`;
function whatsapp(d) {
  let phone = (d.customer_details.phone || "").replace(/[^\d+]/g, "");
  if (phone.startsWith("+")) phone = phone.slice(1);
  else if (phone.startsWith("00")) phone = phone.slice(2);
  else if (phone.startsWith("0") && dialCodes[d.currency]) phone = dialCodes[d.currency] + phone.slice(1);
  else phone = "";
  return `https://wa.me/${phone.length > 8 ? phone : ""}?text=${encodeURIComponent(shareText(d))}`;
}

async function documentPage(id, current) {
  const d = await api("documents/" + encodeURIComponent(id));
  if (!current()) return;
  drawDocument(d);
}
function drawDocument(d) {
  const c = d.customer_details, mine = me.role === "owner";
  const facts = [["Status", stateTag(d.state)], ["Customer", c.name], ["Phone", c.phone], ["Email", c.email],
    d.type === "receipt" && ["Paid by", d.method + (d.reference ? `, ${d.reference}` : "")], d.account && [d.type === "receipt" ? "Paid into" : "Pays into", d.account], d.has_balance && ["Balance due", d.balance],
    d.type === "invoice" && ["Due", d.due], ["Issued by", `${d.staff} (${d.issuer_code})`], ["Issued", d.time], ["Verification code", d.iss_code], (d.type === "receipt" || d.signed) && ["Customer signature", d.signed ? "Captured" : "Not captured"],
    d.reason && ["Reason", d.reason]].filter((r) => r && r[1]);
  const link = (x) => mine || !x.issuer_code || x.issuer_code === me.issuer_code ? html`<a href="#/doc/${x.id}">${x.number}</a>` : x.number;
  const pdf = `/api/documents/${d.id}/pdf`;
  const mail = `https://mail.google.com/mail/?view=cm&fs=1&to=${encodeURIComponent(c.email)}&su=${encodeURIComponent(`${typeName[d.type]} ${d.number} from ${business.name}`)}&body=${encodeURIComponent(shareText(d))}`;
  render(view, html`<div class="docpage">
    <div class="card paper"><iframe src="${pdf}#toolbar=0&navpanes=0&view=FitH" title="${d.number} PDF"></iframe></div>
    <div class="cards"><section class="card pad stack">
      <div><h2>${typeName[d.type]} ${d.number}</h2><p class="amount">${d.amount}</p>
        ${d.parent && html`<p class="soft">Issued against ${link(d.parent)}</p>`}
        ${d.void && html`<p class="error" style="margin-top:12px">Voided by ${d.void.by} on ${when(d.void.at)}. Reason: ${d.void.reason}</p>`}</div>
      ${d.flag && html`<p class="warn">${d.flag}. Issued again after a warning.</p>`}
      <div class="share">${d.state !== "void" && html`<button id="native" class="primary full" hidden>Share PDF (AirDrop, WhatsApp, more)</button>
        <a class="button" href="${whatsapp(d)}" target="_blank" rel="noopener">WhatsApp</a><a class="button" href="${mail}" target="_blank" rel="noopener">Gmail</a>
        <button id="email">Email the PDF</button><button id="link">Copy link</button>`}
        <a class="button" href="${pdf}?download">Download PDF</a><a class="button" href="${pdf}" target="_blank">Open PDF</a></div>
      ${(d.can.receipt || d.can.credit || d.can.void) && html`<div class="actions">
        ${d.can.receipt && html`<a class="button" href="#/issue/${d.id}">Record payment</a>`}
        ${d.can.credit && html`<button id="credit">Issue credit note</button>`}
        ${d.can.void && html`<button id="void" class="danger">Void</button>`}</div>`}
    </section>
    ${d.devices_full.length > 0 && html`<section class="card pad"><h2>${d.devices_full.length === 1 ? "Device" : "Devices"}</h2>${deviceFacts(d.devices_full)}</section>`}
    <section class="card pad stack"><dl class="facts">${facts.map(([k, v]) => html`<div><dt>${k}</dt><dd>${v}</dd></div>`)}</dl>
      ${d.related.length > 0 && html`<div><h2>Payments and credits</h2><dl class="facts">${d.related.map((r) => html`<div><dt>${link(r)}</dt><dd>${r.amount}${r.state === "void" && " (void)"}</dd></div>`)}</dl></div>`}
      ${d.deliveries.length > 0 && html`<div><h2>Sending</h2><ul class="history" style="margin-top:10px">${d.deliveries.map((s) => html`<li>${{ customer_email: "Email to " + s.target, owner_email: "Owner alert email", webhook: "Owner alert webhook", push: "Owner phone alert" }[s.kind]}:
        ${s.status === "sent" ? "sent " + when(s.sent_at) : s.status === "failed" ? "could not be sent. " + s.error : s.error ? "retrying. " + s.error : "sending"}</li>`)}</ul></div>`}
      <div><h2>History</h2><ul class="history" style="margin-top:10px">${d.history.map((h) => html`<li>${h.action} by ${h.actor}<br><span class="soft">${when(h.at)}${h.detail.to && `, to ${h.detail.to}`}</span></li>`)}</ul></div>
    </section></div></div>`);

  const on = (id, fn) => { if ($(id, view)) $(id, view).onclick = fn; };
  on("#link", () => copy(d.share_url, "Link copied"));
  // The file is fetched first, because phones only open the share sheet straight after a tap.
  if (navigator.canShare && $("#native")) fetch(pdf).then((res) => res.blob()).then((blob) => {
    const file = new File([blob], d.number + ".pdf", { type: "application/pdf" }), button = $("#native");
    if (!button || !navigator.canShare({ files: [file] })) return;
    button.hidden = false;
    button.onclick = () => navigator.share({ files: [file], title: `${d.number} from ${business.name}` })
      .catch((e) => { if (e.name !== "AbortError") toast("This device could not share the file. Use Download PDF instead."); });
  }).catch(() => {});
  const ask = (content, path, done, extra) => {
    openDialog(content);
    onSubmit($("form", dialog), async (data) => {
      const doc = await api(`documents/${d.id}/${path}`, { ...data, ...extra });
      dialog.close(); toast(done(doc));
      if (doc.id === d.id) drawDocument(doc); else location.hash = `#/doc/${doc.id}`;
    });
  };
  on("#email", () => ask(html`<h2>Email ${d.number}</h2><form class="stack"><label>Send to <input name="to" type="email" value="${c.email}" required></label>
    <div class="actions"><button class="primary">Send email</button><button type="button" data-close>Cancel</button></div></form>`, "email", () => "Email is on its way"));
  on("#void", () => ask(html`<h2>Void ${d.number}?</h2><p>The PDF, share link and QR check will all show it as void. This cannot be undone, and the number is not reused.</p>
    <form class="stack"><label>Reason <input name="reason" maxlength="200" required autofocus></label>
    <div class="actions"><button class="danger solid">Void ${d.number}</button><button type="button" data-close>Keep it</button></div></form>`, "void", () => `${d.number} voided`));
  on("#credit", () => ask(html`<h2>Credit note for ${d.number}</h2><p>Up to ${d.creditable_label} can be credited, tax included.</p>
    <form class="stack"><label>Amount to credit <input name="amount" inputmode="decimal" value="${d.creditable}" required></label>
    <label>Reason, printed on the credit note <input name="reason" maxlength="200" required></label>
    <div class="actions"><button class="primary">Issue credit note</button><button type="button" data-close>Cancel</button></div></form>`,
    "credit", (doc) => `${doc.number} issued`, { request_id: newId() }));
}

// ---------------------------------------------------------------- stock
async function stockPage(arg, current) {
  const owner = me.role === "owner";
  render(view, html`<div class="head"><h1>Stock</h1><div class="actions"><button class="primary" id="newDevice">Register a device</button><button id="newItem">Register an accessory</button></div></div>
    <div class="cards"><dl class="figures" id="left"></dl>
    <form class="card pad two"><label>Search <input name="q" type="search" autocomplete="off" placeholder="Name, storage, IMEI, serial number or supplier"></label>
      <label>Show <select name="show"><option value="">Left in the shop</option><option value="gone">Sold or removed</option><option value="all">Everything</option></select></label></form>
    <div id="counts"></div><div id="results"></div></div><datalist id="suppliers"></datalist><datalist id="sizes">${["32GB", "64GB", "128GB", "256GB", "512GB", "1TB"].map((v) => html`<option value="${v}">`)}</datalist>`);
  let latest = 0, timer;
  async function load() {
    const run = ++latest, d = await api("stock?" + new URLSearchParams(new FormData($("form", view))));
    if (run !== latest || !current()) return;
    render($("#left"), html`<div class="card lead"><dt>Phones and devices left</dt><dd>${d.devices}</dd></div><div class="card"><dt>Accessories left</dt><dd>${d.items}</dd></div>
      ${owner && html`<div class="card"><dt>Worth at selling price</dt><dd>${d.worth}</dd></div>`}`);
    const filtered = [...new FormData($("form", view)).values()].some(Boolean);
    render($("#suppliers"), d.suppliers.map((v) => html`<option value="${v}">`));
    render($("#counts"), d.models.length > 0 && !filtered && html`<div class="card pad"><h2>How many are left</h2><dl class="facts tally">${d.models.map(([name, n]) => html`<div><dt>${name}</dt><dd>${n}</dd></div>`)}</dl></div>`);
    render($("#results"), d.rows.length ? html`<div class="card"><table class="list"><thead><tr><th>Item</th><th class="num">Left</th><th>Condition</th><th>Supplier</th><th class="num">Selling price</th><th>Recorded</th><th></th></tr></thead><tbody>${d.rows.map((s) => html`<tr>
        <td><b style="font-weight:600">${s.name}${s.storage && `, ${s.storage}`}</b>${s.imei && html`<small>IMEI ${s.imei}</small>`}${s.serial && html`<small>Serial ${s.serial}</small>`}</td>
        <td class="num">${s.qty > 0 ? s.kind === "device" ? html`<span class="state issued">In shop</span>` : s.qty : html`<span class="state">${s.kind === "device" ? "Gone" : "None left"}</span>`}</td>
        <td>${s.tier_label || "Accessory"}${s.battery && `, battery ${s.battery}%`}<small>${s.condition}</small></td><td>${s.supplier}</td><td class="num">${s.price_label}</td>
        <td>${when(s.added_at)}<small>${s.added_by}</small></td>
        <td class="full"><div class="actions"><button class="quiet" data-act="history" data-id="${s.id}">History</button>${s.kind === "item" && html`<button class="quiet" data-act="add" data-id="${s.id}">Add more</button>`}
          ${owner && s.qty > 0 && html`<button class="quiet" data-act="price" data-id="${s.id}">Change price</button><button class="quiet" data-act="remove" data-id="${s.id}">Remove</button>`}</div></td></tr>`)}</tbody></table></div>`
      : html`<div class="card empty"><p>${filtered ? "Nothing matches." : "Nothing is registered yet. Register each phone with its IMEI, and accessories with how many you have. They come off this list when a receipt is issued."}</p></div>`);
    rowsNow = d.rows;
  }
  let rowsNow = [];
  const go = () => load().catch((e) => { if (me && current()) render($("#results"), html`<p class="error">${e.message}</p>`); });
  $("form", view).addEventListener("input", () => { clearTimeout(timer); timer = setTimeout(go, 200); });
  $("form", view).addEventListener("submit", (e) => { e.preventDefault(); go(); });
  const ask = (content, path, done) => {
    openDialog(content);
    onSubmit($("form", dialog), async (data) => { await api(path, data); dialog.close(); toast(done(data)); go(); });
  };
  const buttons = (label, kind = "primary") => html`<div class="actions"><button class="${kind}">${label}</button><button type="button" data-close>Cancel</button></div>`;
  const registerDevice = (last = {}) => {
    openDialog(html`<h2>Register a device</h2>${last.done && html`<p class="notice">${last.done} registered. Now the next one: only the IMEI and serial number are empty.</p>`}<form class="stack"><input type="hidden" name="kind" value="device">
      <div class="two keep sizes"><label>Phone or device model <input name="model" maxlength="60" value="${last.model}" placeholder="iPhone 11, black" autocomplete="off" required></label><label>Storage <input name="storage" list="sizes" maxlength="20" value="${last.storage}" placeholder="128GB" autocomplete="off"></label></div>
      <div class="pick" role="radiogroup" aria-label="Brand-new or used"><label><input type="radio" name="tier" value="new" ${last.tier === "new" && "checked"} required>Brand-new</label><label><input type="radio" name="tier" value="used" ${last.tier === "used" && "checked"}>Used</label></div>
      <div class="scanrow"><label>IMEI, 15 digits <input name="imei" inputmode="numeric" maxlength="20" autocomplete="off" placeholder="Dial *#06# to see it"></label>${scanButton("imei")}</div>
      <div class="scanrow"><label>Serial number <input name="serial" maxlength="40" autocomplete="off" autocapitalize="characters" spellcheck="false"></label>${scanButton("serial")}</div>
      <label class="charge" ${last.tier !== "used" && "hidden"}>Battery health, % <input name="battery" inputmode="numeric" maxlength="4" autocomplete="off"></label>
      <label>Condition and notes <input name="condition" maxlength="200" value="${last.condition}" placeholder="Sealed box, or marks and past repairs" autocomplete="off" required></label>
      <label>Supplier, or where it came from <input name="supplier" list="suppliers" maxlength="80" value="${last.supplier}" autocomplete="off" required></label>
      <label>Selling price, ₦ <input name="price" class="num" inputmode="decimal" value="${last.price}" autocomplete="off" required></label>
      <p class="soft">Today's date and your name are recorded with it.</p>
      <div class="actions"><button class="primary">Register device</button><button value="again">Register and add another</button><button type="button" data-close>Cancel</button></div></form>`);
    const form = $("form", dialog);
    form.addEventListener("change", (e) => { if (e.target.name === "tier") $(".charge", form).hidden = e.target.value !== "used"; });
    onSubmit(form, async (data, button) => {
      await api("stock", data);
      go();
      if (button?.value === "again") { registerDevice({ ...data, done: data.model }); $("[name=imei]", dialog).focus(); }
      else { dialog.close(); toast(`${data.model} registered`); }
    });
  };
  $("#newDevice").onclick = () => registerDevice();
  $("#newItem").onclick = () => ask(html`<h2>Register an accessory</h2><form class="stack"><input type="hidden" name="kind" value="item"><label>Name <input name="name" maxlength="80" placeholder="USB-C charger" autocomplete="off" required></label>
    <div class="two"><label>How many <input name="qty" class="num" inputmode="numeric" value="1" required></label><label>Selling price each, ₦ <input name="price" class="num" inputmode="decimal" autocomplete="off" required></label></div><label>Supplier, or where it came from <input name="supplier" list="suppliers" maxlength="80" autocomplete="off" required></label>${buttons("Register accessory")}</form>`, "stock", (d) => `${d.name} registered`);
  $("#results").onclick = async (e) => {
    const { act, id } = e.target.dataset, s = rowsNow.find((x) => x.id === +id);
    if (!s) return;
    if (act === "add") ask(html`<h2>Add more ${s.name}</h2><p>${s.qty} left now.</p><form class="stack"><label>How many arrived <input name="qty" class="num" inputmode="numeric" required></label>${buttons("Add to stock")}</form>`, `stock/${id}/add`, () => "Stock updated");
    if (act === "price") ask(html`<h2>Selling price for ${s.name}</h2><form class="stack"><label>New price, ₦ <input name="price" class="num" inputmode="decimal" value="${s.price}" required></label>${buttons("Save price")}</form>`, `stock/${id}/price`, () => "Price saved");
    if (act === "remove") ask(html`<h2>Remove ${s.name} from stock?</h2><p>Use this for lost, damaged or wrongly entered items. Sales come off by themselves.</p><form class="stack">
      ${s.kind === "item" && html`<label>How many <input name="qty" class="num" inputmode="numeric" value="1" required></label>`}<label>Reason <input name="reason" maxlength="200" required></label>${buttons("Remove", "danger solid")}</form>`, `stock/${id}/remove`, () => "Removed from stock");
    if (act === "history") {
      try {
        const h = await api("stock/" + id);
        openDialog(html`<h2>${h.name}</h2><p>${h.qty} left.</p><ul class="history" style="margin:16px 0">${h.moves.map((m) => html`<li><b style="font-weight:600">${m.change > 0 ? "+" : ""}${m.change}</b> ${m.doc_id ? html`<a href="#/doc/${m.doc_id}">${m.reason}</a>` : m.reason}<br><span class="soft">${m.actor}, ${when(m.at)}</span></li>`)}</ul><div class="actions"><button data-close>Close</button></div>`);
      } catch (err) { toast(err.message); }
    }
  };
  await go();
}

// ---------------------------------------------------------------- register
const table = (rows, withStaff) => html`<table class="list"><thead><tr><th>Number</th><th>Customer</th>${withStaff && html`<th>Issued by</th>`}<th>Status</th><th class="num">Amount</th></tr></thead>
  <tbody>${rows.map((r) => html`<tr data-go="${r.id}"><td><a href="#/doc/${r.id}">${r.number}</a><small>${r.time.replace(/ \(.*\)$/, "")}</small></td>
    <td>${r.customer}<small>${r.devices.join(", ")}</small><small>${r.iss_code}</small></td>${withStaff && html`<td>${r.staff}<small>${r.issuer_code}</small></td>`}
    <td>${stateTag(r.state)}</td><td class="num">${r.amount}</td></tr>`)}</tbody></table>`;
view.addEventListener("click", (e) => {
  const row = e.target.closest("tr[data-go]");
  if (row && !e.target.closest("a") && !getSelection().toString()) location.hash = `#/doc/${row.dataset.go}`;
});

async function registerPage(arg, current) {
  const owner = me.role === "owner";
  const people = owner ? (await api("staff")).staff : [];
  if (!current()) return;
  render(view, html`<div class="head"><h1>${owner ? "Register" : "Your receipts and invoices"}</h1>
    ${owner && html`<a class="button" id="export" href="/api/export.csv">Download as CSV</a>`}</div>
    <div class="cards"><form class="card pad filters ${!owner && "staffview"}">
      <label>Search <input name="q" type="search" placeholder="Number, IMEI, customer, model or code"></label>
      <label>Type <select name="type"><option value="">All</option><option value="receipt">Receipts</option><option value="invoice">Invoices</option><option value="credit_note">Credit notes</option></select></label>
      <label>Status <select name="status"><option value="">All</option><option value="open">Unpaid invoices</option><option value="overdue">Overdue invoices</option><option value="paid">Paid invoices</option><option value="void">Void</option></select></label>
      ${owner && html`<label>Staff <select name="staff"><option value="">All</option>${people.map((p) => html`<option value="${p.id}">${p.name} (${p.issuer_code})</option>`)}</select></label>`}
      <label>From <input name="from" type="date"></label><label>To <input name="to" type="date"></label></form>
    <div id="results"></div></div>`);
  const form = $("form", view);
  let page = 1, latest = 0, timer;
  async function load() {
    const run = ++latest, query = new URLSearchParams([...new FormData(form)].filter(([, v]) => v));
    if (owner) $("#export").href = "/api/export.csv?" + query;
    const filtered = query.size > 0;
    query.set("page", page);
    let data;
    try { data = await api("documents?" + query); }
    catch (e) { if (me && current()) render($("#results"), html`<p class="error">${e.message}</p>`); return; }
    if (run !== latest || !current()) return;
    render($("#results"), data.count === 0
      ? html`<div class="card empty"><p>${filtered ? "Nothing matches. Try fewer filters or a shorter search." : "Nothing has been issued yet."}</p>${!filtered && html`<a class="button primary" href="#/issue">Issue the first one</a>`}</div>`
      : html`<div class="card">${table(data.rows, owner)}</div><div class="pager"><span class="soft">${data.count} ${data.count === 1 ? "document" : "documents"}</span>
        ${data.pages > 1 && html`<button data-page="${data.page - 1}" ${data.page <= 1 && "disabled"}>Newer</button><span>${data.page} of ${data.pages}</span><button data-page="${data.page + 1}" ${data.page >= data.pages && "disabled"}>Older</button>`}</div>`);
  }
  form.addEventListener("input", () => { page = 1; clearTimeout(timer); timer = setTimeout(load, 200); });
  form.addEventListener("submit", (e) => { e.preventDefault(); load(); });
  $("#results").addEventListener("click", (e) => { if (e.target.dataset.page) { page = +e.target.dataset.page; load(); } });
  await load();
}

// ---------------------------------------------------------------- overview
async function overviewPage(arg, current) {
  const o = await api("overview");
  if (!current()) return;
  const max = Math.max(...o.days.map((d) => d.value)), peak = o.days.find((d) => d.value === max);
  const day = (iso) => new Date(iso + "T12:00").toLocaleDateString("en-GB", { day: "numeric", month: "short" });
  render(view, html`<div class="head"><h1>Overview</h1><a class="button primary" href="#/issue">New receipt or invoice</a></div><div class="cards">
    <dl class="figures"><div class="card lead"><dt>Received this month</dt><dd>${o.month}<small>After ${o.refunded_month} in refunds</small></dd></div>
      <div class="card"><dt>Received today</dt><dd>${o.today}</dd></div>
      <div class="card"><dt>Owed on ${o.open_invoices} open ${o.open_invoices === 1 ? "invoice" : "invoices"}</dt><dd>${o.owed}${o.has_overdue && html`<small class="late">${o.overdue} overdue</small>`}</dd></div>
      <div class="card"><dt>Devices sold this month</dt><dd>${o.devices_month}<small>${o.under_warranty} under warranty now</small></dd></div></dl>
    ${o.other_currency_documents > 0 && html`<p class="notice">Figures cover ${o.currency} only. ${o.other_currency_documents} documents in other currencies are in the register.</p>`}
    <div class="card pad"><h2>Money received, last 30 days</h2>
      ${max === 0 ? html`<div class="empty">Receipts will show here by day once you issue them.</div>` : html`
      <div class="chart"><div class="grid"><span>${peak.label}</span></div>
        <div class="bars">${o.days.map((d) => html`<button type="button" aria-label="${day(d.date)}: ${d.label}" data-tip="${day(d.date)}: ${d.label}"><i style="height:${d.value / max * 100}%"></i></button>`)}</div>
        <div class="ends"><span>${day(o.days[0].date)}</span><span>${day(o.days[15].date)}</span><span>${day(o.days[29].date)}</span></div></div>
      <details><summary>Show as a table</summary><table><thead><tr><th>Day</th><th class="num">Received</th></tr></thead><tbody>${o.days.filter((d) => d.value).reverse().map((d) => html`<tr><td>${day(d.date)}</td><td class="num">${d.label}</td></tr>`)}</tbody></table></details>`}</div>
    ${o.staff.length > 0 && html`<div class="card"><h2 class="pad" style="margin:0;padding-bottom:12px">By staff, last 30 days</h2><div class="scroll"><table><thead><tr><th>Name</th><th class="num">Receipts</th><th class="num">Invoices</th><th class="num">Voided</th><th class="num">Received</th></tr></thead>
      <tbody>${o.staff.map((s) => html`<tr><td style="white-space:nowrap">${s.name}<small>${s.issuer_code}</small></td><td class="num">${s.receipts}</td><td class="num">${s.invoices}</td><td class="num">${s.voids}</td><td class="num">${s.received}</td></tr>`)}</tbody></table></div></div>`}
    ${o.recent.length > 0 && html`<div class="card"><h2 class="pad" style="margin:0;padding-bottom:12px">Latest</h2>${table(o.recent, true)}</div>`}</div>`);
  const chart = $(".chart", view);
  if (!chart) return;
  const show = (e) => {
    const b = e.target.closest("[data-tip]");
    $(".tip", chart)?.remove();
    if (!b) return;
    const tip = document.createElement("div");
    tip.className = "tip"; tip.textContent = b.dataset.tip;
    chart.append(tip);
    const half = tip.offsetWidth / 2, x = b.offsetLeft + b.offsetWidth / 2;
    tip.style.left = Math.min(Math.max(x, half), chart.offsetWidth - half) + "px";
    tip.style.top = chart.offsetHeight - $("i", b).offsetHeight - 6 + "px";
  };
  chart.addEventListener("pointerover", show); chart.addEventListener("focusin", show); chart.addEventListener("click", show);
  chart.addEventListener("pointerleave", () => $(".tip", chart)?.remove()); chart.addEventListener("focusout", () => $(".tip", chart)?.remove());
}

// ---------------------------------------------------------------- bank accounts
async function accountsPage(arg, current) {
  const { accounts } = await api("accounts");
  if (!current()) return;
  const again = () => { if (current()) accountsPage(arg, current); }, on = accounts.filter((a) => a.active).length;
  render(view, html`<div class="head"><h1>Accounts</h1><button class="primary" id="new">Add an account</button></div><div class="cards">
    <p class="${accounts.length && !on ? "warn" : "notice"}">${!accounts.length ? "Add the bank accounts your customers pay into. Staff can only pick from the ones you switch on."
      : on ? `Staff can pick from ${on === 1 ? "1 account" : on + " accounts"} now. Switch off any you do not want used today.` : "Every account is off, so staff cannot issue a transfer receipt. Switch one on."}</p>
    ${accounts.map((a) => html`<section class="card pad bank ${!a.active && "off"}"><div><h2>${a.bank}</h2><p class="digits">${a.number}</p><p class="soft">${a.name}</p></div>
      <div class="actions"><label class="switch"><input type="checkbox" role="switch" data-on="${a.number}" ${a.active && "checked"}><span>${a.active ? "In use" : "Off"}</span></label><button class="quiet" data-drop="${a.number}">Remove</button></div></section>`)}</div>`);
  $("#new").onclick = () => {
    openDialog(html`<h2>Add an account</h2><form class="stack"><label>Bank name <input name="bank" maxlength="60" autocomplete="off" required></label><label>Account number <input name="number" inputmode="numeric" maxlength="20" autocomplete="off" required></label>
      <label>Name of account <input name="name" maxlength="80" autocomplete="off" required></label><div class="actions"><button class="primary">Add account</button><button type="button" data-close>Cancel</button></div></form>`);
    onSubmit($("form", dialog), async (data) => { await api("accounts", data); dialog.close(); toast(`${data.bank} added and switched on`); again(); });
  };
  view.onchange = async (e) => {
    const number = e.target.dataset.on;
    if (!number) return;
    try { await api("accounts/" + number, { active: e.target.checked }); toast(e.target.checked ? "Staff can use this account now" : "Staff can no longer use this account"); } catch (err) { toast(err.message); }
    again();
  };
  view.onclick = (e) => {
    const a = accounts.find((x) => x.number === e.target.dataset.drop);
    if (!a) return;
    openDialog(html`<h2>Remove ${a.bank} ${a.number}?</h2><p>Receipts that already show it stay as they are.</p><form class="stack"><div class="actions"><button class="danger solid">Remove account</button><button type="button" data-close>Keep it</button></div></form>`);
    onSubmit($("form", dialog), async () => { await api("accounts/" + a.number, { remove: true }); dialog.close(); toast("Account removed"); again(); });
  };
}

// ---------------------------------------------------------------- staff
async function staffPage(arg, current) {
  const { staff, next_code } = await api("staff");
  if (!current()) return;
  const again = () => { if (location.hash === "#/staff") staffPage(arg, current); };
  render(view, html`<div class="head"><h1>Staff</h1><button class="primary" id="new">Add staff member</button></div>
    <div class="card"><table class="list"><thead><tr><th>Name</th><th>Status</th><th>Last sign-in</th><th class="num">Issued</th><th></th></tr></thead><tbody>
    ${staff.map((s) => html`<tr><td>${s.name}<small>${s.issuer_code}${s.role === "owner" && ", owner"}</small></td>
      <td>${s.active ? html`<span class="state issued">Active</span>` : html`<span class="state">Deactivated</span>`}<small>${s.role === "owner" ? "Passcode set" : s.has_pin ? "PIN set" : "No PIN"}</small></td>
      <td>${when(s.last_login)}</td><td class="num">${s.documents}</td>
      <td class="full"><div class="actions"><button class="quiet" data-name="${s.id}">Change name</button><button class="quiet" data-code="${s.id}">New login code</button><button class="quiet" data-pin="${s.id}">${s.role === "owner" ? "Change passcode" : "Change PIN"}</button>
        ${s.role !== "owner" && html`<button class="quiet" data-active="${s.id}">${s.active ? "Deactivate" : "Reactivate"}</button>`}</div></td></tr>`)}</tbody></table></div>`);
  const find = (id) => staff.find((s) => s.id === +id);
  const passcodeField = html`<label>Current owner passcode <input name="current" type="password" autocomplete="current-password" required></label>`;
  $("#new").onclick = () => {
    openDialog(html`<h2>Add staff member</h2><form class="stack"><label>Name, as printed on receipts <input name="name" maxlength="60" required></label>
      <label>Issuer code <input name="issuer_code" value="${next_code}" maxlength="10" required></label>
      <label>PIN, 4 to 8 digits (optional but safer) <input name="pin" inputmode="numeric" pattern="[0-9]{4,8}" autocomplete="off"></label>
      <div class="actions"><button class="primary">Add staff member</button><button type="button" data-close>Cancel</button></div></form>`);
    onSubmit($("form", dialog), async (data) => {
      const r = await api("staff", data);
      showCode(`Login code for ${r.name}`, r.login_code, "They sign in with this code" + (data.pin ? " and their PIN." : "."), again);
    });
  };
  view.onclick = async (e) => {
    const { name, code, pin, active } = e.target.dataset;
    if (name) {
      const s = find(name);
      openDialog(html`<h2>Change the name for ${s.issuer_code}</h2><p>New receipts will show the new name. Receipts already issued keep the old one.</p><form class="stack">
        <label>Name, as printed on receipts <input name="name" value="${s.name}" maxlength="60" autocomplete="off" required></label>
        <div class="actions"><button class="primary">Save name</button><button type="button" data-close>Cancel</button></div></form>`);
      onSubmit($("form", dialog), async (data) => {
        const r = await api(`staff/${s.id}`, data);
        if (s.id === me.id) { me.name = r.name; drawBar("staff"); }
        dialog.close(); toast("Name changed"); again();
      });
    } else if (code) {
      const s = find(code), owner = s.role === "owner";
      openDialog(html`<h2>Give ${s.name} a new login code?</h2><p>The old code stops working now${owner ? "" : " and they are signed out"}.</p><form class="stack">${owner && passcodeField}
        <div class="actions"><button class="primary">Make new code</button><button type="button" data-close>Cancel</button></div></form>`);
      onSubmit($("form", dialog), async (data) => { const r = await api(`staff/${s.id}/code`, data); showCode(`New code for ${r.name}`, r.login_code, "The old code no longer works."); });
    } else if (pin) {
      const s = find(pin), owner = s.role === "owner";
      openDialog(html`<h2>${owner ? "Change your passcode" : `Change PIN for ${s.name}`}</h2><form class="stack">${owner && passcodeField}
        <label>${owner ? "New passcode, 8 or more characters" : "New PIN, 4 to 8 digits. Leave empty to remove it"} <input name="pin" type="${owner ? "password" : "text"}" inputmode="${owner ? "text" : "numeric"}" autocomplete="new-password" ${owner && "required"}></label>
        <div class="actions"><button class="primary">Save</button><button type="button" data-close>Cancel</button></div></form>`);
      onSubmit($("form", dialog), async (data) => { await api(`staff/${s.id}`, data); dialog.close(); toast("Saved"); again(); });
    } else if (active) {
      const s = find(active);
      if (!s.active) { await api(`staff/${s.id}`, { active: true }).catch((err) => toast(err.message)); again(); return; }
      openDialog(html`<h2>Deactivate ${s.name}?</h2><p>They are signed out now and cannot sign in. Everything they issued stays in the register.</p>
        <form class="stack"><div class="actions"><button class="danger solid">Deactivate</button><button type="button" data-close>Cancel</button></div></form>`);
      onSubmit($("form", dialog), async () => { await api(`staff/${s.id}`, { active: false }); dialog.close(); toast(`${s.name} deactivated`); again(); });
    }
  };
  leaving = null;
}

// ---------------------------------------------------------------- audit log
async function auditPage(arg, current) {
  render(view, html`<div class="head"><h1>Audit log</h1><button id="check">Check for tampering</button></div>
    <div id="verdict" aria-live="polite"></div><div class="cards"><div class="card pad"><label>Search <input type="search" id="q" placeholder="Person, action, IMEI, document number or reason"></label></div><div id="results"></div></div>`);
  let page = 1, timer, latest = 0;
  const say = (k, v) => v && typeof v === "object" ? `${k.replace(/_/g, " ")} from "${v.from}" to "${v.to}"` : v === true ? k : v === false ? "" : `${k.replace(/_/g, " ")}: ${v}`;
  async function load() {
    const run = ++latest, data = await api(`audit?page=${page}&q=${encodeURIComponent($("#q").value)}`);
    if (run !== latest || !current()) return;
    render($("#results"), html`<div class="card"><table class="list"><thead><tr><th>When</th><th>Who</th><th>What</th><th>Details</th></tr></thead><tbody>${data.rows.map((r) => html`<tr><td style="white-space:nowrap">${r.time}<small>${r.ip}</small></td><td>${r.actor}<small>${r.actor_code}</small></td>
      <td class="full">${r.action}<small>${r.doc_number}</small></td><td class="full" style="overflow-wrap:anywhere">${Object.entries(r.detail).map(([k, v]) => say(k, v)).filter(Boolean).join("; ")}</td></tr>`)}</tbody></table></div>
      <div class="pager"><span class="soft">${data.count} ${data.count === 1 ? "entry" : "entries"}</span>${data.pages > 1 && html`<button data-page="${page - 1}" ${page <= 1 && "disabled"}>Newer</button><span>${page} of ${data.pages}</span><button data-page="${page + 1}" ${page >= data.pages && "disabled"}>Older</button>`}</div>`);
  }
  $("#q").oninput = () => { page = 1; clearTimeout(timer); timer = setTimeout(load, 200); };
  $("#results").onclick = (e) => { if (e.target.dataset.page) { page = +e.target.dataset.page; load(); } };
  $("#check").onclick = async (e) => {
    e.target.disabled = true;
    try {
      const r = await api("integrity", {});
      render($("#verdict"), r.problems.length ? html`<div class="error" style="margin-bottom:18px"><b>${r.problems.length} problems found</b>${r.problems.map((p) => html`<p>${p}</p>`)}</div>`
        : html`<p class="notice" style="margin-bottom:18px">All ${r.documents} documents and the full audit log match their original records.</p>`);
    } catch (err) { toast(err.message); }
    e.target.disabled = false;
  };
  await load();
}

// ---------------------------------------------------------------- settings
async function settingsPage(arg, current) {
  const data = await api("settings"), s = data.settings;
  if (!current()) return;
  const field = (name, label, extra = "") => html`<label>${label} <input name="${name}" value="${s[name]}" ${extra}></label>`;
  const area = (name, label) => html`<label>${label} <textarea name="${name}" rows="2">${s[name]}</textarea></label>`;
  const tick = (name, label) => html`<label class="check"><input type="checkbox" name="${name}" ${s[name] && "checked"}> ${label}</label>`;
  const options = (list, chosen) => list.map((v) => html`<option ${v === chosen && "selected"}>${v}</option>`);
  render(view, html`<form><div class="head"><h1>Settings</h1></div><div class="settings"><div class="cards">
    <div class="group card"><h2>Business details</h2>${field("business_name", "Business name", html`required maxlength="80"`)}${area("address", "Address")}
      <div class="two">${field("phone", "Phone")}${field("email", "Email", html`type="email"`)}</div><div class="two">${field("website", "Website")}${field("tax_id", "Tax ID")}</div>${field("cac_number", "CAC registration number, printed on every document", html`maxlength="30" placeholder="RC or BN, then the number"`)}
      <div><label>Logo (PNG, JPG or WebP) <input type="file" id="logo" accept="image/png,image/jpeg,image/webp"></label>
      <input type="hidden" name="logo" value="${s.logo}"><p style="margin-top:8px"><button type="button" class="quiet" id="nologo" ${!s.logo && "hidden"}>Remove logo</button></p></div></div>
    <div class="group card"><h2>Document</h2>${field("thank_you", "Closing line on every document", html`maxlength="40"`)}</div>
    <div class="group card"><h2>Warranty</h2><div class="two">${field("warranty_new_months", "Brand-new devices, months", html`inputmode="numeric"`)}${field("warranty_used_days", "Used devices, days", html`inputmode="numeric"`)}</div>
      <label>Terms, one per line, printed on every document <textarea name="warranty_terms" rows="11">${s.warranty_terms}</textarea></label>
      <p class="soft">Start a line with a short heading and a colon. The warranty periods are added for you. Changes apply to new documents only.</p>
      ${tick("require_signature", "A customer signature is required on every device receipt")}</div>
    <div class="group card"><h2>Money</h2><div class="two"><label>Currency <select name="currency">${options(data.currencies, s.currency)}</select></label><label>Timezone <select name="timezone">${options(data.timezones, s.timezone)}</select></label></div>
      <div class="two">${field("tax_label", "Tax name", html`maxlength="12"`)}${field("tax_rate", "Tax rate, %", html`inputmode="decimal"`)}</div></div>
    <div class="group card"><h2>Invoices</h2>
      ${area("payment_other", "Other ways to pay")}${area("terms", "Terms")}${field("due_days", "Days until an invoice is due", html`inputmode="numeric"`)}</div>
    <div class="group card"><h2>Numbering</h2><p class="soft">Raise these if you are continuing from an existing book. They can never go down.</p><div class="two">
      <label>Next receipt number <input name="n_receipt" inputmode="numeric" value="${data.counters.receipt}"></label><label>Next invoice number <input name="n_invoice" inputmode="numeric" value="${data.counters.invoice}"></label></div></div>
    <div class="group card"><h2>Your alerts</h2><p class="soft">Every sale shows in this app at once. These also reach you when it is closed.</p><div id="push"></div>
      ${!data.email.ready && html`<p class="notice">Email is not connected yet. Add your mail server details to the .env file on the server, then restart.</p>`}
      ${field("owner_email", "Send alerts to", html`type="email"`)}${tick("notify_email", "Email me when anything is issued or voided")}
      ${data.email.ready && html`<p><button type="button" id="test">Send a test email</button></p>`}
      ${field("webhook_url", "Webhook address (Slack, Discord, Zapier, Make)", html`placeholder="https://"`)}
      <details><summary>Webhook signing key</summary><p class="soft" style="overflow-wrap:anywhere;margin-top:8px">Each alert carries an X-Desk-Signature header: sha256= and the HMAC-SHA256 of the body using this key. <br>${data.webhook_key}</p></details></div>
    <div class="group card"><h2>Staff permissions</h2>${tick("staff_can_void", "Staff can void their own documents, with a reason")}</div>
    ${!data.public && html`<div class="group card"><h2>Links to customers</h2><p class="notice">Share links and QR codes point to ${data.base_url}. Customers can only open them once the app is on a public https:// address, set as BASE_URL on the server.</p></div>`}
    <div class="savebar card"><div class="actions"><button class="primary">Save settings</button></div></div></div>
    <div class="preview"><div class="actions"><button type="button" data-kind="invoice">Preview invoice</button><button type="button" data-kind="receipt">Preview receipt</button></div><iframe title="Template preview" hidden></iframe></div></div></form>`);
  drawPush($("#push", view));
  const form = $("form", view), frame = $("iframe", view);
  let kind = "invoice", url, timer, latest = 0;
  const collect = () => {
    const v = Object.fromEntries(new FormData(form));

    for (const k of ["notify_email", "staff_can_void", "require_signature"]) v[k] = form.elements[k].checked;
    v.counters = { receipt: v.n_receipt, invoice: v.n_invoice };
    return v;
  };
  async function draw(open) {
    const run = ++latest;
    try {
      const blob = await api("settings/preview", { ...collect(), kind }, true);
      if (run !== latest || !current()) return;
      if (open && matchMedia("(max-width: 860px)").matches) { showPdf(blob); return; }
      if (url) URL.revokeObjectURL(url);
      url = URL.createObjectURL(blob);
      frame.src = url + "#toolbar=0&navpanes=0&view=FitH"; frame.hidden = false;
    } catch (e) { if (open) toast(e.message); }
  }
  form.addEventListener("input", (e) => { if (e.target.id !== "logo") { clearTimeout(timer); timer = setTimeout(draw, 700); } });
  $$("[data-kind]", form).forEach((b) => { b.onclick = () => { kind = b.dataset.kind; draw(true); }; });
  $("#logo").onchange = async (e) => {
    const file = e.target.files[0];
    if (!file) return;
    if (file.size > 2_000_000) { toast("Use an image under 2 MB."); e.target.value = ""; return; }
    const data64 = await new Promise((ok, no) => { const r = new FileReader(); r.onload = () => ok(r.result.split(",")[1]); r.onerror = no; r.readAsDataURL(file); });
    try { form.logo.value = (await api("settings/logo", { data: data64 })).logo; $("#nologo").hidden = false; toast("Logo added. Save settings to use it."); draw(); }
    catch (err) { toast(err.message); }
  };
  $("#nologo").onclick = (e) => { form.logo.value = ""; $("#logo").value = ""; e.target.hidden = true; draw(); };
  if ($("#test")) $("#test").onclick = async (e) => {
    e.target.disabled = true;
    try { await api("settings/test-email", { to: form.owner_email.value }); toast("Test email sent"); } catch (err) { toast(err.message); }
    e.target.disabled = false;
  };
  onSubmit(form, async () => {
    await api("settings", collect());
    business = (await api("session")).business;
    drawBar("settings"); toast("Settings saved");
  });
  draw();
}

// ---------------------------------------------------------------- start
try {
  const s = await api("session");
  me = s.user; business = s.business; zone = s.timezone;
  if (business.name) document.title = business.name;
  if (location.hash.startsWith("#/enter/")) {
    const token = location.hash.split("/")[2];
    history.replaceState(null, "", "#/overview");
    try { me = (await api("enter", { token })).user; } catch (e) { if (!me) { showLogin(); showError($("form", view), e); } }
    if (me) startApp();
  } else if (s.setup_needed) showSetup(s); else if (me) startApp(); else showLogin();
} catch (e) {
  view.className = "narrow";
  render(view, html`<section class="card pad"><h1>The receipt system is not reachable</h1><p class="stack">${e.message}</p></section>`);
}
