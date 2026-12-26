#!/usr/bin/env python3
"""Build the self-owned Kimi Tide distribution from the clean bundle 1.0.24 baseline.

This is a build step, not a post-install fixer. It extracts the pristine core
archive, compiles the kernel adapter transformation into kernel-bundle.mjs in a
clean stage, writes the policy, and emits a complete component manifest whose
hashes, sizes and file counts match the emitted artifacts.
"""
from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import shutil
import subprocess
import tarfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent
VENDOR_ARCHIVE = ROOT / "vendor/daimon-core.1.0.24.original.tar.gz"
VENDOR_MANIFEST = ROOT / "vendor/daimon-package-manifest.1.0.24.original.json"
EXPECTED_VENDOR_ARCHIVE_SHA = "1b0f66a2edbe89ecd4ee740ff525b08366db990927bf20f21ecbf62c1ca5d44d"
EXPECTED_ORIGINAL_KERNEL = "92af6143b19b2b7b23788d7437ab0a86394647f5f6db03c5a5350da1dedacb1e"
EXPECTED_PATCHED_KERNEL = "7f5a01f9f37dbc6b9679903c3f30b1a30aad38491bc647649bf73a8ba2fe5c11"
EXPECTED_POLICY = "c205f69eba8e7b6bd60b8107ec897cbb06fe194a7c339a087c747ebe2ba34b53"
# Optional overrides for local installs; defaults reflect the machine the
# 0.5.3 distribution was verified on.
ELECTRON = Path(os.environ.get("KIMI_EXE", r"D:\KIMI\Kimi.exe"))
SYSTEM_TAR = Path(os.environ.get("SYSTEM_TAR", r"C:\Windows\System32\tar.exe"))


def sha_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def load_patcher():
    p = ROOT / "src/build/apply_kernel_patch.py"
    spec = importlib.util.spec_from_file_location("tide_kernel_source_patcher", p)
    mod = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(mod)
    return mod


def node_inventory(stage: Path) -> dict:
    env = dict(os.environ, ELECTRON_RUN_AS_NODE="1")
    cp = subprocess.run(
        [str(ELECTRON), str(ROOT / "src/build/inventory.mjs"), str(stage)],
        check=True, capture_output=True, text=True, encoding="utf-8", env=env,
    )
    return json.loads(cp.stdout)


def write_tar_from_stage(stage: Path, out: Path) -> None:
    if out.exists():
        out.unlink()
    entries = sorted(stage.rglob("*"), key=lambda p: (p.relative_to(stage).as_posix()))
    with tarfile.open(out, "w:gz", format=tarfile.PAX_FORMAT) as tf:
        for p in entries:
            rel = p.relative_to(stage).as_posix()
            tf.add(p, arcname="./" + rel, recursive=False)


