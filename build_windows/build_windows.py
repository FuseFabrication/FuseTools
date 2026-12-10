#!/usr/bin/env python3
"""Builds the Fuse Tools Windows program and the offline update packages.

Use the two .bat files next to this script instead of running it by hand:
    Build Windows App.bat       ->  build_windows.py build
    Make Update Package.bat     ->  build_windows.py update [scripts|full]
Only the BUILD needs an internet connection (to fetch libraries once).
"""
import importlib.util
import os
import shutil
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)                         # the "Fuse Tools" folder
DIST = os.path.join(HERE, "dist", "FuseTools")
UPDATE_OUT = os.path.join(HERE, "FuseToolsUpdate")

# (module to import, pip name)
REQUIRED = [("numpy", "numpy"), ("scipy", "scipy"), ("matplotlib", "matplotlib"),
            ("PIL", "pillow"), ("openpyxl", "openpyxl"), ("xlrd", "xlrd"),
            ("reportlab", "reportlab"), ("anthropic", "anthropic"),
            ("pdfplumber", "pdfplumber")]
OPTIONAL = [("cadquery", "cadquery")]                # STEP Viewer

# Never copied into the program or into update packages (user data and junk)
SKIP_DIRS = {"__pycache__", "Output", "nest_output", "logs", "backup", ".git"}
SKIP_FILES = {".setup_done", "api_key.txt"}
SKIP_EXT = (".pyc", ".bat", ".command", ".sh")       # the old Python-based starters


def say(msg=""):
    print(msg, flush=True)


def read_version():
    path = os.path.join(ROOT, "version.txt")
    with open(path, encoding="utf-8-sig") as f:
        return f.read().strip()


def _ignore(folder, names):
    out = []
    for n in names:
        if os.path.isdir(os.path.join(folder, n)):
            if n in SKIP_DIRS:
                out.append(n)
        elif n in SKIP_FILES or n.lower().endswith(SKIP_EXT):
            out.append(n)
    return out


def copy_payload(dest):
    """Tool scripts, logo/icon, settings and version next to the program."""
    for name in ("tools", "assets"):
        shutil.copytree(os.path.join(ROOT, name), os.path.join(dest, name),
                        ignore=_ignore, dirs_exist_ok=True)
    for name in ("launcher_config.json", "version.txt"):
        shutil.copy2(os.path.join(ROOT, name), os.path.join(dest, name))


def platform_tag():
    """Kind of computer a FULL update package is for (the launcher has the same function).
    Scripts-only packages carry no tag, so one scripts package fits Windows, Mac and Chromebook."""
    import platform
    if os.name == "nt":
        return "windows"
    mach = platform.machine().lower().replace("amd64", "x86_64").replace("aarch64", "arm64")
    return ("mac-" if sys.platform == "darwin" else "linux-") + mach


def write_platform_tag(folder):
    with open(os.path.join(folder, "platform.txt"), "w", encoding="utf-8") as f:
        f.write(platform_tag() + "\n")


def have(module):
    return importlib.util.find_spec(module) is not None


def pip_install(pkgs):
    cmd = [sys.executable, "-m", "pip", "install", "--disable-pip-version-check"] + pkgs
    return subprocess.call(cmd) == 0


def build():
    say("Python %s  (%s)" % (sys.version.split()[0], sys.executable))
    say("Fuse Tools version %s" % read_version())
    if sys.platform != "win32":
        say("WARNING: this is not Windows. The result will not be a Windows program.")
    say()
    need = [pip for mod, pip in REQUIRED if not have(mod)]
    if not have("PyInstaller"):
        need.append("pyinstaller")
    if need:
        say("Installing build requirements: " + ", ".join(need))
        if not pip_install(need):
            say("\nCould not install the requirements. Connect to the internet and run again.")
            return 1
    for mod, pip in OPTIONAL:
        if not have(mod):
            say("Installing optional %s (STEP Viewer)... this is large." % pip)
            if not pip_install([pip]):
                say("-- %s could not be installed. The STEP Viewer will NOT work in this build." % pip)
    say("\nBuilding the program (this takes several minutes)...\n")
    r = subprocess.call([sys.executable, "-m", "PyInstaller", "--noconfirm", "--clean",
                         "--distpath", os.path.join(HERE, "dist"),
                         "--workpath", os.path.join(HERE, "work"),
                         os.path.join(HERE, "FuseTools.spec")], cwd=HERE)
    if r != 0 or not os.path.isdir(DIST):
        say("\nThe build failed. See the messages above.")
        return 1
    copy_payload(DIST)
    for name in os.listdir(os.path.join(HERE, "payload")):
        shutil.copy2(os.path.join(HERE, "payload", name), os.path.join(DIST, name))
    size = sum(os.path.getsize(os.path.join(d, f)) for d, _, fs in os.walk(DIST) for f in fs)
    say("\nDONE.  Program folder:\n    " + DIST)
    say("Size: %.0f MB" % (size / 1e6))
    say('\nTo install on a computer: copy that whole folder to it and run "Install Fuse Tools.bat".')
    return 0


def make_update(mode, out=None):
    """Scripts-only packages are the same on every computer (an 'app' folder plus
    version.txt), so the one made here also updates Macs and Chromebooks."""
    global UPDATE_OUT
    UPDATE_OUT = out or UPDATE_OUT
    ver = read_version()
    if mode == "full" and not os.path.isdir(DIST):
        say("There is no built program yet. Run 'Build Windows App.bat' first.")
        return 1
    if os.path.isdir(UPDATE_OUT):
        shutil.rmtree(UPDATE_OUT)
    app = os.path.join(UPDATE_OUT, "app")
    os.makedirs(app)
    if mode == "full":
        shutil.copytree(DIST, app, dirs_exist_ok=True)
        write_platform_tag(UPDATE_OUT)            # a full package only fits this kind of computer
    else:
        copy_payload(app)
        os.remove(os.path.join(app, "version.txt"))   # version.txt sits beside "app"
    shutil.copy2(os.path.join(ROOT, "version.txt"), os.path.join(UPDATE_OUT, "version.txt"))
    size = sum(os.path.getsize(os.path.join(d, f)) for d, _, fs in os.walk(UPDATE_OUT) for f in fs)
    say("Update package for version %s (%s):" % (ver, "full program" if mode == "full" else "scripts and settings only"))
    say("    " + UPDATE_OUT)
    say("Size: %.1f MB" % (size / 1e6))
    say("\nCopy the folder FuseToolsUpdate to the top level of a USB drive (for example E:\\FuseToolsUpdate).")
    if mode == "full":
        say("This full package only installs on %s computers." % platform_tag())
    else:
        say("Windows, Mac and Chromebook computers running Fuse Tools offer the update when that drive is plugged in.")
    return 0


def main(argv):
    if len(argv) >= 2 and argv[1] == "build":
        return build()
    if len(argv) >= 2 and argv[1] == "update":
        mode = argv[2] if len(argv) > 2 else "scripts"
        if mode not in ("scripts", "full"):
            say("Use:  update scripts   or   update full")
            return 2
        return make_update(mode)
    say(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
