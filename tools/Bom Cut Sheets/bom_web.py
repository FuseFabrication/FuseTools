"""
BOM Cut Sheets - browser interface.
Starts a small local web page (only on this computer) where you drop a BOM,
set the options, and download the PDF / PNG / Excel results.
Run via Start_BOM_CutSheets.bat, or:  python bom_web.py
"""
import contextlib, io, json, os, re, socket, subprocess, sys, threading, time, traceback, webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs, unquote

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import bom_cutsheets as core

OUT_ROOT = os.path.join(HERE, "Output")
KEY_FILE = os.path.join(HERE, "api_key.txt")
PREFS_FILE = os.path.join(HERE, "settings.json")      # kept when the program is updated


def load_prefs():
    try:
        with open(PREFS_FILE, encoding="utf-8") as f:
            d = json.load(f)
        fm = [x for x in d.get("formats", []) if x in ("pdf", "png", "xlsx")]
        return {"formats": fm or ["pdf"]}
    except (OSError, ValueError, AttributeError):
        return {"formats": ["pdf"]}


def save_prefs(formats):
    d = {}
    try:
        with open(PREFS_FILE, encoding="utf-8") as f:
            d = json.load(f)
        if not isinstance(d, dict):
            d = {}
    except (OSError, ValueError):
        pass
    d["formats"] = [x for x in formats if x in ("pdf", "png", "xlsx")] or ["pdf"]
    try:
        with open(PREFS_FILE, "w", encoding="utf-8") as f:
            json.dump(d, f, indent=2)
    except OSError:
        pass
LOCK = threading.Lock()


def read_key():
    try:
        with open(KEY_FILE, encoding="utf-8") as f:
            return f.read().strip().replace(" ", "")
    except OSError:
        return ""


