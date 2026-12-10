"""Build FuseTools-<version>.msi from dist\\FuseTools (run Build Windows App.bat first).

Needs on the build PC: .NET SDK + WiX Toolset v5  (this script installs WiX if dotnet exists).
    python build_msi.py            build the MSI
    python build_msi.py --dry-run  only write FuseTools.wxs and check it (no WiX needed)
"""
import os, re, shutil, subprocess, sys
import xml.dom.minidom

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
APP_DIR = os.path.join(HERE, "dist", "FuseTools")
WXS = os.path.join(HERE, "FuseTools.wxs")
ICON = os.path.join(ROOT, "assets", "fuse_icon.ico")
# Never change this: it lets a newer MSI replace an older one.
UPGRADE_CODE = "6B1D7E52-3C94-4A8F-9E21-5D0A7C43B8F6"

EXCLUDE = [r"tools\DXF to RADAN SYM\settings.json", "Install Fuse Tools.bat"]


def msi_version():
    p = os.path.join(ROOT, "version.txt")
    raw = open(p, encoding="utf-8-sig").read().strip() if os.path.exists(p) else "1.0.0"
    nums = [int(x) for x in re.findall(r"\d+", raw)][:3]
    while len(nums) < 3:
        nums.append(0)
    if nums[0] > 255 or nums[1] > 255 or nums[2] > 65535:
        sys.exit("Version %s is too large for an MSI (max 255.255.65535)." % raw)
    return ".".join(map(str, nums))


def make_wxs(version, app_dir, icon):
    excl = "\n".join('        <Exclude Files="%s" />' % os.path.join(app_dir, e) for e in EXCLUDE)
    return f'''<?xml version="1.0" encoding="utf-8"?>
<Wix xmlns="http://wixtoolset.org/schemas/v4/wxs">
  <Package Name="Fuse Tools" Manufacturer="Fuse Fabrication" Version="{version}"
           UpgradeCode="{UPGRADE_CODE}" Scope="perUser" Compressed="yes">
    <MajorUpgrade DowngradeErrorMessage="A newer version of Fuse Tools is already installed." />
    <MediaTemplate EmbedCab="yes" />
    <Icon Id="AppIcon" SourceFile="{icon}" />
    <Property Id="ARPPRODUCTICON" Value="AppIcon" />

    <StandardDirectory Id="LocalAppDataFolder">
      <Directory Id="INSTALLFOLDER" Name="FuseTools" />
    </StandardDirectory>

    <ComponentGroup Id="AppFiles" Directory="INSTALLFOLDER">
      <Files Include="{app_dir}\\**">
{excl}
      </Files>
    </ComponentGroup>

    <StandardDirectory Id="DesktopFolder">
      <Component Id="DesktopShortcut" Guid="*">
        <Shortcut Id="DeskLnk" Name="Fuse Tools" Target="[INSTALLFOLDER]FuseTools.exe"
                  WorkingDirectory="INSTALLFOLDER" Icon="AppIcon" />
        <RegistryValue Root="HKCU" Key="Software\\FuseFabrication\\FuseTools" Name="desktop"
                       Type="integer" Value="1" KeyPath="yes" />
      </Component>
    </StandardDirectory>
    <StandardDirectory Id="ProgramMenuFolder">
      <Component Id="MenuShortcut" Guid="*">
        <Shortcut Id="MenuLnk" Name="Fuse Tools" Target="[INSTALLFOLDER]FuseTools.exe"
                  WorkingDirectory="INSTALLFOLDER" Icon="AppIcon" />
        <RegistryValue Root="HKCU" Key="Software\\FuseFabrication\\FuseTools" Name="menu"
                       Type="integer" Value="1" KeyPath="yes" />
      </Component>
    </StandardDirectory>

    <Feature Id="Main" Title="Fuse Tools" Level="1">
      <ComponentGroupRef Id="AppFiles" />
      <ComponentRef Id="DesktopShortcut" />
      <ComponentRef Id="MenuShortcut" />
    </Feature>
  </Package>
</Wix>
'''


def find_wix():
    w = shutil.which("wix")
    if w:
        return w
    p = os.path.join(os.path.expanduser("~"), ".dotnet", "tools", "wix.exe")
    return p if os.path.exists(p) else None


def main():
    dry = "--dry-run" in sys.argv
    version = msi_version()
    app_dir = APP_DIR
    if not dry and not os.path.exists(os.path.join(APP_DIR, "FuseTools.exe")):
        sys.exit("dist\\FuseTools\\FuseTools.exe not found.\nRun 'Build Windows App.bat' first, then run this again.")
    if dry:
        app_dir = APP_DIR if os.path.isdir(APP_DIR) else r"C:\FuseTools"
    xml_text = make_wxs(version, app_dir, ICON)
    xml.dom.minidom.parseString(xml_text.encode("utf-8"))  # well-formed check
    with open(WXS, "w", encoding="utf-8") as f:
        f.write(xml_text)
    print("Wrote", WXS, "(version %s)" % version)
    if dry:
        print("Dry run OK - nothing built.")
        return
    wix = find_wix()
    if not wix:
        if not shutil.which("dotnet"):
            sys.exit("WiX needs the .NET SDK. Install it with:\n  winget install Microsoft.DotNet.SDK.8\n"
                     "then close this window and run this again.")
        print("Installing WiX Toolset v5 ...")
        subprocess.check_call(["dotnet", "tool", "install", "--global", "wix", "--version", "5.*"])
        wix = find_wix()
        if not wix:
            sys.exit("WiX installed but wix.exe was not found. Open a new window and try again.")
    out = os.path.join(HERE, "dist", "FuseTools-%s.msi" % version)
    cmd = [wix, "build", WXS, "-arch", "x64", "-o", out]
    subprocess.call([wix, "--version"])
    print(" ".join(cmd))
    subprocess.check_call(cmd, cwd=HERE)
    print("\nDONE:", out)


if __name__ == "__main__":
    main()
