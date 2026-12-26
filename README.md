# Kimi Context Tide · `kimi-context-tide`

A context-compaction plugin for **Kimi Work**, plus its matching `kimi-code-v2` kernel policy adapter, built for long *Slay the Spire 2* sessions. This repository is a **source snapshot of the 0.5.3 plugin and kernel adapter** (2026-12-25).

> **中文简介**：KIMI 的「上下文潮汐」插件 0.5.3 源码。默认关闭；只有用户手动开启、游戏在跑、当前回合确实是打牌回合、且本地心跳租约新鲜时，才在实测上下文达到 200,000 tokens 时触发一次牌局压缩，并保留至少 15,000 tokens 的逐字原文尾。平时完全走 Kimi 原生压缩。本仓库只收源码、构建/安装脚本与测试；**不含** Kimi Work 本体、vendor 基线包或已构建的 `dist/`。

## Status

- Plugin version **0.5.3**; kernel adapter version **0.5.3**; targets the Kimi Work **1.0.24** `kimi-code-v2` bundle baseline.
- Verified offline on the author's machine: **plugin unit tests 18/18**, **kernel sandbox e2e 25/25** (sandbox loop with deterministic fake summaries — this is a simulation, **not** a live LLM compaction run). Recorded in [VERIFICATION-0.5.3.json](VERIFICATION-0.5.3.json).
- 0.5.3 was a build-and-verify candidate; the 0.5.2 install was the live one at snapshot time. Do not treat the test results here as a claim about a live run.
- Original plugin manifest author: **小呆瓜**. The 0.5.x isolation fixes and kernel adapter were maintained by **汛 (Xun)**. MIT licensed; see [LICENSE](LICENSE).

## How it works

The plugin and the kernel policy are two halves:

- **Plugin half** (`src/plugins/kimi-context-tide/`): default off. It handles explicit user commands (arm / disarm / status), a zero-model local watcher that holds a heartbeat lease, `PreCompact` / `PostCompact` evidence and the seven-section ledger. It never calls a model or the network.
- **Kernel half** (`src/kernel/tide-kernel-policy.mjs` + the patch applied by `src/build/apply_kernel_patch.py`): the policy adapter reads the lease and decides whether this exact session, on this exact armed generation, with the game alive and a fresh heartbeat, on a card-play turn, is allowed to take the tide path.

When the gate is active:

1. At **200,000 tokens** (measured; 199,999 does not trigger) the tide path compacts an old span once.
2. At least **15,000 tokens of contiguous verbatim tail** are kept, cut on safe message boundaries.
3. The summary must be the fixed seven-section ledger. If the ledger or tail audit fails, that armed generation records a cooldown at the same token level and falls back to native compaction rather than retrying in a loop.
4. Ordinary turns, unarmed sessions, game-off moments and card-only discussions stay on stock Kimi compaction.

The original Chinese operating instructions are in [`src/plugins/kimi-context-tide/skills/kimi-context-tide/SKILL.md`](src/plugins/kimi-context-tide/skills/kimi-context-tide/SKILL.md).

## Repository layout

```
src/plugins/kimi-context-tide/   Kimi Work plugin tree (manifest, hooks, script, skill, tests)
src/kernel/tide-kernel-policy.mjs   JS policy half, imported by the patched kernel
src/kernel/kernel-bundle.0.5.2.patch   readable unified diff of the kernel patch
src/build/                       hash-guarded patch apply / rollback / inventory tools
build.py                         builds dist/ from a clean local 1.0.24 baseline
install.py                       installs dist/ into a local Kimi Work install, makes backups, never restarts
tests/e2e-0.5.3.mjs              offline kernel sandbox e2e
VERIFICATION-0.5.3.json          offline verification summary (absolute log paths omitted)
```

### What is intentionally not in the repository

The `vendor/` baseline archive (a Kimi Work distribution), the generated `dist/`, `build/` stage, `backups/` and `__pycache__/` are ignored. `build.py` expects you to supply your own copies at:

- `vendor/daimon-core.1.0.24.original.tar.gz`
- `vendor/daimon-package-manifest.1.0.24.original.json`

and expects the original kernel SHA-256 `92af6143…acb1e`. If your Kimi Work build differs, the build fails its hash guard on purpose. There is no hosted binary release here.

## Configuration

The code keeps defaults from the author's Windows machine. Set these environment variables for your own install before launching/build testing:

| Variable | Used by | Meaning |
|---|---|---|
| `TIDE_STORE_DIR` | plugin | state/ledger store directory |
| `KIMI_TIDE_STATE` | kernel policy | full path to the same `state.json` (must match the store) |
| `KIMI_CODE_HOME` | plugin | Kimi home with `sessions/` |
| `TIDE_KIMI_CONFIG` | plugin | alternative `config.toml` path |
| `TIDE_KERNEL_DIR` / `DAIMON_ADAPTER_PACKAGE_ROOT` | plugin | where to verify the patched kernel on disk |
| `KIMI_WORK_PYTHON` | tests | optional Windows Python used by the watcher test; the test is skipped when absent |
| `KIMI_EXE` | build.py | local `Kimi.exe` (with `ELECTRON_RUN_AS_NODE=1` for syntax checks) |
| `KIMI_RESOURCES_DIR`, `KIMI_DAIMON_BUNDLE`, `KIMI_PLUGINS_DIR` | install.py | paths of the local Kimi Work resources, Daimon bundle and plugins directory |
| `SYSTEM_TAR` | build.py | `tar.exe` path (default `C:\Windows\System32\tar.exe`) |

## Running the tests

From the repository root, with Python 3.12 (standard library only for the plugin tests):

```bash
python -m unittest discover -s src/plugins/kimi-context-tide/tests -v
```

The 0.5.3 kernel sandbox e2e needs a patched `kernel-bundle.mjs` in `sandbox/kimi-code-v2/` or the path given in `TIDE_TEST_BUNDLE`, plus `dist/kernel/tide-kernel-policy.mjs` (both are build outputs and are not committed):

```bash
node tests/e2e-0.5.3.mjs
```

## WARNING — kernel patch

The kernel half patches a local Kimi Work installation's `kimi-code-v2/kernel-bundle.mjs`. It is tied to the exact baseline hash; a Kimi Work upgrade can break it. `install.py` replaces files inside that installation after making a backup, and never restarts the app. Read the code first and use it at your own risk. This project is **not affiliated with or endorsed by Moonshot AI / Kimi**. No vendor binaries are redistributed here.

## License

MIT — see [LICENSE](LICENSE). Copyright (c) 2026 dsh-xun-compaction contributors.