PAGE = r"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Saw Cut Nest Sheets</title>
<style>
:root{--bg:#f4f5f7;--card:#fff;--ink:#1c2430;--mut:#6b7686;--line:#d9dee6;--acc:#1f5fbf;--ok:#1b7a3d;--bad:#b3261e}
@media (prefers-color-scheme:dark){:root{--bg:#14181f;--card:#1d232d;--ink:#e8ecf2;--mut:#93a0b3;--line:#2e3744;--acc:#6aa5ff;--ok:#5fcf86;--bad:#ff8a80}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);font:15px/1.45 system-ui,Segoe UI,sans-serif}
main{max-width:820px;margin:0 auto;padding:24px 16px 60px}
h1{font-size:22px;margin:0 0 2px}.sub{color:var(--mut);margin:0 0 18px}
.card{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:16px;margin-bottom:14px}
#drop{border:2px dashed var(--line);border-radius:10px;padding:34px 12px;text-align:center;cursor:pointer;color:var(--mut)}
#drop.over{border-color:var(--acc);color:var(--acc)}#drop b{color:var(--ink)}
.row{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:12px}
label{display:block;font-size:13px;color:var(--mut);margin-bottom:3px}
input[type=text],input[type=number],input[type=password],textarea{width:100%;padding:8px;border:1px solid var(--line);border-radius:6px;background:var(--bg);color:var(--ink);font:inherit}
textarea{font-family:Consolas,monospace;font-size:13px;min-height:54px}
button{background:var(--acc);color:#fff;border:0;border-radius:8px;padding:11px 20px;font:inherit;font-weight:600;cursor:pointer}
button:disabled{opacity:.5;cursor:default}button.sec{background:transparent;color:var(--acc);border:1px solid var(--acc)}
details summary{cursor:pointer;color:var(--acc)}.chk label{display:inline-block;margin-right:16px;color:var(--ink);font-size:14px}
pre{background:var(--bg);border:1px solid var(--line);border-radius:6px;padding:10px;white-space:pre-wrap;font-size:12.5px;max-height:300px;overflow:auto}
.dl a{display:inline-block;margin:4px 8px 4px 0;padding:9px 14px;border:1px solid var(--acc);border-radius:8px;color:var(--acc);text-decoration:none;font-weight:600}
table{border-collapse:collapse;width:100%;font-size:13.5px}th,td{text-align:left;padding:4px 6px;border-bottom:1px solid var(--line)}th{color:var(--mut);font-weight:600}
td input{width:78px;padding:5px}td.n{max-width:300px}tr.bad td.lg{color:var(--bad);font-weight:700}
.err{color:var(--bad);font-weight:600}.ok{color:var(--ok);font-weight:600}.hint{color:var(--mut);font-size:13px}
:root{--pacc:#1a9ad6}
main.wide{max-width:1180px}
#plan{display:none}
#plan .crumb{font-size:22px;margin:0 0 12px;color:var(--mut)}#plan .crumb b{color:var(--ink)}
.pcard{background:var(--card);border:1px solid var(--line);border-radius:6px;margin-bottom:16px}
.pcard .pad{padding:18px 20px}
.pcard .ph{padding:14px 20px;display:flex;align-items:center;gap:12px;font-weight:600;font-size:13.5px}
.two{display:grid;grid-template-columns:1fr 1fr;gap:18px}
.six{display:grid;grid-template-columns:repeat(6,1fr);gap:16px 22px}
.six .span2{grid-column:span 2}.six .span3{grid-column:span 3}
#plan label{font-size:12.5px;font-weight:600;color:var(--ink);margin-bottom:5px}
.sw{position:relative;display:inline-block;width:42px;height:24px;vertical-align:middle}.sw input{opacity:0;width:0;height:0;position:absolute}
.sw span{position:absolute;inset:0;background:#c3cad3;border-radius:24px;transition:.15s;cursor:pointer}
.sw span:before{content:"";position:absolute;left:3px;top:3px;width:18px;height:18px;background:#fff;border-radius:50%;transition:.15s}
.sw input:checked+span{background:var(--pacc)}.sw input:checked+span:before{transform:translateX(18px)}
.ptbl{width:100%;border-collapse:collapse}
.ptbl th{background:var(--bg);font-size:12.5px;padding:10px 12px;text-align:left;border-top:1px solid var(--line);border-bottom:1px solid var(--line)}
.ptbl td{padding:8px 12px;border-bottom:1px solid var(--line)}
.ptbl td input{width:100%;padding:8px 10px}.ptbl td input.sp{width:auto;transform:scale(1.25)}
.ptbl .num{width:64px;text-align:center;color:var(--pacc);background:rgba(26,154,214,.08)}
.ptbl .act{width:110px}
.pbtn{background:transparent;color:var(--pacc);border:1px solid var(--pacc);border-radius:3px;padding:4px 10px;font-size:12px;font-weight:400;cursor:pointer}
.pdel{background:transparent;color:var(--bad);border:1px solid var(--bad);border-radius:3px;padding:4px 10px;font-size:12px;font-weight:400;cursor:pointer}
.pfoot{display:flex;align-items:center;gap:8px;padding:8px 12px;justify-content:space-between}
.pfoot .note{font-style:italic;font-size:12px;color:var(--mut);padding-left:2px;flex:1}
.pfoot .btns{display:flex;gap:6px;align-items:center;position:relative}
.morebox{display:none;position:absolute;right:0;top:30px;background:var(--card);border:1px solid var(--line);border-radius:4px;z-index:5;min-width:150px;box-shadow:0 4px 14px rgba(0,0,0,.15)}
.morebox div{padding:8px 12px;cursor:pointer;font-size:13px}.morebox div:hover{background:var(--bg)}
#ptbl.nolabels .c-label{display:none}
.pbar{display:flex;align-items:center;gap:18px;flex-wrap:wrap;margin:4px 0 14px}
#pmake{background:var(--pacc);padding:11px 26px}
@media (max-width:760px){.six{grid-template-columns:1fr 1fr}.six .span2,.six .span3{grid-column:span 2}.two{grid-template-columns:1fr}}
</style></head><body><main id="main">
<h1>Saw Cut Nest Sheets</h1><p class="sub">Fuse Fabrication &mdash; drop a BOM, get nested saw-cut sheets.</p>

<div class="card" style="padding:10px 16px"><label style="display:inline;margin-right:22px;color:var(--ink);font-size:15px"><input type="radio" name="mode" value="file" checked> From a BOM file</label><label style="display:inline;color:var(--ink);font-size:15px"><input type="radio" name="mode" value="manual"> Type it in by hand</label></div>
<div class="card" id="filecard"><div id="drop"><b>Drop your BOM here</b> or click to choose<br>
<span class="hint">PDF drawing, Excel (.xlsx/.xls), CSV</span></div>
<input id="file" type="file" accept=".pdf,.xlsx,.xlsm,.xls,.csv,.json" hidden>
<p id="fname" class="hint" style="margin:8px 0 0"></p></div>

<div id="plan">
<div class="crumb"><span>Linear Cutting Plan</span> / <b>New Linear Plan</b></div>

<div class="pcard"><div class="pad two">
 <div><label>Name <span class="hint" style="font-weight:400">(project)</span></label><input id="pname" type="text" placeholder="Plan name"></div>
 <div><label>Description / Material</label><input id="pmat" type="text" placeholder="Plan/Material description"></div>
</div></div>

<div class="pcard"><div class="pad six">
 <div class="span2"><label>Kerf / Blade thickness</label><input id="pkerf" type="text" inputmode="decimal" value='0.093"'></div>
 <div class="span2"><label>Labels</label><br><label class="sw"><input id="plabels" type="checkbox" checked><span></span></label></div>
 <div class="span2"><label>Trim the edges</label><br><label class="sw"><input id="ptrim" type="checkbox" checked><span></span></label></div>
 <div class="span3"><label>Left trim</label><input id="plt" type="text" inputmode="decimal" value='0.125"'></div>
 <div class="span3"><label>Right trim</label><input id="prt" type="text" inputmode="decimal" value='0.125"'></div>
</div></div>

<div class="pcard"><div class="ph">Available stocks</div>
 <table class="ptbl" id="stbl"><thead><tr><th class="num" style="background:var(--bg)">#</th><th>Length</th><th style="text-align:center">Prioritize use</th><th>Quantity</th><th class="act">Actions</th></tr></thead><tbody></tbody></table>
 <div class="pfoot"><span class="note">Note: Stock quantity is not required if you have many stocks of this length. Checked stocks are used first, shortest to longest; then the others, longest first.</span>
  <span class="btns"><button class="pbtn" id="addstock">&#8853; Add</button></span></div>
</div>

<div class="pcard"><div class="ph">Required parts</div>
 <table class="ptbl" id="ptbl"><thead><tr><th class="num" style="background:var(--bg)">#</th><th>Length</th><th>Quantity</th><th class="c-label">Label</th><th class="act">Actions</th></tr></thead><tbody></tbody></table>
 <div class="pfoot"><span class="note" id="kbhint" style="display:none">Tab moves to the next box. Enter starts the next line. Lengths: 42, 42.5, 42 1/2, 42-1/2 or 3'-6 1/2"</span>
  <span class="btns"><button class="pbtn" id="addpart">&#8853; Add</button>
  <button class="pbtn" id="morebtn">More &#9662;</button>
  <div class="morebox" id="morebox"><div id="more5">Add 5 lines</div><div id="moreclear">Clear all lines</div></div>
  <button class="pbtn" id="kbbtn" title="Typing tips">&#9000;</button></span></div>
</div>

<div style="margin-bottom:14px"><label class="sw" style="margin-right:8px"><input id="pnotesw" type="checkbox"><span></span></label><b style="font-size:13px">Notes</b>
 <textarea id="pnotes" style="display:none;margin-top:8px" placeholder="Notes (kept with the job and shown in the result log)"></textarea></div>

<div class="pbar"><span class="chk"><label style="display:inline"><input type="checkbox" class="pfmt" value="pdf" checked> PDF</label>
 <label style="display:inline"><input type="checkbox" class="pfmt" value="png"> PNG</label>
 <label style="display:inline"><input type="checkbox" class="pfmt" value="xlsx"> Excel</label></span>
 <button id="pmake">Make cut sheets</button></div>
</div>


<div class="card" id="commoncard"><div class="row">
<div><label>Assemblies being built</label><input id="qty" type="number" min="1" value="1"></div>
<div><label>Stock bar length (in)</label><input id="stock" type="number" step="any" placeholder="240"></div>
<div><label>Job name (optional)</label><input id="job" type="text" placeholder="from the file"></div></div>
<div class="chk" style="margin-top:12px"><label><input type="checkbox" class="fmt" value="pdf" checked> PDF</label>
<label><input type="checkbox" class="fmt" value="png"> PNG</label>
<label><input type="checkbox" class="fmt" value="xlsx"> Excel</label></div>
<details style="margin-top:12px"><summary>More settings</summary><div class="row" style="margin-top:10px">
<div><label>Kerf (in)</label><input id="kerf" type="number" step="any" placeholder="0.093"></div>
<div><label>Left trim (in)</label><input id="lt" type="number" step="any" placeholder="0.125"></div>
<div><label>Right trim (in)</label><input id="rt" type="number" step="any" placeholder="0.125"></div></div>
<label style="margin-top:10px">Per-material overrides (one per line, e.g. <code>Alum:S=300,K=0.125</code>)</label>
<textarea id="ovr"></textarea></details></div>

<div class="card" id="keycard" style="display:none"><label id="keylabel">API key</label>
<input id="key" type="password" placeholder="paste your Anthropic API key (starts with sk-ant-)">
<p class="hint" style="margin:6px 0 0" id="keyhint"></p></div>

<button id="go" disabled>Read BOM</button>
<div id="mats" class="card" style="display:none;margin-top:14px"><b>Stock bar length by material</b>
<p class="hint" style="margin:2px 0 8px">Change any bar length before making the cut sheets. Red = a piece is longer than the usable bar.</p>
<div style="margin-bottom:8px"><label style="display:inline">Set all to</label> <input id="allS" type="number" step="any" style="width:90px"> <button class="sec" id="applyAll" style="padding:6px 12px">Apply</button></div>
<div style="overflow-x:auto"><table id="mt"><thead><tr><th>Material</th><th>Pieces</th><th>Longest (in)</th><th>Bar (in)</th><th>Kerf</th><th>L trim</th><th>R trim</th></tr></thead><tbody></tbody></table></div>
<p id="mnote" class="hint"></p><button id="make">Make cut sheets</button></div>
<div id="result" class="card" style="display:none;margin-top:14px"></div>
</main>
<script>
const $=id=>document.getElementById(id);let file=null,hasKey=false;
fetch('/status').then(r=>r.json()).then(s=>{hasKey=s.has_key});
function pick(f){file=f;$('fname').textContent=f?('Selected: '+f.name):'';$('go').disabled=!f;$('mats').style.display='none';
 const pdf=f&&/\.pdf$/i.test(f.name);$('keycard').style.display=pdf?'block':'none';
 if(pdf){$('keylabel').textContent=hasKey?'API key: saved on this computer (full AI reading of every row)':'API key (optional)';
  $('keyhint').innerHTML=hasKey?'':'No key? Leave this blank: the built-in reader will pull the CUT rows from digital PDFs (not scans). A key (console.anthropic.com) lets Claude read any layout.'}}
$('drop').onclick=()=>$('file').click();$('file').onchange=e=>pick(e.target.files[0]);
['dragover','dragenter'].forEach(t=>$('drop').addEventListener(t,e=>{e.preventDefault();$('drop').classList.add('over')}));
['dragleave','drop'].forEach(t=>$('drop').addEventListener(t,e=>{e.preventDefault();$('drop').classList.remove('over')}));
$('drop').addEventListener('drop',e=>pick(e.dataTransfer.files[0]));
function esc(s){return s.replace(/[&<>]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;'}[c]))}
function params(){const p=new URLSearchParams({name:file.name,qty:$('qty').value||1});
 for(const k of ['stock','job','kerf','lt','rt']) if($(k).value.trim()) p.set(k,$(k).value.trim());
 if($('key').value.trim()) p.set('key',$('key').value.trim());return p}
let FOLDER=null,GROUPS=[];
function mark(tr){const g=tr._g;const S=parseFloat(tr.querySelector('.S').value)||0,L=parseFloat(tr.querySelector('.LT').value)||0,R=parseFloat(tr.querySelector('.RT').value)||0;
 tr.classList.toggle('bad',g.longest>S-L-R+1e-9)}
$('go').onclick=async()=>{
 $('go').disabled=true;$('go').textContent='Reading... (PDFs can take 20-60 s)';
 const R=$('result');R.style.display='none';$('mats').style.display='none';
 try{const r=await fetch('/scan?'+params(),{method:'POST',body:file});const j=await r.json();
  if(!j.ok){R.style.display='block';R.innerHTML='<div class="err">Could not read the file.</div><pre>'+esc(j.log||'')+'</pre>'}
  else{FOLDER=j.folder;GROUPS=j.groups;if(j.key_saved)hasKey=true;
   const tb=document.querySelector('#mt tbody');tb.innerHTML='';
   j.groups.forEach(g=>{const tr=document.createElement('tr');tr._g=g;
    tr.innerHTML='<td class="n">'+esc(g.name)+'</td><td>'+g.pieces+'</td><td class="lg">'+g.longest+'</td>'+
     ['S','K','LT','RT'].map(k=>'<td><input class="'+k+'" type="number" step="any" value="'+g[k]+'"></td>').join('');
    tr.querySelectorAll('input').forEach(i=>i.oninput=()=>mark(tr));mark(tr);tb.appendChild(tr)});
   $('mnote').textContent=(j.other?j.other+' non-cut row(s) (plate, hardware, fasteners...) will be listed under OTHER COMPONENTS. ':'')+(j.review?j.review+' row(s) have no length or an unknown shape and will be listed under NEEDS REVIEW. ':'')+(j.notes||[]).join(' ');
   if(j.job&&!$('job').value)$('job').placeholder=j.job;
   $('mats').style.display='block';$('mats').scrollIntoView({behavior:'smooth'})}
 }catch(e){R.style.display='block';R.innerHTML='<div class="err">Lost contact with the program: '+esc(String(e))+'</div>'}
 $('go').disabled=false;$('go').textContent='Read BOM again'};
$('applyAll').onclick=()=>{const v=$('allS').value;if(!v)return;document.querySelectorAll('#mt tbody tr').forEach(tr=>{tr.querySelector('.S').value=v;mark(tr)})};
$('make').onclick=async()=>{
 const groups=[...document.querySelectorAll('#mt tbody tr')].map(tr=>({name:tr._g.name,S:tr.querySelector('.S').value,K:tr.querySelector('.K').value,LT:tr.querySelector('.LT').value,RT:tr.querySelector('.RT').value}));
 const f=[...document.querySelectorAll('.fmt:checked')].map(x=>x.value).join(',');
 $('make').disabled=true;$('make').textContent='Working...';
 const R=$('result');R.style.display='block';R.innerHTML='Working...';
 try{const r=await fetch('/make',{method:'POST',body:JSON.stringify({folder:FOLDER,qty:$('qty').value||1,formats:f,job:$('job').value.trim(),groups})});const j=await r.json();
  let h=j.ok?'<div class="ok">Done.</div>':'<div class="err">Something went wrong.</div>';
  if(j.files&&j.files.length){h+='<div class="dl">'+j.files.map(n=>'<a href="/files/'+j.folder+'/'+encodeURIComponent(n)+'" download>'+esc(n)+'</a>').join('')+'</div>';
   h+='<button class="sec" onclick="fetch(\'/open?f='+j.folder+'\')">Open output folder</button> <span class="hint">'+esc(j.path)+'</span>'}
  h+='<pre>'+esc(j.log||'')+'</pre>';R.innerHTML=h;R.scrollIntoView({behavior:'smooth'});
 }catch(e){R.innerHTML='<div class="err">Lost contact with the program: '+esc(String(e))+'</div>'}
 $('make').disabled=false;$('make').textContent='Make cut sheets'};
let MODE='file';
function renum(tb){[...tb.children].forEach((tr,i)=>tr.querySelector('.num').textContent=i+1)}
function mk(html){const tr=document.createElement('tr');tr.innerHTML=html;return tr}
function addStock(len,qty){const tb=document.querySelector('#stbl tbody');
 const tr=mk('<td class="num"></td><td><input class="sl" type="text" inputmode="decimal"></td><td style="text-align:center"><input class="sp" type="checkbox" title="Use this stock first"></td><td><input class="sq" type="text" inputmode="numeric"></td><td class="act"><button class="pdel">&#8855; Delete</button></td>');
 tr.querySelector('.sl').value=len||'';tr.querySelector('.sq').value=qty||'';tb.appendChild(tr);renum(tb);
 tr.querySelector('.pdel').onclick=()=>{tr.remove();if(!tb.children.length)addStock();renum(tb)};return tr}
function addPart(){const tb=document.querySelector('#ptbl tbody');
 const tr=mk('<td class="num"></td><td><input class="pl" type="text" inputmode="decimal"></td><td><input class="pq" type="text" inputmode="numeric"></td><td class="c-label"><input class="pk" type="text"></td><td class="act"><button class="pdel">&#8855; Delete</button></td>');
 tb.appendChild(tr);renum(tb);
 tr.querySelector('.pdel').onclick=()=>{tr.remove();if(!tb.children.length)addPart();renum(tb)};
 tr.querySelectorAll('input').forEach(i=>i.addEventListener('keydown',e=>{if(e.key==='Enter'){e.preventDefault();
  let nx=tr.nextElementSibling;if(!nx)nx=addPart();nx.querySelector('.pl').focus()}}));
 return tr}
function planPayload(){
 return {name:$('pname').value,material:$('pmat').value,notes:$('pnotesw').checked?$('pnotes').value:'',
  settings:{kerf:$('pkerf').value,lt:$('plt').value,rt:$('prt').value,trim:$('ptrim').checked},
  stocks:[...document.querySelectorAll('#stbl tbody tr')].map(tr=>({length:tr.querySelector('.sl').value,qty:tr.querySelector('.sq').value,prio:tr.querySelector('.sp').checked})),
  rows:[...document.querySelectorAll('#ptbl tbody tr')].map(tr=>({length:tr.querySelector('.pl').value,qty:tr.querySelector('.pq').value,
   label:$('plabels').checked?tr.querySelector('.pk').value:''}))}}
function setMode(m){MODE=m;const man=m==='manual';
 $('filecard').style.display=man?'none':'block';$('commoncard').style.display=man?'none':'block';
 $('plan').style.display=man?'block':'none';$('go').style.display=man?'none':'';
 $('main').classList.toggle('wide',man);$('mats').style.display='none';$('result').style.display='none';
 $('keycard').style.display=(!man&&file&&/\.pdf$/i.test(file.name))?'block':'none';
 if(man&&!document.querySelector('#stbl tbody tr')){addStock('240');addPart()}}
document.querySelectorAll('input[name=mode]').forEach(r=>r.onchange=()=>setMode(r.value));
$('addstock').onclick=()=>addStock().querySelector('.sl').focus();
$('addpart').onclick=()=>{addPart().querySelector('.pl').focus()};
$('morebtn').onclick=e=>{e.stopPropagation();const b=$('morebox');b.style.display=b.style.display==='block'?'none':'block'};
document.addEventListener('click',()=>{$('morebox').style.display='none'});
$('more5').onclick=()=>{for(let i=0;i<5;i++)addPart()};
$('moreclear').onclick=()=>{document.querySelector('#ptbl tbody').innerHTML='';addPart()};
$('kbbtn').onclick=()=>{const h=$('kbhint');h.style.display=h.style.display==='none'?'block':'none'};
$('plabels').onchange=()=>$('ptbl').classList.toggle('nolabels',!$('plabels').checked);
$('pnotesw').onchange=()=>{$('pnotes').style.display=$('pnotesw').checked?'block':'none'};
$('pmake').onclick=async()=>{
 const R=$('result');R.style.display='block';R.innerHTML='Working...';$('pmake').disabled=true;$('pmake').textContent='Working...';
 try{
  const s=await (await fetch('/scan_manual',{method:'POST',body:JSON.stringify(planPayload())})).json();
  if(!s.ok){R.innerHTML='<div class="err">Fix these and try again.</div><pre>'+esc(s.log||'')+'</pre>';R.scrollIntoView({behavior:'smooth'});return}
  const f=[...document.querySelectorAll('.pfmt:checked')].map(x=>x.value).join(',')||'pdf,png,xlsx';
  const j=await (await fetch('/make',{method:'POST',body:JSON.stringify({folder:s.folder,qty:1,formats:f,job:'',
   groups:s.groups.map(g=>({name:g.name,S:g.S,K:g.K,LT:g.LT,RT:g.RT}))})})).json();
  let h=j.ok?'<div class="ok">Done.</div>':'<div class="err">Something went wrong.</div>';
  if(j.files&&j.files.length){h+='<div class="dl">'+j.files.map(n=>'<a href="/files/'+j.folder+'/'+encodeURIComponent(n)+'" download>'+esc(n)+'</a>').join('')+'</div>';
   h+='<button class="sec" onclick="fetch(\'/open?f='+j.folder+'\')">Open output folder</button> <span class="hint">'+esc(j.path)+'</span>'}
  h+='<pre>'+esc(j.log||'')+'</pre>';R.innerHTML=h;R.scrollIntoView({behavior:'smooth'});
 }catch(e){R.innerHTML='<div class="err">Lost contact with the program: '+esc(String(e))+'</div>'}
 finally{$('pmake').disabled=false;$('pmake').textContent='Make cut sheets'}};
// output formats: PDF by default; whatever is chosen is remembered on this computer
(async()=>{
 const all=[...document.querySelectorAll('.fmt,.pfmt')];
 try{const p=await (await fetch('/prefs')).json();const want=(p.formats&&p.formats.length)?p.formats:['pdf'];
  all.forEach(c=>c.checked=want.includes(c.value))}catch(e){}
 all.forEach(c=>c.addEventListener('change',()=>{
  const sel=all.filter(x=>x.className===c.className&&x.checked).map(x=>x.value);
  all.forEach(x=>x.checked=sel.includes(x.value));
  fetch('/prefs',{method:'POST',body:JSON.stringify({formats:sel})}).catch(()=>{})}))
})();
</script></body></html>"""


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, code, body, ctype="application/json", extra=None):
        if isinstance(body, str):
            body = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        u = urlparse(self.path)
        if u.path == "/":
            return self._send(200, PAGE, "text/html; charset=utf-8")
        if u.path == "/prefs":
            return self._send(200, json.dumps(load_prefs()))
        if u.path == "/status":
            return self._send(200, json.dumps({"has_key": bool(read_key() or os.environ.get("ANTHROPIC_API_KEY"))}))
        if u.path == "/open":
            folder = os.path.basename(parse_qs(u.query).get("f", [""])[0])
            p = os.path.join(OUT_ROOT, folder)
            try:
                if os.path.isdir(p):
                    if hasattr(os, "startfile"):
                        os.startfile(p)
                    elif sys.platform == "darwin":
                        subprocess.Popen(["open", p])
                    else:
                        subprocess.Popen(["xdg-open", p])
            except Exception:
                pass
            return self._send(200, "{}")
        if u.path.startswith("/files/"):
            parts = u.path.split("/", 3)
            if len(parts) == 4:
                p = os.path.join(OUT_ROOT, os.path.basename(unquote(parts[2])), os.path.basename(unquote(parts[3])))
                if os.path.isfile(p):
                    ct = {"pdf": "application/pdf", "png": "image/png",
                          "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"}.get(p.rsplit(".", 1)[-1], "application/octet-stream")
                    with open(p, "rb") as f:
                        return self._send(200, f.read(), ct, {"Content-Disposition": f'attachment; filename="{os.path.basename(p)}"'})
        self._send(404, "not found", "text/plain")

    def do_POST(self):
        u = urlparse(self.path)
        if u.path == "/prefs":
            n = int(self.headers.get("Content-Length") or 0)
            try:
                save_prefs(json.loads(self.rfile.read(n).decode("utf-8")).get("formats", []))
            except (ValueError, AttributeError):
                pass
            return self._send(200, "{}")
        if u.path not in ("/run", "/scan", "/scan_manual", "/make"):
            return self._send(404, "{}")
        q = {k: v[0] for k, v in parse_qs(u.query).items()}
        n = int(self.headers.get("Content-Length") or 0)
        data = self.rfile.read(n)
        if u.path == "/scan":
            res = scan_job(q, data)
        elif u.path == "/scan_manual":
            res = scan_manual(q, data)
        elif u.path == "/make":
            res = make_job(json.loads(data.decode("utf-8")))
        else:
            res = run_job(q, data)
        self._send(200, json.dumps(res))


def run_job(q, data):
    name = os.path.basename(q.get("name", "upload.bin"))
    stamp = time.strftime("%Y%m%d_%H%M%S")
    folder = f"{stamp}_{re.sub(r'[^A-Za-z0-9_-]+', '_', os.path.splitext(name)[0])[:40]}"
    out = os.path.join(OUT_ROOT, folder)
    os.makedirs(out, exist_ok=True)
    os.makedirs(os.path.join(out, "_input"), exist_ok=True)
    src = os.path.join(out, "_input", name)
    with open(src, "wb") as f:
        f.write(data)

    key_saved = False
    if q.get("key"):
        try:
            with open(KEY_FILE, "w", encoding="utf-8") as f:
                f.write(q["key"].strip())
            key_saved = True
        except OSError:
            pass
    key = read_key() or os.environ.get("ANTHROPIC_API_KEY", "")

    argv = [src, "-o", out, "--qty", q.get("qty") or "1", "--formats", q.get("formats") or "pdf,png,xlsx"]
    for flag, k in (("--stock", "stock"), ("--kerf", "kerf"), ("--lt", "lt"), ("--rt", "rt"), ("--job", "job")):
        if q.get(k):
            argv += [flag, q[k]]
    for line in (q.get("ovr") or "").split("|"):
        if line.strip():
            argv += ["--override", line.strip()]
    if key:
        argv += ["--api-key", key]

    buf = io.StringIO()
    ok = True
    with LOCK, contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
        try:
            core.main(argv)
        except SystemExit as e:
            if e.code not in (0, None):
                ok = False
                print(e.code if isinstance(e.code, str) else f"Stopped (code {e.code})")
        except Exception:
            ok = False
            print("Unexpected error:\n" + traceback.format_exc(limit=3))
    files = sorted(x for x in os.listdir(out) if os.path.isfile(os.path.join(out, x)))
    return {"ok": ok, "log": buf.getvalue().replace(src, name).strip(), "files": files,
            "folder": folder, "path": out, "key_saved": key_saved and ok}


def scan_job(q, data):
    """Step 1: read the BOM and report the material groups so stock lengths can be edited."""
    import argparse
    name = os.path.basename(q.get("name", "upload.bin"))
    folder = time.strftime("%Y%m%d_%H%M%S") + "_" + re.sub(r"[^A-Za-z0-9_-]+", "_", os.path.splitext(name)[0])[:40]
    out = os.path.join(OUT_ROOT, folder)
    os.makedirs(os.path.join(out, "_input"), exist_ok=True)
    src = os.path.join(out, "_input", name)
    with open(src, "wb") as f:
        f.write(data)
    key_saved = False
    if q.get("key"):
        try:
            with open(KEY_FILE, "w", encoding="utf-8") as f:
                f.write(q["key"].strip())
            key_saved = True
        except OSError:
            pass
    key = read_key() or os.environ.get("ANTHROPIC_API_KEY", "")
    args = argparse.Namespace(api_key=key or None, model=os.environ.get("ANTHROPIC_MODEL", core.DEFAULT_MODEL), save_extraction=None)
    buf = io.StringIO()
    with LOCK, contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
        try:
            d = core.load_input(src, args)
            err = None
        except SystemExit as e:
            d, err = None, (e.code if isinstance(e.code, str) else "Could not read the file.")
        except Exception:
            d, err = None, "Unexpected error:\n" + traceback.format_exc(limit=3)
    log = buf.getvalue().replace(src, name).strip()
    if err or not d or not d.get("items"):
        return {"ok": False, "log": (log + "\n" + (err or "No rows found in the input.")).strip()}
    with open(os.path.join(out, "_input", "extracted.json"), "w", encoding="utf-8") as f:
        json.dump(d, f)
    return group_report(d, q, log, folder, key_saved)


def group_report(d, q, log, folder, key_saved=False):
    """What the page shows after reading a BOM or a typed list: one row per material."""
    qty = max(1, int(q.get("qty") or 1))
    items = [dict(i, qty=(i.get("qty") or 1) * qty) for i in d["items"]]
    defaults = {}
    for flag, k in (("S", "stock"), ("K", "kerf"), ("LT", "lt"), ("RT", "rt")):
        if q.get(k):
            defaults[flag] = float(q[k])
    groups, review = core.build_groups(items, defaults)
    rows = []
    for g in groups.values():
        rows.append({"name": g["name"], "pieces": int(sum(i["qty"] for i in g["items"])),
                     "longest": max(i["length"] for i in g["items"]), **{k: g["settings"][k] for k in ("S", "K", "LT", "RT")}})
    other, bad = core.split_review(review)
    return {"ok": True, "log": log, "folder": folder, "groups": rows, "review": len(bad), "other": len(other),
            "notes": d.get("notes", []), "key_saved": key_saved, "job": d.get("job_id") or ""}


def parse_length(text, allow_zero=False):
    """'42', '42.5', '42 1/2', '42-1/2', '1/2', 3'-6 1/2" ... -> inches (float), or None if not understood."""
    t = str(text or "").strip()
    for a, b in (("”", '"'), ("″", '"'), ("’", "'"), ("′", "'")):
        t = t.replace(a, b)
    if not t:
        return None
    ok = lambda v: v > 0 or (allow_zero and v == 0)
    inches = 0.0
    m = re.match(r"^(\d+(?:\.\d+)?)\s*'\s*-?\s*(.*)$", t)
    if m:
        inches = float(m.group(1)) * 12
        t = m.group(2).strip()
        if not t:
            return inches if ok(inches) else None
    t = re.sub(r"\s*(\"|in\.?|inch(es)?)$", "", t, flags=re.I).strip()
    t = re.sub(r"^(\d+)\s*-\s*(\d+/\d+)$", r"\1 \2", t)
    if not re.fullmatch(r"\d+\s+\d+/\d+|\d+/\d+|\d+(?:\.\d+)?|\.\d+", t):
        return None
    try:
        inches += core.frac_to_float(t)
    except (ValueError, ZeroDivisionError):
        return None
    return inches if ok(inches) else None


def scan_manual(q, data):
    """Typed 'Linear Cutting Plan' -> the same group report as a BOM file (and the job's input file)."""
    try:
        req = json.loads(data.decode("utf-8"))
    except Exception:
        return {"ok": False, "log": "Could not read the typed list."}
    clean = lambda v: re.sub(r"\s+", " ", str(v or "")).strip()
    problems, notes = [], []
    name = clean(req.get("name")) or "Manual Cut List"
    desc = clean(req.get("material"))
    st = req.get("settings") or {}
    D = core.DEFAULTS

    def setting(txt, default, label, allow_zero=True):
        t = str(txt or "").strip()
        if not t:
            return default
        v = parse_length(t, allow_zero)
        if v is None:
            problems.append(f'{label} "{t}" was not understood (use a number such as 0.125 or 1/8).')
            return default
        return v

    K = setting(st.get("kerf"), D["K"], "Kerf")
    if st.get("trim", True):
        LT, RT = setting(st.get("lt"), D["LT"], "Left trim"), setting(st.get("rt"), D["RT"], "Right trim")
    else:
        LT = RT = 0.0

    stocks = []
    for n, r in enumerate(req.get("stocks") or [], 1):
        lt_, qt_ = str(r.get("length") or "").strip(), str(r.get("qty") or "").strip()
        if not lt_ and not qt_:
            continue
        v = parse_length(lt_)
        if v is None:
            problems.append(f'Stock line {n}: the length "{lt_}" was not understood.')
            continue
        cap = None
        if qt_:
            try:
                cap = float(qt_)
                if cap < 0 or cap != int(cap):
                    raise ValueError
                cap = int(cap)
            except ValueError:
                problems.append(f'Stock line {n}: the quantity "{qt_}" must be a whole number, or blank for as many as needed.')
                continue
        stocks.append({"S": v, "qty": cap, "prio": bool(r.get("prio"))})
    if not stocks and not problems:
        stocks = [{"S": D["S"], "qty": None, "prio": False}]
        notes.append(f'No stock length typed; using {core.fmt(D["S"])}".')
    S = max(x["S"] for x in stocks) if stocks else D["S"]

    shapes, items, no_mat = {}, [], False
    for n, r in enumerate(req.get("rows") or [], 1):
        ltxt, qtxt = str(r.get("length") or "").strip(), str(r.get("qty") or "").strip()
        label, mat = clean(r.get("label")), desc
        if not (ltxt or label) and qtxt in ("", "1"):
            continue                                   # an empty line
        length = parse_length(ltxt)
        if length is None:
            problems.append(f'Line {n}: the length "{ltxt}" was not understood. Use 42, 42.5, 42 1/2 or 3\'-6 1/2".')
        try:
            qty = 1 if not qtxt else float(qtxt)
            if qty < 1 or qty != int(qty):
                raise ValueError
            qty = int(qty)
        except ValueError:
            problems.append(f'Line {n}: the quantity "{qtxt}" must be a whole number, 1 or more.')
            continue
        if not mat:
            no_mat = True
        if not mat or length is None:
            continue
        shape = shapes.setdefault(mat.lower(), {"name": mat, "M": mat, "kw": "SHEET",
                                                "settings": {"K": K, "LT": LT, "RT": RT, "S": S, "stocks": stocks}})
        items.append({"_shape": shape, "category": "CUT", "part_number": label or None,
                      "material": shape["name"], "length": length, "qty": qty, "description": None})
    if no_mat:
        problems.append("Type the material in Description / Material at the top.")
    if problems:
        return {"ok": False, "log": "\n".join(problems)}
    if not items:
        return {"ok": False, "log": "Nothing typed yet. Fill in at least one required part (length and quantity)."}
    if clean(req.get("notes")):
        notes.append("Notes: " + clean(req.get("notes")))
    folder = time.strftime("%Y%m%d_%H%M%S") + "_" + re.sub(r"[^A-Za-z0-9_-]+", "_", name)[:40]
    out = os.path.join(OUT_ROOT, folder)
    os.makedirs(os.path.join(out, "_input"), exist_ok=True)
    d = {"job_id": name, "items": items, "notes": notes}
    with open(os.path.join(out, "_input", "extracted.json"), "w", encoding="utf-8") as f:
        json.dump(d, f)
    return group_report(d, q, "", folder)


def make_job(j):
    """Step 2: nest with the per-material settings chosen on the page."""
    folder = os.path.basename(j.get("folder", ""))
    out = os.path.join(OUT_ROOT, folder)
    src = os.path.join(out, "_input", "extracted.json")
    if not os.path.isfile(src):
        return {"ok": False, "log": "Session expired - read the file again."}
    argv = [src, "-o", out, "--qty", str(j.get("qty") or 1), "--formats", j.get("formats") or "pdf,png,xlsx"]
    if j.get("job"):
        argv += ["--job", j["job"]]
    for g in j.get("groups", []):
        kv = ",".join(f"{k}={g[k]}" for k in ("S", "K", "LT", "RT") if g.get(k) not in (None, ""))
        argv += ["--exact", f"{g['name']}|{kv}"]
    buf = io.StringIO()
    ok = True
    with LOCK, contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
        try:
            core.main(argv)
        except SystemExit as e:
            if e.code not in (0, None):
                ok = False
                print(e.code if isinstance(e.code, str) else f"Stopped (code {e.code})")
        except Exception:
            ok = False
            print("Unexpected error:\n" + traceback.format_exc(limit=3))
    files = sorted(x for x in os.listdir(out) if os.path.isfile(os.path.join(out, x)))
    return {"ok": ok, "log": buf.getvalue().replace(src, "BOM").strip(), "files": files, "folder": folder, "path": out}


def free_port(start=8765):
    for p in range(start, start + 20):
        with socket.socket() as s:
            if s.connect_ex(("127.0.0.1", p)) != 0:
                return p
    return start


def main():
    port = free_port()
    srv = ThreadingHTTPServer(("127.0.0.1", port), H)
    url = f"http://127.0.0.1:{port}/"
    print("=" * 56)
    print("  Saw Cut Nest Sheets is running.")
    print(f"  Your browser should open to {url}")
    print("  Leave this window open while you work.")
    print("  Close this window to stop the program.")
    print("=" * 56)
    threading.Timer(0.8, lambda: webbrowser.open(url)).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
