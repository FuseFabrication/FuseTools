#!/usr/bin/env python3
"""Builds the Fuse Tools Chromebook (Linux) program and its offline update packages.

Run it on a Chromebook with Linux turned on (or any Debian/Ubuntu PC of the same
processor type). Use the two .sh files next to this script:
    bash "Build Chromebook App.sh"
    bash "Make Update Package.sh" [scripts|full]
"""
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)                            # the "Fuse Tools" folder
WIN = os.path.join(ROOT, "build_windows")
sys.path.insert(0, WIN)
import build_windows as bw                              # shared helpers and library lists

DIST = os.path.join(HERE, "dist", "FuseTools")
UPDATE_OUT = os.path.join(HERE, "FuseToolsUpdate")
SPEC = os.path.join(WIN, "FuseTools.spec")
say = bw.say


def make_tar(folder, tar_path, arcname):
    with tarfile.open(tar_path, "w:gz") as tf:
        tf.add(folder, arcname=arcname)


def build():
    ver = bw.read_version()
    say("Python %s  (%s)" % (sys.version.split()[0], sys.executable))
    say("Fuse Tools version %s" % ver)
    if not sys.platform.startswith("linux"):
        say("This must be run on Linux (the Chromebook's Linux mode).")
        return 1
    need = [pip for mod, pip in bw.REQUIRED if not bw.have(mod)]
    if not bw.have("PyInstaller"):
        need.append("pyinstaller")
    if need:
        say("\nInstalling build requirements: " + ", ".join(need))
        if not bw.pip_install(need):
            say("\nCould not install the requirements. Connect to the internet and run again.")
            return 1
    for mod, pip in bw.OPTIONAL:
        if not bw.have(mod):
            say("Installing optional %s (STEP Viewer)... this is large." % pip)
            if not bw.pip_install([pip]):
                say("-- %s could not be installed. The STEP Viewer will NOT work in this build." % pip)
    say("\nBuilding the program (this takes several minutes)...\n")
    r = subprocess.call([sys.executable, "-m", "PyInstaller", "--noconfirm", "--clean",
                         "--distpath", os.path.join(HERE, "dist"),
                         "--workpath", os.path.join(HERE, "work"), SPEC], cwd=HERE)
    if r != 0 or not os.path.isdir(DIST):
        say("\nThe build failed. See the messages above.")
        return 1
    bw.copy_payload(DIST)
    inst = os.path.join(DIST, "install_fuse_tools.sh")
    shutil.copy2(os.path.join(HERE, "payload", "install_fuse_tools.sh"), inst)
    os.chmod(inst, 0o755)
    tar_path = os.path.join(HERE, "dist", "FuseTools-chromebook-%s.tar.gz" % ver)
    make_tar(DIST, tar_path, "FuseTools")
    say("\nDONE.  Install package:\n    " + tar_path)
    say("Size: %.0f MB" % (os.path.getsize(tar_path) / 1e6))
    say("\nTo install on a Chromebook: copy that file to it, open Linux, then run:")
    say("    tar xzf FuseTools-chromebook-%s.tar.gz && bash FuseTools/install_fuse_tools.sh" % ver)
    return 0


def make_update(mode):
    ver = bw.read_version()
    if mode == "full" and not os.path.isdir(DIST):
        say("There is no built program yet. Run 'Build Chromebook App.sh' first.")
        return 1
    if os.path.isdir(UPDATE_OUT):
        shutil.rmtree(UPDATE_OUT)
    os.makedirs(UPDATE_OUT)
    if mode == "full":
        make_tar(DIST, os.path.join(UPDATE_OUT, "app.tar.gz"), ".")
    else:
        tmp = tempfile.mkdtemp()
        try:
            bw.copy_payload(tmp)
            os.remove(os.path.join(tmp, "version.txt"))
            make_tar(tmp, os.path.join(UPDATE_OUT, "app.tar.gz"), ".")
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
    shutil.copy2(os.path.join(ROOT, "version.txt"), os.path.join(UPDATE_OUT, "version.txt"))
    size = sum(os.path.getsize(os.path.join(UPDATE_OUT, f)) for f in os.listdir(UPDATE_OUT))
    say("Update package for version %s (%s):" % (ver, "full program" if mode == "full" else "scripts and settings only"))
    say("    " + UPDATE_OUT)
    say("Size: %.1f MB" % (size / 1e6))
    say("\nCopy the folder FuseToolsUpdate to the top level of a USB drive.")
    say("In the Files app, share that drive with Linux (right-click it); then plug it into a")
    say("Chromebook running Fuse Tools and the update banner appears.")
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
