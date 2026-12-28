const $ = (id) => document.getElementById(id);

async function check(code) {
  const out = $("result");
  out.textContent = "Checking…";
  let data;
  try {
    const res = await fetch("/api/verify/" + encodeURIComponent(code));
    data = await res.json();
    if (!res.ok) throw new Error(data.error);
  } catch (e) {
    out.textContent = e.message || "The check could not be completed. Try again.";
    return;
  }
  out.replaceChildren();
  const add = (tag, text, cls) => {
    const el = document.createElement(tag);
    el.textContent = text;
    if (cls) el.className = cls;
    out.append(el);
    return el;
  };
  const f = data.found;
  if (!f) {
    add("p", "No document has this code", "verdict bad");
    add("p", `Check each character against the printed code. If it matches, ${data.business || "this business"} did not issue the document you have.`);
    return;
  }
  add("p", f.void ? "Voided. No longer valid" : `Genuine. Issued by ${f.business}`, "verdict " + (f.void ? "bad" : "good"));
  const dl = add("dl", "", "facts");
  const rows = [[f.type, f.number], ["Amount", f.amount], ["Customer", f.customer], ...f.devices.map((d) => ["Device", `${d.model}, ${d.identity}. ${d.warranty}`]), ["Issued by", f.issued_by], ["Issued", f.time]];
  for (const [k, v] of rows) {
    const row = document.createElement("div"), dt = document.createElement("dt"), dd = document.createElement("dd");
    dt.textContent = k; dd.textContent = v;
    row.append(dt, dd); dl.append(row);
  }
  add("p", "Compare these details with the document you have. If anything differs, the copy was altered.", "soft");
}

$("form").addEventListener("submit", (e) => {
  e.preventDefault();
  const code = $("code").value.trim();
  if (code) { history.replaceState(null, "", "/v/" + encodeURIComponent(code)); check(code); }
});
const given = decodeURIComponent(location.pathname.split("/")[2] || "");
if (given) { $("code").value = given; check(given); }
