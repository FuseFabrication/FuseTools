#!/usr/bin/env python3
"""Drill Chart - fraction, number, letter and metric drills in decimal order.
Runs a small local page; nothing is sent anywhere.
"""
TITLE = "Drill Chart"

PAGE = r'''<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Drill Chart</title>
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
<h1>Drill Chart</h1><p class="sub">Fraction, number, letter and metric drills in one list, in order of decimal size.</p>
<div class="card"><div class="row"><div class="seg" id="seg"></div>
<input id="s" type="text" placeholder="Search: 1/4, F, #7, 6.5, .25">
<span class="mut">Nearest to</span><input id="q" type="number" step="any" placeholder="size">
<select id="u"><option value="in">inches</option><option value="mm">mm</option></select></div><p class="note" id="res" style="margin:8px 0 0"></p></div>
<div class="card"><table id="t"><thead><tr><th class="s" onclick="flip()">Size</th><th>Type</th><th class="s" onclick="flip()">Inches &#9650;&#9660;</th><th>mm</th></tr></thead><tbody id="b"></tbody></table>
<p class="note">Sorted by inch decimal. Click Inches to reverse the order. Metric sizes are the common stocked drills (inch values converted at 25.4 mm). Check the actual drill if the fit is critical.</p></div>
</main><script>
const $=s=>document.getElementById(s);
const NUM=[.2280,.2210,.2130,.2090,.2055,.2040,.2010,.1990,.1960,.1935,.1910,.1890,.1850,.1820,.1800,.1770,.1730,.1695,.1660,.1610,.1590,.1570,.1540,.1520,.1495,.1470,.1440,.1405,.1360,.1285,.1200,.1160,.1130,.1110,.1100,.1065,.1040,.1015,.0995,.0980,.0960,.0935,.0890,.0860,.0820,.0810,.0785,.0760,.0730,.0700,.0670,.0635,.0595,.0550,.0520,.0465,.0430,.0420,.0410,.0400,.0390,.0380,.0370,.0360,.0350,.0330,.0320,.0310,.0292,.0280,.0260,.0250,.0240,.0225,.0210,.0200,.0180,.0160,.0145,.0135];
const LET=[.234,.238,.242,.246,.250,.257,.261,.266,.272,.277,.281,.290,.295,.302,.316,.323,.332,.339,.348,.358,.368,.377,.386,.397,.404,.413];
const MM=[];for(let i=3;i<=30;i++)MM.push(i/10);
[3.2,3.3,3.4,3.5,3.8,4,4.2,4.5,4.8,5,5.5,6,6.5,6.8,7,7.5,8,8.5,9,9.5,10,10.5,11,11.5,12,13,14,15,16,17,18,19,20,22,24,25].forEach(x=>MM.push(x));
function frac(n){let d=64;while(n%2===0&&d>1){n/=2;d/=2}return d===1?String(n):n+'/'+d}
const rows=[];
for(let n=1;n<=64;n++)rows.push({s:frac(n),t:'Fraction',i:n/64});
NUM.forEach((v,k)=>rows.push({s:'#'+(k+1),t:'Number',i:v}));
LET.forEach((v,k)=>rows.push({s:String.fromCharCode(65+k),t:'Letter',i:v}));
MM.forEach(m=>rows.push({s:(m%1?m.toString():m.toFixed(0))+' mm',t:'Metric',i:m/25.4,mm:m}));
rows.forEach(r=>{if(r.mm==null)r.mm=r.i*25.4});
let asc=true,flt='All',hits=new Set();
const types=['All','Fraction','Number','Letter','Metric'];
$('seg').innerHTML=types.map(x=>`<button data-t="${x}" class="${x===flt?'on':''}" onclick="flt='${x}';draw()">${x}</button>`).join('');
function flip(){asc=!asc;draw()}
function draw(){document.querySelectorAll('#seg button').forEach(b=>b.classList.toggle('on',b.dataset.t===flt));
 const q=$('s').value.trim().toLowerCase().replace(/^#/,'');
 let list=rows.filter(r=>(flt==='All'||r.t===flt));
 if(q)list=list.filter(r=>{const s=r.s.toLowerCase().replace(/^#/,'').replace(' mm','');
   return s===q||s.startsWith(q)||r.i.toFixed(4).includes(q.replace(/^0(?=\.)/,''))||r.mm.toFixed(2).startsWith(q)});
 list.sort((a,b)=>asc?a.i-b.i||a.t.localeCompare(b.t):b.i-a.i||a.t.localeCompare(b.t));
 $('b').innerHTML=list.map(r=>`<tr class="${hits.has(r)?'hit':''}"><td><b>${r.s}</b></td><td class="mut">${r.t}</td><td>${r.i.toFixed(4)}</td><td>${r.mm.toFixed(2)}</td></tr>`).join('');
 const h=document.querySelector('#b tr.hit');if(h)h.scrollIntoView({block:'center'});}
function near(){hits=new Set();let v=parseFloat($('q').value);
 if(!(v>0)){$('res').textContent='';draw();return}
 if($('u').value==='mm')v/=25.4;
 const s=[...rows].sort((a,b)=>Math.abs(a.i-v)-Math.abs(b.i-v));
 s.slice(0,3).forEach(r=>hits.add(r));
 $('res').textContent='Closest: '+s.slice(0,3).map(r=>`${r.s} (${r.i.toFixed(4)} in)`).join(',  ');
 flt='All';$('s').value='';draw();}
$('s').oninput=()=>{hits=new Set();draw()};$('q').oninput=near;$('u').onchange=near;draw();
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
