// Camera barcode reader. Phone boxes and the *#06# screen show the IMEI and serial number as Code 128 barcodes.
// Phones with a built-in reader use it; everything else (iPhone, Windows) uses the small Code 128 reader below.
const PATTERNS = ("212222 222122 222221 121223 121322 131222 122213 122312 132212 221213 221312 231212 112232 122132 122231 113222 123122 123221 223211 221132 221231 213212 223112 312131 311222 321122 321221 312212 322112 322211 212123 212321 232121 111323 131123 131321 112313 132113 132311 211313 231113 231311 112133 112331 132131 113123 113321 133121 313121 211331 231131 213113 213311 213131" +
  " 311123 311321 331121 312113 312311 332111 314111 221411 431111 111224 111422 121124 121421 141122 141221 112214 112412 122114 122411 142112 142211 241211 221114 413111 241112 134111 111242 121142 121241 114212 124112 124211 411212 421112 421211 212141 214121 412121 111143 111341 131141 114113 114311 411113 411311 113141 114131 311141 411131 211412 211214 211232 2331112").split(" ").map((p) => [...p].map(Number));

function readSymbol(runs, at, from, to, module = 0) {
  const wide = PATTERNS[from].length, modules = wide === 7 ? 13 : 11;
  let total = 0;
  for (let i = 0; i < wide; i++) total += runs[at + i];
  if (module && Math.abs(total / modules / module - 1) > 0.16) return -1; // every symbol has the same width
  let best = -1, least = 2.6;
  for (let code = from; code <= to; code++) {
    let off = 0;
    for (let i = 0; i < wide && off < least; i++) off += Math.abs(runs[at + i] * modules / total - PATTERNS[code][i]);
    if (off < least) { least = off; best = code; }
  }
  return best;
}

function spell(set, codes) {
  let text = "", shift = "";
  for (const code of codes) {
    const now = shift || set;
    shift = "";
    if (now === "C") {
      if (code < 100) text += String(code).padStart(2, "0"); else if (code === 100) set = "B"; else if (code === 101) set = "A";
    } else if (code < 96) text += String.fromCharCode(now === "A" && code >= 64 ? code - 64 : code + 32);
    else if (code === 98) shift = now === "A" ? "B" : "A";
    else if (code === 99) set = "C";
    else if (code === 100 && now === "A") set = "B";
    else if (code === 101 && now === "B") set = "A";
  }
  return text;
}

// runs: bar and space widths in turn, starting with a space.
export function decodeRuns(runs) {
  for (let start = 1; start + 25 < runs.length; start += 2) {
    const first = readSymbol(runs, start, 103, 105);
    const bars = runs[start] + runs[start + 1] + runs[start + 2] + runs[start + 3] + runs[start + 4] + runs[start + 5];
    if (first < 0 || runs[start - 1] < bars / 11 * 2.5) continue; // a barcode has clear space before it
    const codes = [], module = bars / 11;
    for (let at = start + 6; at + 6 < runs.length; at += 6) {
      if (codes.length > 1 && readSymbol(runs, at, 106, 106, module) === 106) {
        const check = codes.pop();
        if (codes.reduce((sum, code, n) => sum + code * (n + 1), first) % 103 === check) return spell("ABC"[first - 103], codes);
        codes.push(check); // it only looked like the end
      }
      const code = readSymbol(runs, at, 0, 102, module);
      if (code < 0) break;
      codes.push(code);
    }
  }
  return "";
}

// Splits a line of grey values into bar and space widths. The cut-off follows the light and dark nearby, so shadows
// do not matter, and each edge is placed between pixels, so narrow bars keep their true width.
function runsOf(line) {
  const n = line.length, reach = Math.max(10, Math.round(n / 50)), step = Math.max(2, reach >> 2), low = [], high = [];
  for (let a = 0; a < n; a += step) {
    let min = 255, max = 0;
    for (let i = Math.max(0, a - reach); i < Math.min(n, a + step + reach); i++) { if (line[i] < min) min = line[i]; if (line[i] > max) max = line[i]; }
    low.push(min); high.push(max);
  }
  const level = (i) => { const k = Math.floor(i / step); return high[k] - low[k] < 36 ? 1 : line[i] - (high[k] + low[k]) / 2; };
  const runs = [];
  let from = 0, before = level(0);
  if (before < 0) runs.push(0);
  for (let i = 1; i < n; i++) {
    const now = level(i);
    if (now < 0 !== before < 0) { const edge = i - 1 + before / (before - now); runs.push(edge - from); from = edge; }
    before = now;
  }
  runs.push(n - from);
  return runs;
}

