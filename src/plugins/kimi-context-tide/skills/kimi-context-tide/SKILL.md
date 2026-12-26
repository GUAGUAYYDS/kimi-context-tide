---
name: kimi-context-tide
description: 用户手动开启／关闭小呆瓜牌局潮汐、查看开关状态时使用；需同批内核 0.5.3 适配才具备牌局 200K 触发与 ≥15K 逐字原文尾。默认关闭，未手动授权时对任何会话零动作。
disable-model-invocation: true
---

# 上下文潮汐 · 小呆瓜版 0.5.3（隔离修复版）

## 铁规矩

1. **平时由 Kimi 原生自动压缩，本插件不自动用。** 本技能 `disable-model-invocation: true`，模型不得自行用 Skill 工具拉起，也不得替用户默认 arm。
2. **三道条件同时满足才工作**：本会话被用户手动 arm；`SlayTheSpire2.exe` 在跑；当前回合是牌局。缺一条就是零动作，走原样原生压缩。
3. 用户说「开启潮汐／关闭潮汐／确认潮汐状态」等短语时，`UserPromptSubmit` 钩子会**直接确定性执行**开关／状态，不靠模型猜脚本参数，也不需要调用本 skill。非命令句子不匹配。
4. 未 arm 不落盘、不备份、不注入；`commit` 也会在代码层拒绝未 arm 或游戏不在写的写入。
5. 游戏退出由 arm 时启动的**本地零模型心跳监视器**在 ≤1 秒轮询中落盘 `armed=false / game-exited` 并自退；无心跳租约超过 5 秒时内核适配也不会触发。它不是“下次才撤”的延迟说法。
6. **arm 回执必须等到 `live[sid]` 心跳真的落盘**（同 armedAt 且 `armed.watchPid == live.pid`，租约新鲜）。子进程在锁内自己登记 `os.getpid()`，父进程绝不把 venv 启动壳的 Popen.pid 当 watchPid；超时则撤权并回“没有开启”。停止 watcher 前核验 python + 本插件 `tide.py _watch --session-id <sid>` 的命令行，身份不符不 kill。

## 必须同时交付的是两半

0.5.3 插件单独**没有** 200K 压缩／15K 留尾效果。它负责 arm、监视、账本、原生 PreCompact/PostCompact 留证；真正的压缩在**同批隔离内核补丁** `tide-kernel-policy.mjs` + `apply_kernel_patch.py` 里：

- 仅当磁盘租约说本会话 `armed`、游戏存活、当前回合是牌局时，实测用量到 **200,000 tokens**（199,999 不触发）由内核潮汐路径压缩旧段一次；
- 用 `estimateMessage` 的同一 token 计量保留至少 **15,000 tokens 的连续逐字原文尾**（不是摘要里提到，也不是估算字符数）；切点不会拆开工具调用/结果；校验时忽略 assistant 的 usage 数值锚，替换前会从被保留的 assistant 消息里剔除 usage 元数据（正文、工具调用、工具结果逐字不动）；不足 15,000 或尾不连续会在 `replaceHistory` 前拒绝；
- 七段／尾／切点审计失败后记 {armedAt, 本次触发 usedTokens} 冷却水位并推进同水位 lastCompactedTokenCount；同一授权下不再自动重试潮汐摘要（跨 `resetForTurn` 仍挡，tool 预算投影触发的也一样），等原生兜底；只有一次成功压缩，或 gate 带数字 `armedAt` 且换了新 arm 才解除——`not-card-turn` 等 inactive gate 不带 `armedAt`，不会误清冷却。`tokensBefore` 仍用原生 anchor 值，不用最新 200K usage 改写压缩请求预算；
- 牌局底账固定七节，第 7 节只指向现读 SpireLink（默认 `127.0.0.1:15527`，以现读配置为准），不抄旧牌面数字；
- 非牌局回合不走潮汐路径；下一次非牌局回合立即回原生。`tide.enabled` 般总闸不存在，arm=false 即零潮汐。
- 内核补丁有原 SHA-256 守卫、备份、`rollback_kernel_patch.py` 一键恢复。不要把“离线沙盒模拟压缩”说成线上已压。

## 手动命令（助手、用户通用）

脚本 `<插件根>/scripts/tide.py`。不传 `--session-id` 时从真实 wire 路径 `…/conv-…/agents/main/wire.jsonl` 自动取 conv。

```bash
python tide.py status --wire "<当前 wire.jsonl>" --json
python tide.py arm --wire "<当前 wire.jsonl>" --cwd "<cwd>" --user-requested
python tide.py disarm --wire "<当前 wire.jsonl>"
python tide.py ledger --cwd "<cwd>"        # 显式读底账，不自动注入
python tide.py commit --summary-file <七段.md> --wire "<当前 wire.jsonl>"
python tide.py instruction                 # 原七段指令
```

`status` 会报 `sessionId / armed / gameRunning / leaseFresh / effectiveCardTide / lastDisarm`。

## 授权期间的行为

- `arm` 之后本地 `_watch` 每 ~0.5 秒读一次 wire 的当前回合和游戏进程，只写 `state.json` 的 `live[session].heartbeatAt/cardActive`；**零模型调用、零网络、零 API 花费**。用户 `disarm`、游戏退出或授权被换掉即自退。
- 内核适配每次触发前读 `state.json`：`armed[sid]` 存在 + `live[sid].gameRunning` + `cardActive` + 心跳在 5 秒内；旧 `armedAt` 租约不算。读不到或过期都回原版。
- `PreCompact` 只在 arm + 游戏在 + 当前回合是牌局时 gzip 备份原 wire；`PostCompact` 只收标记过的牌局压缩摘要存七段底账。
- **已取消跨新会话自动 additionalContext 长文回填。** 新会话需要旧账时，显式跑 `tide.py ledger --cwd …`，由用户／助手自己决定怎么用，不冒充省 token。
- 牌局判定区分调用和提及：只有真的调用 SpireLink 的 HTTP 客户端、执行 `sts2_h.py` 等牌局脚本，或牌局工具名含 sts2 才算；`grep/cat/Select-String` 读 README 里出现 `SlayTheSpire2.exe`／15527 不算。

## 数据与源码边界

潮汐库由环境变量 `TIDE_STORE_DIR` 指定（未设置时用 `scripts/tide.py` 的 `DEFAULT_STORE`），含本地会话资料，不要公开整贴。历史文件不自动清理，清理前先征得用户同意。只改本插件自己的目录与同批内核补丁沙盒，不替换其他插件、不擅改正在使用的内核。
