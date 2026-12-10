FUSE TOOLS - CHROMEBOOK APP (no Linux needed)
=============================================
All tiles run in the browser. The original Python tools run unchanged inside Chrome
(Pyodide), and the STEP Viewer uses a browser 3D engine. Works fully offline once installed.

PUBLISHING (GitHub Pages): push to main. The workflow in .github/workflows/pages.yml downloads
the engine files and publishes the app. One-time: repo Settings > Pages > Source = "GitHub Actions".
Users open the Pages address in Chrome once and click Install in the address bar.

SAME TOOLS AS WINDOWS AND MAC: the app has no copy of its own. On every push the workflow runs
build_app.py, which copies ../tools into app/tools and takes the tile names, icons, descriptions
and order from ../launcher_config.json. So to change a tool, change it in ../tools and push.
To add a new tile, add it to launcher_config.json as usual, then add its folder to TOOLS in
build_app.py (the build stops with a message if you forget). app/tools, app/tools.json and
app/version.json are made by the build and are not kept in git.

TESTING ON A COMPUTER: python3 build_app.py   then   node fetch_vendor.mjs
then   cd app && python3 -m http.server 8000   and open http://localhost:8000 in Chrome.
(build_app.py writes the version into app/sw.js; don't commit that change.)

UPDATES: installed copies update by themselves the next time they are opened while online.
The version shown on the home page is version.txt; build_app.py adds a code that changes
whenever a tool changes, so every change reaches installed Chromebooks.