export function decodeImage({ data, width, height }) {
  const grey = (x, y) => { const i = (y * width + x) * 4; return data[i] * 0.3 + data[i + 1] * 0.59 + data[i + 2] * 0.11; };
  for (const across of [true, false]) {
    const long = across ? width : height, short = across ? height : width;
    for (let k = 0; k < 25; k++) {
      const at = Math.round(short * (0.5 + (k % 2 ? 1 : -1) * Math.ceil(k / 2) * 0.036)), line = new Float32Array(long);
      for (let i = 0; i < long; i++) for (let d = -3; d < 4; d++) line[i] += (across ? grey(i, at + d) : grey(at + d, i)) / 7;
      const runs = runsOf(line), text = decodeRuns(runs) || decodeRuns(runs.length % 2 ? [...runs].reverse() : [...runs, 0].reverse());
      if (text) return text;
    }
  }
  return "";
}

// Opens the camera and resolves with the first barcode that accept() turns into a value, or "" if closed.
export async function scan(title, accept) {
  if (!navigator.mediaDevices?.getUserMedia) throw new Error("The camera only works when the app is opened on its https address, or on the computer it runs on.");
  let stream;
  try { stream = await navigator.mediaDevices.getUserMedia({ audio: false, video: { facingMode: { ideal: "environment" }, width: { ideal: 1920 }, height: { ideal: 1080 } } }); }
  catch (e) { throw new Error(e.name === "NotFoundError" ? "This device has no camera. Type the number, or plug in a barcode scanner." : "The camera is blocked. Allow it for this site in your browser, then try again."); }
  const box = document.createElement("dialog"), video = document.createElement("video"), canvas = document.createElement("canvas");
  box.className = "scanner";
  box.innerHTML = '<h2></h2><div class="lens"></div><p>Hold the barcode flat across the line, close enough to fill the picture.</p><div class="actions"><button type="button">Cancel</button></div>';
  box.querySelector("h2").textContent = title;
  video.playsInline = video.muted = true;
  video.srcObject = stream;
  box.querySelector(".lens").append(video);
  document.body.append(box);
  box.showModal();
  let native = null;
  if ("BarcodeDetector" in window) try { if ((await BarcodeDetector.getSupportedFormats()).includes("code_128")) native = new BarcodeDetector(); } catch { /* use our own reader */ }
  await video.play().catch(() => {});
  const pen = canvas.getContext("2d", { willReadFrequently: true });
  return new Promise((done) => {
    let open = true, seen = "";
    const finish = (value) => { if (!open) return; open = false; stream.getTracks().forEach((t) => t.stop()); if (box.open) box.close(); box.remove(); done(value); };
    box.querySelector("button").onclick = () => finish("");
    box.addEventListener("close", () => finish(""));
    const look = async () => {
      if (!open) return;
      if (video.videoWidth) {
        const found = native ? (await native.detect(video).catch(() => [])).map((c) => c.rawValue) : [];
        if (!found.length) {
          const k = Math.min(1, 1600 / video.videoWidth);
          canvas.width = video.videoWidth * k; canvas.height = video.videoHeight * k;
          pen.drawImage(video, 0, 0, canvas.width, canvas.height);
          found.push(decodeImage(pen.getImageData(0, 0, canvas.width, canvas.height)));
        }
        const value = found.map((raw) => raw && accept(raw.trim())).find(Boolean);
        if (value && value === seen) return finish(value); // the same answer twice in a row
        if (value) seen = value;
      }
      setTimeout(look, 90);
    };
    look();
  });
}
