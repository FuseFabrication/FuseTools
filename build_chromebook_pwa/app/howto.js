// Adds the "How to" button to a tool page's top bar, like the desktop launcher's header.
// The instructions are the same HOW_TO / READ ME text file the desktop tools use.
(function () {
  const id = document.currentScript.dataset.tool || new URLSearchParams(location.search).get("tool");
  const css = "#fuse-how{position:fixed;inset:0;background:rgba(0,0,0,.6);display:none;align-items:center;justify-content:center;z-index:99}" +
    "#fuse-how .b{background:var(--card);border:1px solid #2a3544;border-radius:10px;width:min(820px,92vw);max-height:84vh;display:flex;flex-direction:column}" +
    "#fuse-how .h{display:flex;justify-content:space-between;align-items:center;padding:10px 14px;border-bottom:1px solid #2a3544;font-weight:600}" +
    "#fuse-how pre{margin:0;padding:14px;overflow:auto;white-space:pre-wrap;font:13px/1.45 Consolas,monospace;color:var(--text)}";
  fetch("tools.json").then(r => r.json()).then(tools => {
    const t = tools.find(x => x.id === id);
    const hdr = document.querySelector("header");
    if (!t || !t.howto || !hdr) return;
    const st = document.createElement("style"); st.textContent = css; document.head.appendChild(st);
    const box = document.createElement("div"); box.id = "fuse-how";
    box.innerHTML = '<div class="b"><div class="h"><span></span><button class="btn">Close</button></div><pre>Loading...</pre></div>';
    box.querySelector("span").textContent = "How to use: " + t.name;
    document.body.appendChild(box);
    const show = on => { box.style.display = on ? "flex" : "none"; };
    box.onclick = e => { if (e.target === box) show(false); };
    box.querySelector("button").onclick = () => show(false);
    document.addEventListener("keydown", e => { if (e.key === "Escape") show(false); });
    let loaded = false;
    const btn = document.createElement("button"); btn.className = "btn"; btn.textContent = "How to";
    btn.style.marginLeft = "auto";
    btn.onclick = () => {
      show(true);
      if (!loaded) fetch(t.howto).then(r => r.text()).then(x => { loaded = true; box.querySelector("pre").textContent = x; })
        .catch(() => { box.querySelector("pre").textContent = "Could not load the instructions."; });
    };
    hdr.appendChild(btn);
  });
})();
