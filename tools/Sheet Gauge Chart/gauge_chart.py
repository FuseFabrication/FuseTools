#!/usr/bin/env python3
"""Sheet Gauge Chart - gauge to thickness for carbon steel, stainless, aluminum and galvanized.
Runs a small local page; nothing is sent anywhere.
"""
TITLE = "Sheet Gauge Chart"

PAGE = r'''<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Sheet Gauge Chart</title>
<style>
:root{--bg:#0f1419;--card:#1a212b;--ink:#e8edf2;--mut:#8b98a8;--line:#2c3745;--acc:#e8590c}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);font:15px/1.45 "Segoe UI",system-ui,sans-serif}
main{max-width:900px;margin:0 auto;padding:24px 16px 60px}h1{font-size:24px;margin:0 0 2px}.sub{color:var(--mut);margin:0 0 16px}
.card{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:14px 16px;margin-bottom:14px}
.tabs{display:flex;flex-wrap:wrap;gap:6px;margin-bottom:12px}
.tabs button,.seg button{background:var(--card);color:var(--ink);border:1px solid var(--line);border-radius:8px;padding:8px 16px;font:600 14px inherit;font-family:inherit;cursor:pointer}
.tabs button.on,.seg button.on{background:var(--acc);border-color:var(--acc);color:#fff}
.row{display:flex;flex-wrap:wrap;gap:10px;align-items:center}
input,select{background:#0f1419;color:var(--ink);border:1px solid var(--line);border-radius:6px;padding:8px 10px;font:inherit}
input[type=text],input[type=number]{width:170px}
table{border-collapse:collapse;width:100%}th,td{text-align:left;padding:6px 10px;border-bottom:1px solid var(--line);font-variant-numeric:tabular-nums}
th{color:var(--mut);font-size:12px;text-transform:uppercase;letter-spacing:.04em;position:sticky;top:64px;background:var(--card)}
th.s{cursor:pointer}tr.hit td{background:#3a2314;color:#fff;font-weight:700}tr.near td{background:#2b1b12}
.mut{color:var(--mut)}.note{color:var(--mut);font-size:13px;margin-top:12px}
</style></head><body><main>
<h1>Sheet Gauge Chart</h1><p class="sub">Gauge to thickness for carbon steel, stainless, aluminum and galvanized sheet.</p>
<div class="card"><div class="tabs" id="tabs"></div>
<div class="row"><label>Find the nearest gauge to a thickness:</label>
<input id="q" type="number" step="any" placeholder="e.g. 0.105 or 2.5">
<select id="u"><option value="in">inches</option><option value="mm">mm</option></select><span id="res" class="mut"></span></div></div>
<div class="card"><table id="t"></table>
<p class="note" id="n"></p></div>
</main><script>
const G={
"Carbon steel":{n:"Manufacturers' Standard Gauge (hot/cold rolled sheet).",d:{3:.2391,4:.2242,5:.2092,6:.1943,7:.1793,8:.1644,9:.1495,10:.1345,11:.1196,12:.1046,13:.0897,14:.0747,15:.0673,16:.0598,17:.0538,18:.0478,19:.0418,20:.0359,21:.0329,22:.0299,23:.0269,24:.0239,25:.0209,26:.0179,27:.0164,28:.0149,29:.0135,30:.0120,31:.0105,32:.0097,33:.0090,34:.0082,35:.0075,36:.0067}},
"Stainless":{n:"Standard stainless sheet gauge.",d:{7:.1875,8:.1719,9:.1563,10:.1406,11:.1250,12:.1094,13:.0938,14:.0781,15:.0703,16:.0625,17:.0563,18:.0500,19:.0438,20:.0375,21:.0344,22:.0312,23:.0281,24:.0250,25:.0219,26:.0188,27:.0172,28:.0156,29:.0141,30:.0125}},
"Aluminum":{n:"Brown & Sharpe (American Wire) gauge.",d:{3:.2294,4:.2043,5:.1819,6:.1620,7:.1443,8:.1285,9:.1144,10:.1019,11:.0907,12:.0808,13:.0720,14:.0641,15:.0571,16:.0508,17:.0453,18:.0403,19:.0359,20:.0320,21:.0285,22:.0253,23:.0226,24:.0201,25:.0179,26:.0159,27:.0142,28:.0126,29:.0113,30:.0100}},
"Galvanized":{n:"Galvanized steel gauge (includes the zinc coating).",d:{8:.1681,9:.1532,10:.1382,11:.1233,12:.1084,13:.0934,14:.0785,15:.0710,16:.0635,17:.0575,18:.0516,19:.0456,20:.0396,21:.0366,22:.0336,23:.0306,24:.0276,25:.0247,26:.0217,27:.0202,28:.0187,29:.0172,30:.0157,31:.0142,32:.0134}}};
const names=Object.keys(G).concat(["Compare all"]);let cur=names[0];
const $=s=>document.getElementById(s);
function build(){$('tabs').innerHTML=names.map(n=>`<button class="${n===cur?'on':''}" onclick="cur='${n}';build()">${n}</button>`).join('');
 let h='';
 if(cur==="Compare all"){const all=new Set();Object.values(G).forEach(m=>Object.keys(m.d).forEach(k=>all.add(+k)));
  const gs=[...all].sort((a,b)=>a-b);
  h='<tr><th>Gauge</th>'+Object.keys(G).map(n=>`<th>${n} (in)</th>`).join('')+'</tr>'+
   gs.map(g=>'<tr data-g="'+g+'"><td><b>'+g+'</b></td>'+Object.keys(G).map(n=>'<td>'+(G[n].d[g]!=null?G[n].d[g].toFixed(4):'<span class="mut">&ndash;</span>')+'</td>').join('')+'</tr>').join('');
  $('n').textContent="Thicknesses differ by material for the same gauge number. A dash means that gauge is not normally made in that material.";$('res').textContent='';
 }else{const m=G[cur];
  h='<tr><th>Gauge</th><th>Inches</th><th>Fraction (nearest 1/64)</th><th>mm</th></tr>'+
   Object.keys(m.d).map(Number).sort((a,b)=>a-b).map(g=>{const v=m.d[g];const f=Math.round(v*64);
    return `<tr data-g="${g}"><td><b>${g}</b></td><td>${v.toFixed(4)}</td><td class="mut">${f>0?(f%2?f+'/64':(f%4?f/2+'/32':(f%8?f/4+'/16':(f%16?f/8+'/8':(f%32?f/16+'/4':f/32+'/2'))))):''}</td><td>${(v*25.4).toFixed(3)}</td></tr>`}).join('');
  $('n').textContent=m.n+" Values are nominal: confirm against the supplier or mill certificate for the actual material."}
 $('t').innerHTML=h;find();}
function find(){document.querySelectorAll('#t tr').forEach(r=>r.classList.remove('hit'));
 let v=parseFloat($('q').value);if(!(v>0)){$('res').textContent='';return;}
 if($('u').value==='mm')v/=25.4;
 if(cur==="Compare all"){$('res').textContent='Pick a material tab to find the nearest gauge.';return;}
 let best=null,bd=1e9;for(const g in G[cur].d){const d=Math.abs(G[cur].d[g]-v);if(d<bd){bd=d;best=g;}}
 const row=document.querySelector(`#t tr[data-g="${best}"]`);if(row){row.classList.add('hit');row.scrollIntoView({block:'center'});}
 $('res').textContent=`Nearest: ${best} ga = ${G[cur].d[best].toFixed(4)} in (${bd<0.00005?'exact':'off by '+bd.toFixed(4)+' in'})`;}
$('q').oninput=find;$('u').onchange=find;build();
</script></body></html>'''


def main():
    import socket
    import threading
    import webbrowser
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):
            if self.path.split("?")[0] in ("/", "/index.html"):
                body = PAGE.encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            else:
                self.send_response(404)
                self.end_headers()

    srv = None
    for port in range(8780, 8880):
        try:
            srv = ThreadingHTTPServer(("127.0.0.1", port), Handler)
            break
        except OSError:
            continue
    if srv is None:
        raise RuntimeError("No free port found")
    url = "http://127.0.0.1:%d/" % port
    print(TITLE + " running at " + url, flush=True)
    threading.Timer(0.5, lambda: webbrowser.open(url)).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
