FUSE TOOLS - CHROMEBOOK APP (no Linux needed)
=============================================
All tiles run in the browser. The original Python tools run unchanged inside Chrome
(Pyodide), and the STEP Viewer uses a browser 3D engine. Works fully offline once installed.

PUBLISHING (GitHub Pages): push to main. The workflow in .github/workflows/pages.yml downloads
the engine files and publishes the app. One-time: repo Settings > Pages > Source = "GitHub Actions".
Users open the Pages address in Chrome once and click Install in the address bar.

CHANGING A TOOL: edit it in ../tools, then run  python3 build_app.py  and push.
(build_app.py copies the tools into app/ and rebuilds app/tools.json.)

TESTING ON A COMPUTER: node fetch_vendor.mjs   then   cd app && python3 -m http.server 8000
and open http://localhost:8000 in Chrome.

UPDATES: installed copies update by themselves the next time they are opened while online.
Bump VERSION in app/sw.js with each release so the update is picked up.
