// Placed inside the tool's page. Sends the page's fetch() calls, downloads and images
// to the Python tool through the parent window instead of a network server.
(function () {
  const call = (m, p, h, b) => parent.fuseCall(m, p, h, b);
  const toBytes = async body => {
    if (body == null) return new Uint8Array(0);
    if (typeof body === "string") return new TextEncoder().encode(body);
    if (body instanceof Uint8Array) return body;
    if (body instanceof ArrayBuffer) return new Uint8Array(body);
    if (body instanceof Blob) return new Uint8Array(await body.arrayBuffer());
    if (body instanceof URLSearchParams) return new TextEncoder().encode(body.toString());
    return new Uint8Array(await new Response(body).arrayBuffer());
  };
  const isLocal = u => { try { const x = new URL(u, "http://fuse.local/"); return x.origin === "http://fuse.local" || x.origin === location.origin; } catch (e) { return false; } };
  const pathOf = u => { const x = new URL(u, "http://fuse.local/"); return x.pathname + x.search; };
  const realFetch = window.fetch.bind(window);
  window.fetch = async function (input, init) {
    init = init || {};
    const url = typeof input === "string" ? input : input.url;
    if (!isLocal(url)) return realFetch(input, init);
    const method = (init.method || (input.method) || "GET").toUpperCase();
    const headers = {};
    new Headers(init.headers || (input.headers) || {}).forEach((v, k) => headers[k] = v);
    const body = method === "GET" || method === "HEAD" ? null : await toBytes(init.body);
    const r = await call(method, pathOf(url), headers, body);
    const nb = r.status === 204 || r.status === 304 ? null : r.body;
    return new Response(nb, { status: r.status, headers: r.headers });
  };
  const nameFrom = (r, p) => {
    const cd = r.headers["Content-Disposition"] || ""; const m = /filename\*?=(?:UTF-8'')?"?([^";]+)"?/i.exec(cd);
    return m ? decodeURIComponent(m[1]) : decodeURIComponent(p.split("?")[0].split("/").pop() || "download");
  };
  const save = (blob, name) => { const a = document.createElement("a"); a.href = URL.createObjectURL(blob); a.download = name; document.body.appendChild(a); a.dataset.fuseDone = "1"; a.click(); setTimeout(() => { URL.revokeObjectURL(a.href); a.remove(); }, 60000); };
  // Links to files made by the tool (e.g. /dl/1/file.pdf): fetch from Python on click, then save.
  document.addEventListener("click", async e => {
    const a = e.target.closest && e.target.closest("a[href]");
    if (!a || a.dataset.fuseDone) return;
    const href = a.getAttribute("href");
    if (!href || href.startsWith("#") || href.startsWith("blob:") || href.startsWith("javascript:") || !isLocal(href)) return;
    e.preventDefault();
    const p = pathOf(href);
    const r = await call("GET", p, {}, null);
    save(new Blob([r.body], { type: r.headers["Content-Type"] || "application/octet-stream" }), a.getAttribute("download") || nameFrom(r, p));
  }, true);
  // Images served by the tool (e.g. /out/sheet1.png): load through Python.
  const fixImgs = root => root.querySelectorAll && root.querySelectorAll("img[src^='/']").forEach(async img => {
    if (img.dataset.fuse) return; img.dataset.fuse = "1";
    const r = await call("GET", pathOf(img.getAttribute("src")), {}, null);
    img.src = URL.createObjectURL(new Blob([r.body], { type: r.headers["Content-Type"] || "image/png" }));
  });
  new MutationObserver(ms => ms.forEach(m => m.addedNodes.forEach(n => n.nodeType === 1 && (n.tagName === "IMG" ? fixImgs(n.parentNode) : fixImgs(n))))).observe(document, { childList: true, subtree: true });
  window.addEventListener("DOMContentLoaded", () => fixImgs(document));
  // The browser cannot open folders on the computer: hide "Open folder" style buttons.
  // (Files are saved with the download links instead.)
  const FOLDER = /^\s*((open|show|reveal)\b[^.]{0,30}\b(folder|explorer)\b|save\b[^.]{0,25}\bto folder\b)/i;
  const hideFolder = root => root.querySelectorAll && root.querySelectorAll("button, a, label").forEach(el => {
    const t = (el.textContent || "").trim();
    if (t.length > 50 || !FOLDER.test(t) || el.dataset.fuseHid) return;
    el.dataset.fuseHid = "1"; el.style.display = "none";
    el.querySelectorAll("input[type=checkbox]").forEach(c => c.checked = false);
  });
  new MutationObserver(ms => ms.forEach(m => m.addedNodes.forEach(n => n.nodeType === 1 && hideFolder(n.parentNode || n)))).observe(document, { childList: true, subtree: true });
  window.addEventListener("DOMContentLoaded", () => hideFolder(document));
})();