def main() -> int:
    assert sha(VENDOR_ARCHIVE) == EXPECTED_VENDOR_ARCHIVE_SHA, "vendor baseline archive hash mismatch"
    build = ROOT / "build"
    if build.exists():
        shutil.rmtree(build)
    stage = build / "core-stage"
    verify = build / "archive-verify"
    stage.mkdir(parents=True)
    subprocess.run([str(SYSTEM_TAR), "-xzf", str(VENDOR_ARCHIVE), "-C", str(stage)], check=True)

    kdir = stage / "app/daimon/dist/kimi-code-v2"
    kernel_path = kdir / "kernel-bundle.mjs"
    assert sha(kernel_path) == EXPECTED_ORIGINAL_KERNEL
    vendor_manifest_path = stage / "app/daimon/kimi-code.vendor.json"
    vendor_manifest = json.loads(vendor_manifest_path.read_text(encoding="utf-8"))
    kernel_artifacts = [
        a for a in vendor_manifest["build"]["artifacts"]
        if a.get("name") == "kimi-code-v2-kernel-bundle"
    ]
    assert len(kernel_artifacts) == 1
    kernel_artifact = kernel_artifacts[0]
    assert kernel_artifact["path"] == "dist/kimi-code-v2/kernel-bundle.mjs"
    assert kernel_artifact["sha256"] == EXPECTED_ORIGINAL_KERNEL
    assert kernel_artifact["status"] == "present"

    patcher = load_patcher()
    patched_text = patcher.patch_source(kernel_path.read_text(encoding="utf-8"))
    kernel_path.write_bytes(patched_text.encode("utf-8"))
    shutil.copy2(ROOT / "src/kernel/tide-kernel-policy.mjs", kdir / "tide-kernel-policy.mjs")
    assert sha(kernel_path) == EXPECTED_PATCHED_KERNEL, sha(kernel_path)
    assert sha(kdir / "tide-kernel-policy.mjs") == EXPECTED_POLICY

    # The desktop extractor validates kernel-bundle.mjs against this inner
    # artifact declaration, independently of daimon-package-manifest.json.
    # Keep the declaration in the same source transformation as the kernel.
    kernel_artifact["sha256"] = EXPECTED_PATCHED_KERNEL
    vendor_manifest_path.write_text(
        json.dumps(vendor_manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )

    # The inner stamp stays identical to manifest.bundleStamp so an unchanged stamp
    # never forces re-extraction, while forced extraction also has patched files.
    stamp = (stage / ".daimon-bundle-stamp").read_text(encoding="utf-8").strip()
    manifest = json.loads(VENDOR_MANIFEST.read_text(encoding="utf-8"))
    assert manifest["bundleStamp"] == stamp

    inv = node_inventory(stage)
    dist = ROOT / "dist"
    if dist.exists():
        shutil.rmtree(dist)
    (dist / "kernel").mkdir(parents=True)
    archive_out = dist / "daimon-core.tar.gz"
    write_tar_from_stage(stage, archive_out)

    # Verify using the exact Windows tar path used by the app extractor.
    verify.mkdir()
    subprocess.run([str(SYSTEM_TAR), "-xzf", str(archive_out), "-C", str(verify)], check=True)
    inv2 = node_inventory(verify)
    assert inv == inv2, (inv, inv2)
    vkdir = verify / "app/daimon/dist/kimi-code-v2"
    assert sha(vkdir / "kernel-bundle.mjs") == EXPECTED_PATCHED_KERNEL
    assert sha(vkdir / "tide-kernel-policy.mjs") == EXPECTED_POLICY
    verified_vendor = json.loads((verify / "app/daimon/kimi-code.vendor.json").read_text(encoding="utf-8"))
    verified_artifact = next(
        a for a in verified_vendor["build"]["artifacts"]
        if a.get("name") == "kimi-code-v2-kernel-bundle"
    )
    assert verified_artifact["sha256"] == sha(vkdir / "kernel-bundle.mjs")
    assert (verify / ".daimon-bundle-stamp").read_text(encoding="utf-8").strip() == stamp

    core = manifest["components"]["core"]
    core["contentSha256"] = inv["contentSha256"]
    core["fileCount"] = inv["fileCount"]
    core["uncompressedBytes"] = inv["uncompressedBytes"]
    core["archiveSha256"] = sha(archive_out)
    manifest_out = dist / "daimon-package-manifest.json"
    manifest_out.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    # Keep a standalone copy of the patched kernel for installation and audit.
    shutil.copy2(kernel_path, dist / "kernel/kernel-bundle.mjs")
    shutil.copy2(kdir / "tide-kernel-policy.mjs", dist / "kernel/tide-kernel-policy.mjs")
    shutil.copy2(vendor_manifest_path, dist / "kimi-code.vendor.json")

    plugin_src = ROOT / "src/plugins/kimi-context-tide"
    plugin_out = dist / "plugin/kimi-context-tide"
    shutil.copytree(plugin_src, plugin_out)
    manifest_plugin = json.loads((plugin_out / "kimi.plugin.json").read_text(encoding="utf-8"))
    assert manifest_plugin["version"] == "0.5.3"
    assert (plugin_out / "kernel/kernel-adapter.json").is_file()
    assert (plugin_out / "kernel/tide-kernel-policy.mjs").is_file()

    distribution = {
        "schemaVersion": 1,
        "distribution": "kimi-context-tide-self-owned",
        "bundleVersion": "1.0.24",
        "pluginVersion": manifest_plugin["version"],
        "kernelAdapterVersion": "0.5.3",
        "builtAt": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "bundleStamp": stamp,
        "baselineArchiveSha256": EXPECTED_VENDOR_ARCHIVE_SHA,
        "originalKernelSha256": EXPECTED_ORIGINAL_KERNEL,
        "patchedKernelSha256": EXPECTED_PATCHED_KERNEL,
        "policySha256": EXPECTED_POLICY,
        "vendorManifestSha256": sha(vendor_manifest_path),
        "coreContentSha256": core["contentSha256"],
        "coreArchiveSha256": core["archiveSha256"],
        "coreFileCount": core["fileCount"],
        "coreUncompressedBytes": core["uncompressedBytes"],
        "installStrategy": "prebuilt-patched-core-archive; stamp unchanged; arm verifies kernel hashes",
    }
    (dist / "tide-distribution.json").write_text(json.dumps(distribution, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    shutil.copy2(dist / "tide-distribution.json", plugin_out / "tide-distribution.json")

    # Recompute after plugin metadata is complete; distribution.json outside plugin is canonical.
    sums = {}
    for p in sorted(dist.rglob("*")):
        if p.is_file() and p.name != "SHA256SUMS.json":
            sums[p.relative_to(dist).as_posix()] = sha(p)
    (dist / "SHA256SUMS.json").write_text(json.dumps(sums, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    env = dict(os.environ, ELECTRON_RUN_AS_NODE="1")
    for p in (vkdir / "kernel-bundle.mjs", vkdir / "tide-kernel-policy.mjs"):
        subprocess.run([str(ELECTRON), "--check", str(p)], check=True, env=env, capture_output=True)

    print(json.dumps({"ok": True, "dist": str(dist), **distribution}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
