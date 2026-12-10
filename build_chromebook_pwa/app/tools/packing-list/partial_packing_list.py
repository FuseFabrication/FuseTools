#!/usr/bin/env python3
"""Partial Packing List - type in the fields, get a Fuse Fabrication packing list PDF.
Runs a small local page; nothing is sent anywhere. No AI.
"""
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
TITLE = "Partial Packing List"

PAGE = r'''<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Partial Packing List</title>
<style>
:root{--bg:#0f1419;--card:#1a212b;--ink:#e8edf2;--mut:#8b98a8;--line:#2c3745;--acc:#e8590c}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);font:15px/1.45 "Segoe UI",system-ui,sans-serif}
main{max-width:1000px;margin:0 auto;padding:24px 16px 60px}h1{font-size:24px;margin:0 0 2px}.sub{color:var(--mut);margin:0 0 16px}
.card{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:14px 16px;margin-bottom:14px}
h2{font-size:13px;text-transform:uppercase;letter-spacing:.06em;color:var(--mut);margin:0 0 10px}
.g{display:grid;gap:10px 14px}.g2{grid-template-columns:1fr 1fr}.g4{grid-template-columns:repeat(4,1fr)}.g5{grid-template-columns:repeat(5,1fr)}.g9{grid-template-columns:repeat(9,1fr)}
@media(max-width:760px){.g2,.g4,.g5,.g9{grid-template-columns:1fr 1fr}}
label{display:block;color:var(--mut);font-size:12px;margin-bottom:3px}
input,textarea{width:100%;background:#0f1419;color:var(--ink);border:1px solid var(--line);border-radius:6px;padding:8px 10px;font:inherit}
input:focus,textarea:focus{outline:2px solid var(--acc);outline-offset:-1px}
textarea{resize:vertical;min-height:84px}
.btn{background:var(--card);color:var(--ink);border:2px solid var(--acc);border-radius:8px;padding:9px 18px;font-family:inherit;font-size:14px;font-weight:600;line-height:1.4;display:inline-block;cursor:pointer;box-shadow:0 3px 0 #7a2f06,0 4px 8px rgba(0,0,0,.5);transition:transform .05s,box-shadow .05s}
.btn:active{transform:translateY(2px);box-shadow:0 1px 0 #7a2f06}
.btn.main{background:var(--acc);color:#fff}
.btn:disabled{opacity:.5;cursor:default}
.row{display:flex;gap:12px;align-items:center;flex-wrap:wrap}.mut{color:var(--mut);font-size:13px}
.err{color:#ff8a80;font-weight:600}.ok{color:#8bd48b}
#frame{width:100%;height:760px;border:1px solid var(--line);border-radius:8px;background:#fff;display:none;margin-top:12px}
</style></head><body><main>
<h1>Partial Packing List</h1><p class="sub">Type in the fields and make a Fuse Fabrication packing list PDF. Nothing is sent anywhere.</p>

<div class="card"><h2>Bill to / Ship to</h2><div class="g g2">
<div><label>Bill To (one line each: name, street, city/state/zip, country)</label><textarea id="billto" placeholder="Customer name&#10;Street&#10;City, ST 00000&#10;United States"></textarea></div>
<div><label>Ship To</label><textarea id="shipto" placeholder="Customer name&#10;Street&#10;City, ST 00000&#10;United States"></textarea></div></div></div>

<div class="card"><h2>Shipment</h2><div class="g g4">
<div><label>Shipment No</label><input id="shipno" readonly tabindex="-1" title="Assigned automatically" style="opacity:.85;cursor:default;font-weight:600;letter-spacing:1px"></div>
<div><label>Shipment Date</label><input id="shipdate"></div>
<div><label>Ship Via</label><input id="shipvia"></div>
<div><label>Terms</label><input id="terms"></div>
<div><label>Customer Contact</label><input id="contact"></div>
<div><label>Phone</label><input id="phone"></div>
<div><label>PO Number</label><input id="ponum"></div>
<div><label>Order Number</label><input id="ordernum"></div>
<div><label>Order Date</label><input id="orderdate"></div></div></div>

<div id="items"></div>
<div class="row" style="margin:0 0 16px"><button class="btn" id="add">+ Add line item</button>
<span class="mut">Each line item has its own description. Put the part list in the description; the Note below is for the whole packing list.</span></div>

<div class="card"><h2>Note</h2><label>Printed once under the last line item (applies to the whole packing list)</label>
<textarea id="note" style="min-height:70px" placeholder="Note: Partial Shipment. Powder Coated parts to follow"></textarea></div>

<div class="row"><button class="btn main" id="go">Make PDF</button>
<a class="btn" id="dl" style="display:none;text-decoration:none">Download PDF</a><button class="btn" id="clr">Clear all</button>
<span id="msg" class="mut"></span></div>
<iframe id="frame"></iframe>
</main><script>
const $=s=>document.getElementById(s);
const F=["billto","shipto","shipno","shipdate","shipvia","terms","contact","phone","ponum","ordernum","orderdate","note"];
const IF=[["item","Item"],["open","Open"],["shipped","Shipped"],["backord","Back Ord"],["canceled","Canceled"],["unit","Unit"],["revision","Revision"],["jobnum","Job Number"]];
function today(){const d=new Date();return String(d.getMonth()+1).padStart(2,'0')+'/'+String(d.getDate()).padStart(2,'0')+'/'+String(d.getFullYear()).slice(2)}
$('shipdate').value=today();
function newShipNo(){const r=new Uint32Array(5);crypto.getRandomValues(r);const L='ABCDEFGHIJKLMNOPQRSTUVWXYZ';return L[r[0]%26]+L[r[1]%26]+String(r[2]%10)+String(r[3]%10)+String(r[4]%10)}
$('shipno').value=newShipNo();
const blank=()=>({item:'',open:'',shipped:'',backord:'',canceled:'',unit:'EA',revision:'',jobnum:'',description:''});
let items=[blank()];
function esc(v){return String(v).replace(/&/g,'&amp;').replace(/"/g,'&quot;').replace(/</g,'&lt;')}
function parts(text){const out=[];text.split(/\r?\n/).forEach(l=>{const s=l.trim();if(!s)return;
 const b=(s.includes('\t')?s.split('\t'):s.includes(',')?s.split(','):(s.includes(' ')?[s.slice(0,s.lastIndexOf(' ')),s.slice(s.lastIndexOf(' ')+1)]:[s])).map(x=>x.trim()).filter(x=>x);
 out.push([b[0],b.length>1?b[b.length-1].replace(/\.0$/,''):'']);});return out}
function draw(){
 $('items').innerHTML=items.map((it,n)=>`<div class="card"><div class="row" style="justify-content:space-between;margin-bottom:8px">
  <h2 style="margin:0">Line item ${n+1}</h2>${items.length>1?`<button class="btn" data-rm="${n}">Remove</button>`:''}</div>
  <div class="g g9">${IF.map(([k,l])=>`<div><label>${l}</label><input data-n="${n}" data-k="${k}" value="${esc(it[k])}"></div>`).join('')}</div>
  <div style="margin-top:10px"><label>Description (several lines are fine; it wraps by itself and continues onto the next page)</label>
  <textarea data-n="${n}" data-k="description" style="min-height:130px" placeholder="698143 - COLLIER- SHEET METAL Galvannealed&#10;Item numbers:&#10;- (4 pcs) 504-001L&#10;Note: Partial Shipment. Powder Coated parts to follow">${esc(it.description)}</textarea></div>
  <details style="margin-top:8px"><summary class="mut" style="cursor:pointer">Paste a parts list (part number, then quantity) to add to the description</summary>
  <textarea id="pp${n}" style="min-height:90px;font-family:Consolas,monospace;margin-top:6px" placeholder="504-001L&#9;4&#10;504-001R&#9;4&#10;527-012&#9;1"></textarea>
  <div class="row" style="margin-top:6px"><button class="btn" data-addp="${n}">Add to description</button><span class="mut" id="pc${n}"></span></div></details></div>`).join('');
 document.querySelectorAll('#items [data-k]').forEach(e=>e.oninput=()=>{items[+e.dataset.n][e.dataset.k]=e.value});
 document.querySelectorAll('[data-rm]').forEach(b=>b.onclick=()=>{items.splice(+b.dataset.rm,1);draw()});
 document.querySelectorAll('[data-addp]').forEach(b=>b.onclick=()=>{const n=+b.dataset.addp,P=parts($('pp'+n).value);
  if(!P.length){$('pc'+n).textContent='Paste part numbers first.';return}
  const noq=P.filter(x=>!x[1]).length;
  let d=items[n].description.replace(/\s+$/,'');
  const add=(/Item numbers:/i.test(d)?[]:['Item numbers:']).concat(P.map(x=>'- '+(x[1]?'('+x[1]+' pcs) ':'')+x[0]));
  items[n].description=(d?d+'\n':'')+add.join('\n');draw();
  if(noq)$('pc'+n).innerHTML='<span class="err">'+noq+' part'+(noq>1?'s':'')+' had no quantity</span>';});}
$('add').onclick=()=>{items.push(blank());draw();const c=document.querySelectorAll('#items .card');c[c.length-1].scrollIntoView({behavior:'smooth'})};
draw();
let url=null;
$('go').onclick=async()=>{
 const d={items:items};F.forEach(k=>d[k]=$(k).value);
 $('msg').className='mut';$('msg').textContent='Making PDF...';$('go').disabled=true;
 try{const r=await fetch('/make',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(d)});
  if(!r.ok){let e='Could not make the PDF.';try{e=(await r.json()).error||e}catch(x){}throw new Error(e)}
  const b=await r.blob();if(url)URL.revokeObjectURL(url);url=URL.createObjectURL(b);
  const name='Packing List '+($('shipno').value.trim()||'draft').replace(/[\\/:*?"<>|]/g,'_')+'.pdf';
  $('dl').href=url;$('dl').download=name;$('dl').style.display='';
  $('frame').src=url;$('frame').style.display='block';
  $('msg').className='ok';$('msg').textContent='Done: '+name;
 }catch(e){$('msg').className='err';$('msg').textContent=e.message}
 $('go').disabled=false;};
$('clr').onclick=()=>{if(!confirm('Clear every field?'))return;F.forEach(k=>$(k).value='');$('shipdate').value=today();$('shipno').value=newShipNo();items=[blank()];draw();
 $('frame').style.display='none';$('dl').style.display='none';$('msg').textContent='';};
</script></body></html>'''


def main():
    import threading
    import webbrowser
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    import make_pdf

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _send(self, code, body, ctype):
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            if self.path.split("?")[0] in ("/", "/index.html"):
                self._send(200, PAGE.encode("utf-8"), "text/html; charset=utf-8")
            else:
                self._send(404, b"", "text/plain")

        def do_POST(self):
            if self.path.split("?")[0] != "/make":
                self._send(404, b"", "text/plain")
                return
            try:
                n = int(self.headers.get("Content-Length", "0"))
                data = json.loads(self.rfile.read(n).decode("utf-8"))
                self._send(200, make_pdf.build(data), "application/pdf")
            except Exception as e:  # shown in the page
                self._send(400, json.dumps({"error": str(e)}).encode("utf-8"), "application/json")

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
