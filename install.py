#!/usr/bin/env python3
"""Install the verified self-owned Kimi Tide distribution into Kimi Work.

Never restarts Kimi Work. All files come from dist/ produced by build.py; the
original files are backed up before replacement. Rollback restores both package
resources and the managed plugin.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DIST = ROOT / "dist"
# Optional overrides for local installs; defaults reflect the machine the
# 0.5.3 distribution was verified on.
RES = Path(os.environ.get("KIMI_RESOURCES_DIR", r"D:\KIMI\resources\resources"))
BUNDLE = Path(os.environ.get("KIMI_DAIMON_BUNDLE", r"D:\KimiData\daimon-bundle"))
KDIR = BUNDLE / "app/daimon/dist/kimi-code-v2"
VENDOR_MANIFEST_LIVE = BUNDLE / "app/daimon/kimi-code.vendor.json"
PLUGINS = Path(os.environ.get("KIMI_PLUGINS_DIR", r"D:\KimiData\daimon-share\daimon\runtime\kimi-code\home\plugins"))
MANAGED = PLUGINS / "managed/kimi-context-tide"
INSTALLED = PLUGINS / "installed.json"
CANONICAL_PLUGIN_SRC = DIST / "plugin/kimi-context-tide"


def sha(p: Path) -> str:
    h = hashlib.sha256()
    with p.open("rb") as f:
        for block in iter(lambda: f.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def atomic_copy(src: Path, dst: Path) -> None:
    tmp = dst.with_name(dst.name + ".kimi-tide-installing")
    shutil.copy2(src, tmp)
    os.replace(tmp, dst)


def verify_dist() -> dict:
    dist_info = json.loads((DIST / "tide-distribution.json").read_text(encoding="utf-8"))
    sums = json.loads((DIST / "SHA256SUMS.json").read_text(encoding="utf-8"))
    for rel, expected in sums.items():
        p = DIST / rel
        assert p.is_file() and sha(p) == expected, f"dist checksum mismatch: {rel}"
    manifest = json.loads((DIST / "daimon-package-manifest.json").read_text(encoding="utf-8"))
    core = manifest["components"]["core"]
    assert core["archiveSha256"] == sha(DIST / "daimon-core.tar.gz")
    assert core["archiveSha256"] == dist_info["coreArchiveSha256"]
    assert manifest["bundleStamp"] == dist_info["bundleStamp"]
    assert sha(DIST / "kernel/kernel-bundle.mjs") == dist_info["patchedKernelSha256"]
    assert sha(DIST / "kernel/tide-kernel-policy.mjs") == dist_info["policySha256"]
    assert sha(DIST / "kimi-code.vendor.json") == dist_info["vendorManifestSha256"]
    vendor = json.loads((DIST / "kimi-code.vendor.json").read_text(encoding="utf-8"))
    artifacts = [a for a in vendor["build"]["artifacts"] if a.get("name") == "kimi-code-v2-kernel-bundle"]
    assert len(artifacts) == 1
    assert artifacts[0]["path"] == "dist/kimi-code-v2/kernel-bundle.mjs"
    assert artifacts[0]["status"] == "present"
    assert artifacts[0]["sha256"] == dist_info["patchedKernelSha256"]
    return dist_info


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--verify-only", action="store_true")
    args = ap.parse_args()
    info = verify_dist()
    if args.verify_only:
        print(json.dumps({"ok": True, "verifyOnly": True, "coreArchiveSha256": info["coreArchiveSha256"]}, ensure_ascii=False))
        return 0

    stamp = time.strftime("%Y%m%d-%H%M%S")
    backup = ROOT / "backups" / f"pre-install-{stamp}"
    backup.mkdir(parents=True)
    shutil.copy2(RES / "daimon-core.tar.gz", backup / "daimon-core.tar.gz.before")
    shutil.copy2(RES / "daimon-package-manifest.json", backup / "daimon-package-manifest.json.before")
    shutil.copy2(INSTALLED, backup / "installed.json.before")
    shutil.copytree(MANAGED, backup / "managed-kimi-context-tide.before")
    shutil.copy2(KDIR / "kernel-bundle.mjs", backup / "kernel-bundle.mjs.before")
    if (KDIR / "tide-kernel-policy.mjs").exists():
        shutil.copy2(KDIR / "tide-kernel-policy.mjs", backup / "tide-kernel-policy.mjs.before")
    shutil.copy2(VENDOR_MANIFEST_LIVE, backup / "kimi-code.vendor.json.before")

    # Install runtime package first. Markers/stamps are untouched: normal restart
    # is idempotent; forced extraction reads the already-patched core archive.
    atomic_copy(DIST / "daimon-core.tar.gz", RES / "daimon-core.tar.gz")
    atomic_copy(DIST / "daimon-package-manifest.json", RES / "daimon-package-manifest.json")
    atomic_copy(DIST / "kernel/kernel-bundle.mjs", KDIR / "kernel-bundle.mjs")
    atomic_copy(DIST / "kernel/tide-kernel-policy.mjs", KDIR / "tide-kernel-policy.mjs")
    atomic_copy(DIST / "kimi-code.vendor.json", VENDOR_MANIFEST_LIVE)
    (BUNDLE / ".daimon-component-core").write_text(info["coreContentSha256"], encoding="utf-8")

    # Clean plugin swap from the same distribution.
    tmp_plugin = MANAGED.with_name("kimi-context-tide.tide-installing")
    if tmp_plugin.exists():
        shutil.rmtree(tmp_plugin)
    shutil.copytree(CANONICAL_PLUGIN_SRC, tmp_plugin)
    old_plugin = MANAGED.with_name("kimi-context-tide.tide-old")
    if old_plugin.exists():
        shutil.rmtree(old_plugin)
    if MANAGED.exists():
        os.replace(MANAGED, old_plugin)
    try:
        os.replace(tmp_plugin, MANAGED)
        shutil.rmtree(old_plugin)
    except Exception:
        if old_plugin.exists() and not MANAGED.exists():
            os.replace(old_plugin, MANAGED)
        raise

    installed = json.loads(INSTALLED.read_text(encoding="utf-8"))
    entries = [x for x in installed["plugins"] if x.get("id") == "kimi-context-tide"]
    assert len(entries) == 1
    entry = entries[0]
    entry["root"] = str(MANAGED)
    entry["originalSource"] = str(CANONICAL_PLUGIN_SRC)
    entry["enabled"] = True
    entry["updatedAt"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    tmp_installed = INSTALLED.with_name("installed.json.kimi-tide-installing")
    tmp_installed.write_text(json.dumps(installed, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp_installed, INSTALLED)

    # Post-install assertions.
    assert sha(RES / "daimon-core.tar.gz") == info["coreArchiveSha256"]
    assert sha(KDIR / "kernel-bundle.mjs") == info["patchedKernelSha256"]
    assert sha(KDIR / "tide-kernel-policy.mjs") == info["policySha256"]
    assert sha(VENDOR_MANIFEST_LIVE) == info["vendorManifestSha256"]
    live_vendor = json.loads(VENDOR_MANIFEST_LIVE.read_text(encoding="utf-8"))
    live_artifact = next(a for a in live_vendor["build"]["artifacts"] if a.get("name") == "kimi-code-v2-kernel-bundle")
    assert live_artifact["sha256"] == sha(KDIR / "kernel-bundle.mjs")
    assert sha(MANAGED / "scripts/tide.py") == sha(CANONICAL_PLUGIN_SRC / "scripts/tide.py")
    assert (BUNDLE / ".daimon-bundle-extracted").read_text().strip() == info["bundleStamp"]
    assert (BUNDLE / ".daimon-bundle-stamp").read_text().strip() == info["bundleStamp"]

    result = {
        "ok": True,
        "installedAt": time.strftime("%Y-%m-%d %H:%M:%S"),
        "backup": str(backup),
        "canonicalPluginSource": str(CANONICAL_PLUGIN_SRC),
        "coreArchiveSha256": info["coreArchiveSha256"],
        "kernelSha256": info["patchedKernelSha256"],
        "policySha256": info["policySha256"],
        "vendorManifestSha256": info["vendorManifestSha256"],
        "restarted": False,
    }
    (backup / "install-result.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
