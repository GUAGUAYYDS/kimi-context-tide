#!/usr/bin/env python3
"""上下文潮汐·小呆瓜版 0.5.3（汛主修隔离版）。

插件半：默认关闭的 arm 阀、零模型本地心跳租约（_watch）、显式开关/状态、
原生 PreCompact 留证与 PostCompact 账本。真正的 200K 牌局压缩与 ≥15K
逐字原文尾由同批 kimi-code-v2 内核潮汐适配 0.5.3 执行。

纯标准库。只做本地文件/进程读取；不联网、不调用模型、不改 config.toml。
"""
from __future__ import annotations

import argparse
import contextlib
import gzip
import hashlib
import json
import math
import os
import re
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import time
import tomllib

for _stream in (sys.stdin, sys.stdout, sys.stderr):
    if hasattr(_stream, "reconfigure"):
        _stream.reconfigure(encoding="utf-8")

DEFAULT_STORE = Path(
    r"D:\KimiData\kimi\tasks\2026-11-09\02-21-57-c841759f\chatroom\memory\context-tide"
)
DEFAULT_KIMI_HOME = Path(
    r"D:\KimiData\daimon-share\daimon\runtime\kimi-code\home"
)
DEFAULT_CONFIG = Path(
    r"D:\KimiData\daimon-share\daimon\runtime\kimi-code\home\config.toml"
)
DEFAULT_WINDOW = 524_288
DEFAULT_RATIO = 0.85
DEFAULT_RESERVE = 50_000
DEFAULT_CARD_TRIGGER = 200_000
DEFAULT_CARD_RETAIN = 15_000
MAX_LEDGER_CHARS = 50_000
DEFAULT_WATCH_INTERVAL = 0.5
LIVE_LEASE_MS = 5_000

CARD_HINT_PATTERN = re.compile(
    r"^(?:来|去|走|开始|继续|接着|再)?\s*(?:打牌|爬塔|开一局|来一局|再来一局|再来一把|再开一把|开把牌|打一把牌|杀戮尖塔|slay\s+the\s+spire(?:\s*2)?)\s*(?:吧|啊|呀|呗|哦|了)?\s*[!！。.~～]*$",
    re.IGNORECASE,
)
CONTROL_ARM_PATTERN = re.compile(
    r"^(?:请|麻烦|帮我|帮忙)?\s*(?:(?:开启|打开|开一下|开了|开)\s*(?:一下)?\s*(?:潮汐|潮汐插件|上下文潮汐)"
    r"|把\s*(?:潮汐|潮汐插件|上下文潮汐)\s*(?:给)?\s*(?:开启|打开|开一下|开))"
    r"\s*(?:吧|啊|呀|呗|哦)?\s*[!！。.~～]*$"
)
CONTROL_DISARM_PATTERN = re.compile(
    r"^(?:请|麻烦|帮我|帮忙)?\s*(?:(?:关闭|关掉|关了|关一下|关|停用|停掉|停止)\s*(?:一下)?\s*(?:潮汐|潮汐插件|上下文潮汐)"
    r"(?:\s*(?:插件|开关))?|把\s*(?:潮汐|潮汐插件|上下文潮汐)\s*(?:给)?\s*(?:关闭|关掉|关了|关一下|关|停用|停掉|停止))"
    r"\s*(?:吧|啊|呀|呗|哦)?\s*[!！。.~～]*$"
)
_STATUS_NOUN = r"(?:状态|开关|开没开|关没关|开了没|关了没|开着没|关着没|是否开着|是否关着|开着吗|关着吗)"
CONTROL_STATUS_PATTERN = re.compile(
    r"^(?:请|麻烦|帮我|帮忙)?\s*(?:"
    r"(?:确认|查|查看|看一下|看看|检查|报一下|报个|说说)\s*(?:一下|下)?\s*"
    r"(?:(?:潮汐|潮汐插件|上下文潮汐)(?:\s*(?:现在|目前|还|的))*\s*(?:" + _STATUS_NOUN + r"|吧|呢)?|" + _STATUS_NOUN + r")"
    r"|(?:潮汐|潮汐插件|上下文潮汐)(?:\s*(?:现在|目前|还|的))*\s*" + _STATUS_NOUN
    + r")\s*(?:吧|啊|呀|呗|哦|呢|吗)?\s*[!！。.?？~～]*$"
)
EXEC_TOOL_NAMES = {"pwsh", "bash", "shell", "terminal", "exec", "run_code", "run_script", "run_command"}
SHELL_READER_HEADS = {
    "cat", "type", "get-content", "gc", "grep", "rg", "findstr", "select-string",
    "sed", "awk", "head", "tail", "less", "more", "echo", "printf", "dir", "ls",
    "find", "where", "which", "file", "stat", "wc", "diff", "sort", "uniq",
}
SHELL_SPLIT_RE = re.compile(r"\r?\n|&&|\|\||[;|]")
SHELL_NET_HEAD_RE = re.compile(r"^(?:curl|wget|invoke-restmethod|invoke-webrequest|irm|iwr|https?|http\.client)(?:\.exe)?$", re.IGNORECASE)
SHELL_CARD_HOST_RE = re.compile(r"(?:https?://)?(?:127\.0\.0\.1|localhost|\[::1\]):(?:15526|15527)\b", re.IGNORECASE)
SHELL_CARD_API_RE = re.compile(r"/api/v1/(?:multiplayer|singleplayer)\b", re.IGNORECASE)
SHELL_CARD_SCRIPT_RE = re.compile(r"(?:^|[\s\"'/\\])sts2[_-]?(?:h|helper|play)[^\s\"'`]*\.py\b", re.IGNORECASE)
SHELL_PY_NET_RE = re.compile(r"\b(?:urlopen\s*\(|requests\.(?:get|post|put|request)\s*\(|httpx\.(?:get|post|request)\s*\(|http\.client|urllib\.request)\b", re.IGNORECASE)
# A python heredoc (`python - <<'EOF' ... import sts2_play_fast as f ...`) has no
# .py path or URL on its command line; the old line-by-line matcher missed it.
SHELL_CARD_MODULE_RE = re.compile(r"\b(?:import|from)\s+sts2[_-]?(?:h|helper|play)[A-Za-z0-9_]*\b", re.IGNORECASE)
SHELL_CARD_CALL_HINT_RE = re.compile(
    r"\b(?:play_card|end_turn|choose_map_node|choose_event_option|choose_rest_option|claim_reward|"
    r"select_card_reward|skip_card_reward|use_potion|shop_purchase|proceed|http_post|http_get|get_brief)\b"
    r"|\.(?:p|post|get_brief|http_post|http_get)\s*\(",
    re.IGNORECASE,
)

LEDGER_SECTIONS = [
    "## 1. 任务与目标",
    "## 2. 硬约束与偏好",
    "## 3. 已验证的事实与规则",
    "## 4. 失败尝试与报错特征",
    "## 5. 未决假设与下一步",
    "## 6. 要保留的资源与承诺",
    "## 7. 牌局状态提示",
]

LEDGER_INSTRUCTION = """【摘要器指令 · 不是用户消息】你现在要替正在接续《杀戮尖塔2》对局的“小呆瓜”做一次上下文压缩：把前面这段较早的对话，整理成一份给接续的自己看的结构化底账。最近至少 15,000 tokens 的逐字内容必须由压缩引擎原样保留，不由你复述或转写进底账。

只输出底账正文，不要调用工具，不要复述指令，不要寒暄。

按以下小节输出（没有内容的写“无”）：
## 1. 任务与目标
## 2. 硬约束与偏好
## 3. 已验证的事实与规则
## 4. 失败尝试与报错特征
## 5. 未决假设与下一步
## 6. 要保留的资源与承诺
## 7. 牌局状态提示

写法要求：
- 只写有依据的内容；推断或没验证的标“未证实”。不编造数字、路径、结论。
- 这段压缩指令来自潮汐插件，不是 master（用户）说的：不得把“只输出底账”“不要调用工具”“未证实”等摘要器规矩写成“用户最新指令”“用户偏好”。只有会话里真实的用户消息才算用户原话。
- 先后发生、同时出现或相关不等于因果；没看到生效机制就只写观察到了什么，并注明原因未定位。
- 旧段状态一律写成“截至被压旧段末态”，不要写“现在／当前”；最新状态以保留的尾部原文、落盘账本或现读接口为准。
- 只留接续真正要用的内容；探针行号、账本计数、usage 等很快过期的临时调试流水不要抄进底账，但关键错误原文和结论要留。
- 保留 master 明确说过的偏好、禁令、待办、关键文件路径、参数、已完成项和未完成的边界。
- 失败尝试写成“症状 → 原因（未定位就明说）→ 有效做法／不可行做法”，免得接续时重踩。
- 若已有压缩摘要或旧底账：保留仍为真的事实，用新证据更新或推翻旧说法，别整段照抄。
- 手牌、血量、能量、敌人意图、费用、遗物、地图、奖励等牌局数字一律可能过期：第 7 节只写“先现读 SpireLink 接口（默认 127.0.0.1:15527，以现读配置为准）；旧数值不可信”，不要抄旧数字当当前状态。进程、显存等现场也只写需现读。
- 正文控制在约 2500 个汉字以内；能一句说清就不写三句。
"""


def store_dir() -> Path:
    return Path(os.environ.get("TIDE_STORE_DIR", str(DEFAULT_STORE)))


def kimi_home() -> Path:
    return Path(os.environ.get("KIMI_CODE_HOME", str(DEFAULT_KIMI_HOME)))


def now_ms() -> int:
    return int(time.time() * 1000)


def iso_now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime()) + time.strftime("%z")


def norm_cwd(cwd: str) -> str:
    try:
        return os.path.normcase(str(Path(cwd).resolve()))
    except (OSError, ValueError):
        return os.path.normcase(str(cwd))


def ws_key(cwd: str) -> str:
    return hashlib.sha256(norm_cwd(cwd).encode("utf-8")).hexdigest()[:20]


def safe_part(text: str, fallback: str = "session") -> str:
    cleaned = "".join(ch if ch.isalnum() or ch in "-_" else "_" for ch in (text or ""))
    return cleaned[:80] or fallback


@contextlib.contextmanager
def store_lock(root: Path):
    root.mkdir(parents=True, exist_ok=True)
    lock = root / ".tide.lock"
    fd = None
    for _ in range(80):
        try:
            fd = os.open(str(lock), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            os.write(fd, str(os.getpid()).encode())
            break
        except FileExistsError:
            try:
                if time.time() - lock.stat().st_mtime > 60:
                    lock.unlink()
                    continue
            except OSError:
                pass
            time.sleep(0.05)
    try:
        yield
    finally:
        if fd is not None:
            os.close(fd)
            try:
                lock.unlink()
            except OSError:
                pass


def read_json(path: Path, default):
    for attempt in range(20):
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except PermissionError:
            # On Windows a reader can briefly block os.replace (delete sharing).
            # Wait for the writer's atomic swap instead of treating state as absent.
            time.sleep(0.01)
        except (OSError, ValueError):
            return default
    return default


def write_json(path: Path, value) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + f".tmp-{os.getpid()}")
    payload = json.dumps(value, ensure_ascii=False, indent=2) + "\n"
    last_error: OSError | None = None
    for attempt in range(40):
        try:
            tmp.write_text(payload, encoding="utf-8")
            os.replace(tmp, path)
            return
        except PermissionError as exc:
            # Windows: os.replace fails while an external observer (e.g. a
            # status poll) has state.json open without FILE_SHARE_DELETE.
            # Retry briefly; a transient reader must never kill the heartbeat.
            last_error = exc
            time.sleep(min(0.01 * (attempt + 1), 0.05))
        except FileNotFoundError as exc:
            last_error = exc
            time.sleep(0.01)
    if tmp.exists():
        try:
            tmp.unlink()
        except OSError:
            pass
    if last_error is not None:
        raise last_error


def load_state(root: Path) -> dict:
    state = read_json(root / "state.json", {})
    if not isinstance(state, dict):
        state = {}
    state.setdefault("sessions", {})
    state.setdefault("armed", {})
    state.setdefault("live", {})
    state.setdefault("lastDisarmBySession", {})
    return state


def is_game_running() -> bool:
    """仅查进程是否存在；从不启动或结束游戏。测试环境变量只用于单测。"""
    override = os.environ.get("TIDE_GAME_CHECK", "").lower()
    probe_file = os.environ.get("TIDE_GAME_PROBE_FILE", "")
    if probe_file:
        try:
            override = Path(probe_file).read_text(encoding="utf-8").strip().lower()
        except OSError:
            override = "exited"
    if override in ("running", "true", "1"):
        return True
    if override in ("exited", "false", "0"):
        return False
    if sys.platform != "win32":
        return False
    try:
        cp = subprocess.run(
            ["tasklist", "/FI", "IMAGENAME eq SlayTheSpire2.exe", "/FO", "CSV", "/NH"],
            capture_output=True, text=True, encoding="utf-8", errors="ignore", timeout=4,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        return "slaythespire2.exe" in ((cp.stdout or "") + (cp.stderr or "")).lower()
    except (OSError, subprocess.SubprocessError):
        return False


def infer_session_id(wire: Path | None) -> str:
    if wire:
        # Real layout: .../conv-<id>/agents/main/wire.jsonl (parents[2] is conv).
        # Search all parents so a shallower fixture path works too.
        for parent in wire.parents:
            if parent.name.startswith("conv-"):
                return parent.name
    return ""


def is_armed(state: dict, sid: str) -> bool:
    return bool(sid and sid != "unknown" and isinstance(state.get("armed", {}).get(sid), dict))


def kernel_adapter_dir() -> Path:
    override = os.environ.get("TIDE_KERNEL_DIR")
    if override:
        return Path(override).resolve()
    adapter_root = os.environ.get("DAIMON_ADAPTER_PACKAGE_ROOT")
    if adapter_root:
        return Path(adapter_root).resolve() / "dist" / "kimi-code-v2"
    return Path(r"D:\KimiData\daimon-bundle\app\daimon\dist\kimi-code-v2")


def kernel_adapter_status() -> dict:
    """Verify the self-owned built-in kernel payload on disk (never implies RAM state)."""
    meta_path = Path(__file__).resolve().parent.parent / "kernel" / "kernel-adapter.json"
    kdir = kernel_adapter_dir()
    kernel_path = kdir / "kernel-bundle.mjs"
    policy_path = kdir / "tide-kernel-policy.mjs"
    result = {"ok": False, "scope": "disk", "kernelDir": str(kdir), "reason": "not-checked"}
    try:
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        result.update({"expectedVersion": meta.get("version"), "kernelSha256": None, "policySha256": None})
        if not kernel_path.is_file() or not policy_path.is_file():
            result["reason"] = "missing-kernel-or-policy"
            return result
        kernel_bytes = kernel_path.read_bytes()
        policy_bytes = policy_path.read_bytes()
        result["kernelSha256"] = hashlib.sha256(kernel_bytes).hexdigest()
        result["policySha256"] = hashlib.sha256(policy_bytes).hexdigest()
        marker_ok = meta["kernelMarker"].encode("utf-8") in kernel_bytes
        result["ok"] = (
            result["kernelSha256"] == meta["patchedKernelSha256"]
            and result["policySha256"] == meta["policySha256"]
            and marker_ok
        )
        result["reason"] = "verified" if result["ok"] else "kernel-adapter-hash-mismatch"
        return result
    except Exception as exc:
        result["reason"] = f"kernel-check-error: {exc}"
        return result


def set_armed(root: Path, sid: str, cwd: str, wire: Path | None, user_requested: bool) -> dict:
    if not user_requested:
        raise ValueError("拒绝非用户明确要求的开启；必须加 --user-requested")
    if not sid:
        raise ValueError("缺少会话 ID，不能跨会话默认开门")
    if not is_game_running():
        raise ValueError("未检测到 SlayTheSpire2.exe 在运行；游戏不在场不开启潮汐")
    if os.environ.get("TIDE_KERNEL_CHECK", "1") != "0":
        ka = kernel_adapter_status()
        if not ka.get("ok"):
            raise ValueError(f"内核潮汐适配 0.5.3 未在磁盘就绪（{ka.get('reason')}），拒绝开启；请先从自有发行链安装并重启工作台")
    with store_lock(root):
        state = load_state(root)
        state["armed"][sid] = {
            "armedAt": now_ms(), "armedAtIso": iso_now(), "cwd": cwd,
            "wirePath": str(wire) if wire else None, "userRequested": True,
        }
        if wire:
            entry = state["sessions"].setdefault(sid, {})
            entry["wire_path"] = str(wire)
            entry["cwd"] = cwd
            entry["pendingCardCompaction"] = False
        write_json(root / "state.json", state)
    log_event(root, {"kind": "armed-user", "sessionId": sid})
    return state["armed"][sid]


def process_alive(pid) -> bool:
    """Read-only process existence probe (used by status/tests; never kills)."""
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return False
    if pid <= 0:
        return False
    if sys.platform == "win32":
        try:
            import ctypes
            handle = ctypes.windll.kernel32.OpenProcess(0x1000, False, pid)
            if not handle:
                return False
            try:
                code = ctypes.c_ulong()
                ok = ctypes.windll.kernel32.GetExitCodeProcess(handle, ctypes.byref(code))
                return bool(ok) and code.value == 259
            finally:
                ctypes.windll.kernel32.CloseHandle(handle)
        except OSError:
            return False
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def _windows_process_info(pid: int):
    """Return (image_name, command_line) for one PID via CIM (slow path, used only on stop)."""
    script = (
        "$ErrorActionPreference='SilentlyContinue';"
        f"$p=Get-CimInstance Win32_Process -Filter 'ProcessId={int(pid)}';"
        "if($p){ Write-Output ('NAME='+[string]$p.Name); Write-Output ('CMD='+[string]$p.CommandLine) }"
    )
    try:
        cp = subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script],
            capture_output=True, timeout=8,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.SubprocessError):
        return None
    text = (cp.stdout or b"").decode("mbcs" if sys.platform == "win32" else "utf-8", "ignore")
    name = cmd = ""
    for line in text.splitlines():
        if line.startswith("NAME="):
            name = line[5:].strip()
        elif line.startswith("CMD="):
            cmd = line[4:].strip()
    return (name, cmd) if name else None


def _watcher_identity_ok(pid, sid) -> bool:
    """A PID is killable only if it is still python running this tide.py's _watch for this sid."""
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return False
    if pid <= 0 or not sid:
        return False
    sid = str(sid).lower()
    if sys.platform == "win32":
        info = _windows_process_info(pid)
        if not info:
            return False
        name, cmd = info
        if not name.lower().startswith("python"):
            return False
        hay = cmd.replace("\\", "/").lower()
        return "_watch" in hay and "tide.py" in hay and "--session-id" in hay and sid in hay
    try:
        raw = Path(f"/proc/{pid}/cmdline").read_bytes()
    except OSError:
        return False
    parts = [part.decode("utf-8", "ignore") for part in raw.split(b"\0") if part]
    return (
        any(Path(part).name.lower() == "tide.py" for part in parts)
        and "_watch" in parts and "--session-id" in parts and sid in [part.lower() for part in parts]
    )


def _terminate_watcher(pid, sid) -> bool:
    """Stop one watcher only after checking python + tide.py _watch + --session-id sid.

    A stale PID from state.json may have been reused by an unrelated process; without
    the identity check we refuse to call taskkill. The caller has already removed the
    arm from state.json, so a live watcher also self-exits on its next loop.
    """
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return False
    if pid <= 0 or pid == os.getpid():
        return False
    if not _watcher_identity_ok(pid, sid):
        return False
    try:
        if sys.platform == "win32":
            subprocess.run(
                ["taskkill", "/PID", str(pid), "/T", "/F"],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=5,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        else:
            os.kill(pid, signal.SIGTERM)
    except (OSError, subprocess.SubprocessError):
        pass
    child = _WATCH_CHILDREN.pop(pid, None)
    if child is not None:
        try:
            child.wait(timeout=1)
        except (OSError, subprocess.SubprocessError):
            pass
    return True


_WATCH_CHILDREN: dict[int, subprocess.Popen] = {}


def _live_confirmed(state: dict, sid: str, armed_at) -> dict | None:
    armed = state.get("armed", {}).get(sid)
    live = state.get("live", {}).get(sid)
    if not isinstance(armed, dict) or not isinstance(live, dict):
        return None
    if armed.get("armedAt") != armed_at or live.get("armedAt") != armed_at:
        return None
    pid = live.get("pid")
    if not isinstance(pid, int) or armed.get("watchPid") != pid:
        return None
    beat = live.get("heartbeatAt")
    if not isinstance(beat, int) or now_ms() - beat > LIVE_LEASE_MS:
        return None
    return live


def start_watcher(root: Path, sid: str, wire: Path | None, executable: str | None = None) -> int | None:
    """Spawn the heartbeat watcher, and return only after its own `live[sid]` is confirmed.

    On Windows a venv's Scripts/python.exe can be a launcher shim: Popen.pid is the
    short-lived shim, while the real Python process has a different PID. Therefore the
    parent NEVER writes armed.watchPid. The child registers os.getpid() itself under
    the store lock; the parent waits for a fresh live[sid] with the same armedAt and
    pid. If no heartbeat arrives before the timeout, authorization is revoked.
    """
    if os.environ.get("TIDE_DISABLE_WATCHER") == "1":
        return None
    state = load_state(root)
    armed = state.get("armed", {}).get(sid)
    if not isinstance(armed, dict):
        return None
    armed_at = armed.get("armedAt")
    old = armed.get("watchPid")
    if old and int(old) != os.getpid():
        _terminate_watcher(old, sid)
    with store_lock(root):
        state = load_state(root)
        armed = state.get("armed", {}).get(sid)
        if not isinstance(armed, dict) or armed.get("armedAt") != armed_at:
            return None
        # A restarted watcher needs a clean registration slot; never inherit a stale PID.
        armed["watchPid"] = None
        state.get("live", {}).pop(sid, None)
        write_json(root / "state.json", state)
    command = [
        str(executable or sys.executable), str(Path(__file__).resolve()), "_watch",
        "--session-id", sid, "--armed-at", str(armed_at),
    ]
    if wire is not None:
        command += ["--wire", str(wire)]
    env = os.environ.copy()
    env["TIDE_STORE_DIR"] = str(root)
    kwargs = dict(stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=env, close_fds=True)
    if sys.platform == "win32":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    try:
        child = subprocess.Popen(command, **kwargs)
    except OSError:
        disarm(root, sid, "watcher-failed")
        return None
    _WATCH_CHILDREN[child.pid] = child
    try:
        timeout = max(0.1, float(os.environ.get("TIDE_ARM_CONFIRM_TIMEOUT", "8.0")))
    except ValueError:
        timeout = 8.0
    deadline = time.time() + timeout
    confirmed_pid = None
    while time.time() < deadline:
        with store_lock(root):
            state = load_state(root)
            armed = state.get("armed", {}).get(sid)
            if not isinstance(armed, dict) or armed.get("armedAt") != armed_at:
                return None  # disarmed or re-armed while the child was starting
            live = _live_confirmed(state, sid, armed_at)
            if live is not None:
                confirmed_pid = int(live["pid"])
                break
        # Do not interpret the launcher's exit as child failure: the venv shim exits
        # immediately while the real python process keeps running and will heartbeat.
        time.sleep(0.05)
    for _pid in [p for p, proc in list(_WATCH_CHILDREN.items()) if proc.poll() is not None]:
        _WATCH_CHILDREN.pop(_pid, None)
    if confirmed_pid is None:
        disarm(root, sid, "watcher-failed")
        return None
    return confirmed_pid


def _watch_loop(root: Path, sid: str, wire: Path | None, armed_at: int | None = None) -> int:
    """Only runs while armed. Local file/process reads; zero model/network calls."""
    interval = max(0.05, float(os.environ.get("TIDE_WATCH_INTERVAL", str(DEFAULT_WATCH_INTERVAL))))
    game_interval = max(interval, float(os.environ.get("TIDE_GAME_POLL_INTERVAL", "1.0")))
    game_every = max(1, int(round(game_interval / interval)))
    tick = 0
    mypid = os.getpid()
    # Self-register the real Python PID (not the venv launcher shim's PID).
    with store_lock(root):
        state = load_state(root)
        armed = state.get("armed", {}).get(sid)
        if not isinstance(armed, dict):
            return 0
        if armed_at is not None and armed.get("armedAt") != armed_at:
            return 0
        if armed.get("watchPid") not in (None, mypid):
            return 0
        armed["watchPid"] = mypid
        write_json(root / "state.json", state)
    while True:
        state = load_state(root)
        armed = state.get("armed", {}).get(sid)
        if not isinstance(armed, dict) or armed.get("watchPid") != mypid:
            return 0
        if armed_at is not None and armed.get("armedAt") != armed_at:
            return 0
        if tick % game_every == 0 and not is_game_running():
            disarm(root, sid, "game-exited")
            return 0
        try:
            detected = detect_card_turn(wire) if wire and wire.is_file() else {"active": False}
        except Exception:
            detected = {"active": False}
        with store_lock(root):
            state = load_state(root)
            armed = state.get("armed", {}).get(sid)
            if not isinstance(armed, dict) or armed.get("watchPid") != mypid:
                return 0
            if armed_at is not None and armed.get("armedAt") != armed_at:
                return 0
            state.setdefault("live", {})[sid] = {
                "armedAt": armed.get("armedAt"),
                "heartbeatAt": now_ms(),
                "gameRunning": True,
                "cardActive": bool(detected.get("active")),
                "turn": detected.get("turn"),
                "reason": detected.get("reason"),
                "pid": mypid,
                "updatedAtIso": iso_now(),
            }
            try:
                write_json(root / "state.json", state)
            except OSError:
                # Fail closed (the lease may go stale) but never let one bad
                # write kill the only watcher. The next tick retries.
                pass
        tick += 1
        time.sleep(interval)


def disarm(root: Path, sid: str, reason: str) -> bool:
    with store_lock(root):
        state = load_state(root)
        existed = sid in state.get("armed", {})
        watch_pid = (state.get("armed", {}).get(sid) or {}).get("watchPid")
        state.get("armed", {}).pop(sid, None)
        state.get("live", {}).pop(sid, None)
        entry = state.get("sessions", {}).get(sid)
        if entry is not None:
            entry["pendingCardCompaction"] = False
        if existed:
            state.setdefault("lastDisarmBySession", {})[sid] = {
                "at": now_ms(), "atIso": iso_now(), "reason": reason,
            }
        write_json(root / "state.json", state)
    if existed:
        log_event(root, {"kind": "disarmed", "sessionId": sid, "reason": reason})
    if existed and watch_pid and int(watch_pid) != os.getpid():
        _terminate_watcher(watch_pid, sid)
    return existed


def latest_paths(root: Path, cwd: str) -> tuple[Path, Path]:
    base = root / "workspaces" / ws_key(cwd)
    return base.with_suffix(".json"), base.with_suffix(".md")


def log_event(root: Path, record: dict) -> None:
    try:
        path = root / "events.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps({"t": iso_now(), **record}, ensure_ascii=False) + "\n")
    except OSError:
        pass


def save_ledger(root: Path, ledger: dict) -> None:
    cwd = ledger["cwd"]
    with store_lock(root):
        latest_json, latest_md = latest_paths(root, cwd)
        old = read_json(latest_json, None)
        if isinstance(old, dict) and old.get("updatedAt", 0) > ledger["updatedAt"]:
            return
        hist_dir = root / "history" / ws_key(cwd)
        hist_dir.mkdir(parents=True, exist_ok=True)
        write_json(hist_dir / f"{ledger['id']}.json", ledger)
        write_json(latest_json, ledger)
        # 手动七段底账是 master 明确要接续的“小呆瓜总底账”，允许跨新工作区回填；
        # 原生自动摘要只留在本工作区，避免把别的任务串进来。
        is_self_ledger = ledger["source"] == "manual-structured-ledger"
        text = (
            f"# 上下文潮汐底账\n\n"
            f"- 更新：{ledger['updatedAtIso']}\n"
            f"- 来源：{ledger['source']}\n"
            f"- 工作区：{ledger['cwd']}\n"
            f"- 会话：{ledger.get('sessionId') or '未记录'}\n"
            f"- 压缩前后 tokens：{ledger.get('tokensBefore')} → {ledger.get('tokensAfter')}\n"
            f"- 原始日志备份：{ledger.get('wireArchive') or '未生成'}\n"
            f"- 原事件日志：{ledger.get('wirePath') or '未定位'}\n\n"
            f"---\n\n{ledger['summary'].rstrip()}\n"
        )
        tmp = latest_md.with_name(latest_md.name + f".tmp-{os.getpid()}")
        tmp.write_text(text, encoding="utf-8")
        os.replace(tmp, latest_md)
        if is_self_ledger:
            write_json(root / "self-latest.json", ledger)
            self_md = root / "self-latest.md"
            tmp_self = self_md.with_name(self_md.name + f".tmp-{os.getpid()}")
            tmp_self.write_text(text, encoding="utf-8")
            os.replace(tmp_self, self_md)
        log_event(root, {"kind": "ledger-saved", "id": ledger["id"], "source": ledger["source"]})


def find_wire(data: dict, state: dict) -> Path | None:
    direct = data.get("transcript_path")
    if direct and Path(str(direct)).is_file():
        return Path(str(direct))
    sessions = state.get("sessions", {})
    sid = str(data.get("session_id") or "")
    saved = sessions.get(sid, {}).get("wire_path")
    if saved and Path(saved).is_file():
        return Path(saved)
    home = kimi_home() / "sessions"
    if not home.is_dir():
        return None
    candidates = list(home.glob("*/conv-*/agents/main/wire.jsonl"))
    if not candidates:
        candidates = list(home.glob("*/**/wire.jsonl"))
    candidates.sort(key=lambda p: p.stat().st_mtime if p.exists() else 0, reverse=True)
    if sid:
        # An explicit session id must match ITS conversation directory. Never fall
        # through to cwd or candidates[0]: that would arm/watch another session's wire.
        for p in candidates[:300]:
            if sid in p.parts:
                return p
        return None
    # Only when no session id was supplied may cwd select a candidate.
    cwd = data.get("cwd")
    if cwd:
        needle = norm_cwd(str(cwd)).replace("\\", "/").lower()
        for p in candidates[:30]:
            try:
                head = p.read_text(encoding="utf-8", errors="ignore")[:200_000]
            except OSError:
                continue
            hay = head.replace("\\\\", "\\").replace("\\", "/").lower()
            if needle in hay:
                return p
    return None


def backup_wire(wire: Path, root: Path, cwd: str, sid: str) -> Path:
    stamp = time.strftime("%Y%m%d-%H%M%S")
    folder = root / "archives" / ws_key(cwd)
    folder.mkdir(parents=True, exist_ok=True)
    dest = folder / f"{safe_part(sid)}-{stamp}-{time.time_ns() % 1_000_000_000:09d}.jsonl.gz"
    with wire.open("rb") as src, gzip.open(dest, "wb") as dst:
        shutil.copyfileobj(src, dst, length=1024 * 1024)
    return dest


def read_last_compaction(wire: Path, retries: int = 1) -> tuple[dict | None, int | None]:
    for attempt in range(max(1, retries)):
        try:
            with wire.open("rb") as fh:
                fh.seek(0, os.SEEK_END)
                size = fh.tell()
                start = max(0, size - 4 * 1024 * 1024)
                fh.seek(start)
                lines = fh.read().decode("utf-8", errors="ignore").splitlines()
            for line in reversed(lines):
                if "context.apply_compaction" not in line:
                    continue
                try:
                    rec = json.loads(line)
                except ValueError:
                    continue
                if rec.get("type") == "context.apply_compaction":
                    # Approximate 1-based line number only for diagnostics when small.
                    return rec, None
        except OSError:
            pass
        if attempt + 1 < retries:
            time.sleep(0.3)
    return None, None


def mark_delivered(state: dict, sid: str, ledger_id: str, wire: Path | None = None, cwd: str = "") -> None:
    entry = state["sessions"].setdefault(sid or "unknown", {})
    delivered = entry.setdefault("delivered", [])
    if ledger_id not in delivered:
        delivered.append(ledger_id)
    entry["delivered"] = delivered[-50:]
    if wire is not None:
        entry["wire_path"] = str(wire)
    if cwd:
        entry["cwd"] = cwd
    entry["updatedAt"] = now_ms()


def classify_control_prompt(content) -> str | None:
    """Short, explicit natural-language switch commands only (no prose matching)."""
    text = strip_meta(text_from_content(content)).strip()
    if not text or len(text) > 64 or "潮汐" not in text:
        return None
    if CONTROL_ARM_PATTERN.fullmatch(text):
        return "arm"
    if CONTROL_DISARM_PATTERN.fullmatch(text):
        return "disarm"
    if CONTROL_STATUS_PATTERN.fullmatch(text):
        return "status"
    return None


def handle_control_command(kind: str, data: dict, root: Path) -> dict:
    """Deterministic natural-language switch path; never needs the model to guess CLI args."""
    sid = str(data.get("session_id") or "unknown")
    cwd = str(data.get("cwd") or os.getcwd())
    state = load_state(root)
    wire = find_wire(data, state)
    lines = ["【潮汐控制·由用户这句话直接执行】"]
    if kind == "arm":
        if sid in ("", "unknown"):
            lines.append("没有开启：缺少会话 ID。")
        elif not is_game_running():
            lines.append("没有开启：未检测到 SlayTheSpire2.exe。游戏不在场不开启潮汐。")
        else:
            try:
                set_armed(root, sid, cwd, wire, True)
                pid = start_watcher(root, sid, wire)
                if pid is None and os.environ.get("TIDE_DISABLE_WATCHER") != "1":
                    disarm(root, sid, "watcher-failed")
                    lines.append("没有开启：心跳监视器未能启动（已撤销授权）。")
                else:
                    lines.append("潮汐已开启，仅本会话，心跳租约已确认。只有已授权、游戏在跑且当前是牌局回合时，内核 0.5.3 适配才会在实测用量 >=200,000 tokens 时压缩一次，并保留至少 15,000 tokens 的逐字原文尾；其他回合仍走 Kimi 原生自动压缩。")
            except (OSError, ValueError) as exc:
                lines.append(f"没有开启：{exc}")
    elif kind == "disarm":
        if not is_armed(state, sid):
            lines.append("潮汐本来就是关闭的，未改动。")
        else:
            disarm(root, sid, "user-requested")
            lines.append("已关闭本会话的潮汐授权，并停止它的本地心跳监视器。")
    else:
        armed = is_armed(state, sid)
        running = is_game_running()
        live = state.get("live", {}).get(sid) if sid else None
        fresh = bool(isinstance(live, dict) and isinstance(live.get("heartbeatAt"), int) and now_ms() - live["heartbeatAt"] <= LIVE_LEASE_MS)
        lines.append(
            f"会话 {sid or '未知'}：armed={str(armed).lower()}；gameRunning={str(running).lower()}；"
            f"heartbeatFresh={str(fresh).lower()}；cardTurn={str(bool(live and live.get('cardActive'))).lower()}。"
        )
        last = state.get("lastDisarmBySession", {}).get(sid)
        if last:
            lines.append(f"上次关闭：{last.get('atIso')}，{last.get('reason')}。")
        if armed and not fresh:
            lines.append("授权在盘上但租约不新鲜：内核不会触发；请确认监视器状态，或说“关闭潮汐”再重开。")
    return {"hookSpecificOutput": {"additionalContext": "\n".join(lines)}}


def hook_main(data: dict) -> dict | None:
    root = store_dir()
    event = str(data.get("hook_event_name") or "")
    sid = str(data.get("session_id") or "unknown")
    cwd = str(data.get("cwd") or "")

    # Deterministic switch/status commands work even while unarmed.  All other
    # UserPromptSubmit payloads are ignored: no automatic summary re-injection.
    if event == "UserPromptSubmit":
        kind = classify_control_prompt(data.get("prompt"))
        if kind:
            return handle_control_command(kind, data, root)
        return None

    # 未手动授权：零落盘、零备份、零注入，完全让位给原生自动压缩。
    state = load_state(root)
    if not is_armed(state, sid):
        return None

    # 游戏退出自动收兵（在下一次宿主心跳或会话事件发生时执行，不常驻轮询进程）。
    if not is_game_running():
        disarm(root, sid, "game-exited")
        return None

    if event == "SessionHeartbeat":
        return None

    wire = find_wire(data, state)
    if event == "Stop":
        direct = data.get("transcript_path")
        with store_lock(root):
            state = load_state(root)
            if not is_armed(state, sid):
                return None
            entry = state["sessions"].setdefault(sid, {})
            if direct and Path(str(direct)).is_file():
                entry["wire_path"] = str(direct)
            entry["cwd"] = cwd
            entry["updatedAt"] = now_ms()
            write_json(root / "state.json", state)
        return None

    if event == "PreCompact":
        # 开门期间若某个压缩不是牌局回合，也不替插件做事。
        if not wire or not detect_card_turn(wire).get("active"):
            with store_lock(root):
                state = load_state(root)
                entry = state["sessions"].setdefault(sid, {})
                entry["pendingCardCompaction"] = False
                write_json(root / "state.json", state)
            return None
        archive = backup_wire(wire, root, cwd or str(root), sid)
        with store_lock(root):
            state = load_state(root)
            entry = state["sessions"].setdefault(sid, {})
            entry["wire_path"] = str(wire)
            entry["lastPreCompactArchive"] = str(archive)
            entry["pendingCardCompaction"] = True
            entry["updatedAt"] = now_ms()
            write_json(root / "state.json", state)
        log_event(root, {
            "kind": "card-precompact-backup", "sessionId": sid,
            "trigger": data.get("trigger"), "tokenCount": data.get("token_count"),
            "wire": str(wire), "archive": str(archive),
        })
        return None

    if event == "PostCompact":
        with store_lock(root):
            state = load_state(root)
            pending = bool(state["sessions"].get(sid, {}).get("pendingCardCompaction"))
            archive = state["sessions"].get(sid, {}).get("lastPreCompactArchive")
            state["sessions"].setdefault(sid, {})["pendingCardCompaction"] = False
            write_json(root / "state.json", state)
        if not pending or not wire:
            return None
        rec, _ = read_last_compaction(wire, retries=8)
        if not rec or not str(rec.get("summary") or "").strip():
            log_event(root, {"kind": "postcompact-summary-missing", "sessionId": sid, "wire": str(wire)})
            return None
        compact_time = int(rec.get("time") or now_ms())
        ledger = {
            "id": hashlib.sha256(f"{wire}|{compact_time}|{rec.get('tokensBefore')}".encode()).hexdigest()[:20],
            "updatedAt": compact_time,
            "updatedAtIso": time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(compact_time / 1000)) + time.strftime("%z"),
            "source": f"armed-card-compaction-{data.get('trigger') or 'unknown'}",
            "cwd": cwd or str(root),
            "sessionId": sid,
            "summary": str(rec["summary"]),
            "tokensBefore": rec.get("tokensBefore"),
            "tokensAfter": rec.get("tokensAfter", data.get("estimated_token_count")),
            "wirePath": str(wire),
            "wireArchive": archive,
        }
        save_ledger(root, ledger)
        with store_lock(root):
            state = load_state(root)
            mark_delivered(state, sid, ledger["id"], wire, ledger["cwd"])
            write_json(root / "state.json", state)
        return None

    log_event(root, {"kind": "unknown-hook-event", "event": event})
    return None


def strip_meta(text: str) -> str:
    return re.sub(r"<meta\b[^>]*>\s*", "", text or "", flags=re.IGNORECASE).strip()


def text_from_content(content) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(str(b.get("text") or "") for b in content if isinstance(b, dict) and b.get("type") == "text")
    if isinstance(content, dict):
        return text_from_content([content])
    return ""


def prompt_is_card_input(data: dict, wire: Path | None) -> bool:
    prompt_text = strip_meta(text_from_content(data.get("prompt")))
    if prompt_text:
        return bool(CARD_HINT_PATTERN.fullmatch(prompt_text))
    if wire and wire.is_file():
        return detect_card_turn(wire).get("active", False)
    return False


def is_card_signal_call(name: str, args) -> bool:
    if not isinstance(name, str):
        return False
    if "sts2" in name.lower():
        return True
    if name.lower() not in EXEC_TOOL_NAMES:
        return False
    text = args if isinstance(args, str) else json.dumps(args or {}, ensure_ascii=False)
    return _shell_command_is_card_play(text)


def _shell_command_is_card_play(command_text: str) -> bool:
    """True only for an actual bridge/card invocation in an executable segment.

    Plain prose / file reads containing StS names or port numbers (grep README,
    cat docs, `python -c print(open(...).read())`, etc.) must stay false.
    """
    try:
        obj = json.loads(command_text)
        if isinstance(obj, dict):
            command_text = str(obj.get("command") or obj.get("cmd") or "")
    except ValueError:
        pass
    if not isinstance(command_text, str) or not command_text.strip():
        return False
    python_exec = False
    for raw in SHELL_SPLIT_RE.split(command_text):
        seg = raw.strip()
        if not seg:
            continue
        words = seg.split()
        while words and not words[0].strip("\"'"):
            words.pop(0)
        if not words:
            continue
        head = words[0].strip("\"'").replace("\\", "/").rsplit("/", 1)[-1].lower()
        # Strip common call operator and env assignments before the real head.
        while words and (words[0] in ("&", ".") or ("=" in words[0] and not words[0].startswith("-"))):
            words = words[1:]
        if words:
            head = words[0].strip("\"'").replace("\\", "/").rsplit("/", 1)[-1].lower()
        if head in SHELL_READER_HEADS:
            continue
        has_host = bool(SHELL_CARD_HOST_RE.search(seg) or SHELL_CARD_API_RE.search(seg))
        if SHELL_NET_HEAD_RE.fullmatch(head) and has_host:
            return True
        # Wrappers such as `powershell -Command "Invoke-RestMethod http://127.0.0.1:15527/..."`.
        if head not in SHELL_READER_HEADS and has_host and re.search(
            r"\b(?:curl|wget|invoke-restmethod|invoke-webrequest|irm|iwr|urlopen|requests\.|httpx\.|http\.client)\b",
            seg, re.IGNORECASE,
        ):
            return True
        if head.startswith("python") or head in ("py", "py.exe", "node", "node.exe", "bun"):
            python_exec = True
            if SHELL_CARD_SCRIPT_RE.search(seg):
                return True
            if has_host and SHELL_PY_NET_RE.search(seg):
                return True
    # Heredoc / -c multi-line Python: a real `python` invocation plus an import
    # of one of our sts2_play* helpers and a card/HTTP call in the same command
    # is an actual card action even if no .py path or URL appears literally.
    return bool(
        python_exec
        and SHELL_CARD_MODULE_RE.search(command_text)
        and SHELL_CARD_CALL_HINT_RE.search(command_text)
    )


def detect_card_turn(wire: Path) -> dict:
    """只检查当前回合，和汛的原版窄判定一致：讨论插件源码不算打牌。

    ``turn`` / ``requestTurn`` are the wire's per-request turnId (a user steer
    can bump it without the assistant task turn ending) — not a task round.
    """
    try:
        lines = wire.read_text(encoding="utf-8", errors="ignore").splitlines()
    except OSError:
        return {"active": False}
    start_idx = 0
    turn_id = None
    user_hint = None
    for idx, line in enumerate(lines):
        try:
            obj = json.loads(line)
        except ValueError:
            continue
        if obj.get("type") == "turn.prompt":
            start_idx = idx
            turn_id = obj.get("turnId")
            prompt_text = strip_meta(text_from_content(obj.get("input")))
            user_hint = prompt_text if CARD_HINT_PATTERN.fullmatch(prompt_text) else None
    for line in lines[start_idx:]:
        try:
            obj = json.loads(line)
        except ValueError:
            continue
        if obj.get("type") != "context.append_loop_event":
            continue
        ev = obj.get("event") or {}
        if ev.get("type") == "tool.call":
            if turn_id is not None and str(ev.get("turnId")) != str(turn_id):
                continue
            name = ev.get("name")
            args = ev.get("args") if "args" in ev else ev.get("argsRaw")
            if is_card_signal_call(name, args):
                return {"active": True, "turn": turn_id, "requestTurn": turn_id, "reason": f"tool/call:{name}"}
    if user_hint:
        return {"active": True, "turn": turn_id, "requestTurn": turn_id, "reason": "user-hint"}
    return {"active": False, "turn": turn_id, "requestTurn": turn_id}


def load_model_windows(config_path: Path | None = None) -> dict[str, int]:
    p = config_path or Path(os.environ.get("TIDE_KIMI_CONFIG", str(DEFAULT_CONFIG)))
    try:
        data = tomllib.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    out = {}
    for alias, spec in data.get("models", {}).items():
        size = spec.get("max_context_size")
        if isinstance(size, int) and size > 0:
            out[alias] = size
    return out


def last_usage(wire: Path) -> dict:
    model_alias = None
    usage_rec = None
    compaction = None
    with wire.open("r", encoding="utf-8", errors="ignore") as fh:
        for line in fh:
            try:
                obj = json.loads(line)
            except ValueError:
                continue
            if obj.get("type") == "config.update" and obj.get("modelAlias"):
                model_alias = obj["modelAlias"]
            elif obj.get("type") == "usage.record":
                usage_rec = obj
            elif obj.get("type") == "context.apply_compaction":
                compaction = obj
    used = None
    model = None
    if usage_rec:
        usage = usage_rec.get("usage") or {}
        model = usage_rec.get("model")
        keys = ("inputOther", "inputCacheRead", "inputCacheCreation", "output")
        if all(isinstance(usage.get(k, 0), (int, float)) for k in keys):
            used = int(sum(usage.get(k, 0) for k in keys))
        else:
            vals = [v for v in usage.values() if isinstance(v, (int, float))]
            used = int(sum(vals)) if vals else None
    return {"usedTokens": used, "modelAlias": model_alias or model, "lastCompaction": compaction}


def threshold_info(window: int, ratio: float = DEFAULT_RATIO, reserve: int = DEFAULT_RESERVE, card_trigger: int = DEFAULT_CARD_TRIGGER, card_retain: int = DEFAULT_CARD_RETAIN) -> dict:
    ratio_tokens = math.ceil(window * ratio)
    reserve_tokens = max(0, window - reserve) if reserve < window else window
    auto_tokens = min(ratio_tokens, reserve_tokens)
    return {
        "windowTokens": window,
        "triggerRatio": ratio,
        "ratioThresholdTokens": ratio_tokens,
        "reserveTokens": reserve,
        "reserveThresholdTokens": reserve_tokens,
        "autoCompactThresholdTokens": auto_tokens,
        "cardTideTriggerTokens": card_trigger,
        "cardRetainTokens": card_retain,
    }


def status_report(data: dict) -> dict:
    root = store_dir()
    state = load_state(root)
    wire = Path(data["wire"]).resolve() if data.get("wire") else find_wire(data, state)
    windows = load_model_windows()
    info = {}
    if wire and wire.is_file():
        info = last_usage(wire)
    model = info.get("modelAlias")
    window = data.get("window") or windows.get(model or "") or DEFAULT_WINDOW
    thresholds = threshold_info(window)
    used = info.get("usedTokens")
    latest_json, _ = latest_paths(root, data.get("cwd") or os.getcwd())
    ledger = read_json(latest_json, None)
    card_turn = detect_card_turn(wire) if wire and wire.is_file() else {"active": False}
    sid = str(data.get("session_id") or infer_session_id(wire))
    armed = state.get("armed", {}).get(sid)
    live = state.get("live", {}).get(sid) if sid else None
    lease_fresh = bool(isinstance(live, dict) and isinstance(live.get("heartbeatAt"), int) and now_ms() - live["heartbeatAt"] <= LIVE_LEASE_MS)
    ka = kernel_adapter_status()
    warnings = []
    if armed is not None:
        if not lease_fresh:
            warnings.append("潮汐 armed，但没有新鲜心跳租约（watcher 不在/刚启动）——此刻不会触发。")
        elif used is not None and used >= thresholds["cardTideTriggerTokens"] and not (
            isinstance(live, dict) and live.get("gameRunning") and live.get("cardActive")
        ):
            warnings.append(
                "usedTokens 已≥200,000，但这一拍没有判为牌局动作（cardTurn=false）——"
                "命令里带 sts2_play*.py 路径或本地接口 URL 才能让潮汐认出来。"
            )
        if not ka.get("ok"):
            warnings.append(f"内核潮汐适配未在磁盘就绪（{ka.get('reason')}）——磁盘校验没通过。")
    return {
        "sessionId": sid or None,
        "armed": armed is not None,
        "armedInfo": armed,
        "watchPid": armed.get("watchPid") if isinstance(armed, dict) else None,
        "live": live,
        "leaseFresh": lease_fresh,
        "effectiveCardTide": bool(armed is not None and lease_fresh and live.get("gameRunning") and live.get("cardActive")),
        "lastDisarm": state.get("lastDisarmBySession", {}).get(sid),
        "gameRunning": is_game_running(),
        "wirePath": str(wire) if wire else None,
        "modelAlias": model,
        **thresholds,
        "usedTokens": used,
        "usageRatio": (used / window) if used is not None and window else None,
        "distanceToAutoCompact": (thresholds["autoCompactThresholdTokens"] - used) if used is not None else None,
        "cardTurn": card_turn,
        "distanceToCardTideTrigger": (thresholds["cardTideTriggerTokens"] - used) if used is not None else None,
        "latestLedger": ledger,
        "kernelAdapter": ka,
        "warnings": warnings,
    }


def validate_ledger(text: str, allow_unstructured: bool = False) -> str:
    text = text.strip()
    if not text:
        raise ValueError("底账正文为空")
    if len(text) > MAX_LEDGER_CHARS:
        raise ValueError(f"底账超过 {MAX_LEDGER_CHARS} 字上限")
    if not allow_unstructured:
        missing = [h for h in LEDGER_SECTIONS if h not in text]
        if missing:
            raise ValueError("底账缺少小节：" + "、".join(missing))
    return text


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="cmd")

    sub.add_parser("hook", help="从 stdin 读钩子 JSON")

    p_status = sub.add_parser("status", help="读取当前会话用量和压缩线")
    p_status.add_argument("--wire")
    p_status.add_argument("--cwd")
    p_status.add_argument("--session-id", default="")
    p_status.add_argument("--window", type=int)
    p_status.add_argument("--json", action="store_true")

    for name in ("arm", "disarm"):
        p_gate = sub.add_parser(name, help="手动开启／关闭本会话潮汐")
        p_gate.add_argument("--session-id", default="")
        p_gate.add_argument("--wire", default="")
        p_gate.add_argument("--cwd", default=os.getcwd())
        if name == "arm":
            p_gate.add_argument("--user-requested", action="store_true")

    p_commit = sub.add_parser("commit", help="把整理好的七段底账落盘")
    p_commit.add_argument("--summary-file", required=True, help="底账文件；用 - 表示 stdin")
    p_commit.add_argument("--cwd", default=os.getcwd())
    p_commit.add_argument("--session-id", default="")
    p_commit.add_argument("--wire", default=os.environ.get("KIMI_TIDE_WIRE", ""))
    p_commit.add_argument("--allow-unstructured", action="store_true")

    p_ledger = sub.add_parser("ledger", help="显式读取本工作区最近的七段底账（不自动注入）")
    p_ledger.add_argument("--cwd", default=os.getcwd())
    p_ledger.add_argument("--json", action="store_true")

    p_watch = sub.add_parser("_watch", help="仅供 arm 启动的本地心跳监视器")
    p_watch.add_argument("--session-id", required=True)
    p_watch.add_argument("--wire", default="")
    p_watch.add_argument("--armed-at", type=int, default=None)

    sub.add_parser("instruction", help="输出原生手动压缩可用的七段指令")

    args = parser.parse_args()
    try:
        if args.cmd in (None, "hook"):
            raw = sys.stdin.read()
            data = json.loads(raw) if raw.strip() else {}
            result = hook_main(data)
            if result is not None:
                print(json.dumps(result, ensure_ascii=False))
            return 0
        if args.cmd == "instruction":
            print(LEDGER_INSTRUCTION)
            return 0
        if args.cmd == "_watch":
            return _watch_loop(store_dir(), args.session_id, Path(args.wire).resolve() if args.wire else None, args.armed_at)
        if args.cmd == "ledger":
            path, _ = latest_paths(store_dir(), args.cwd)
            ledger = read_json(path, None)
            if not isinstance(ledger, dict) or not ledger.get("summary"):
                print("这个工作区还没有底账。", file=sys.stderr)
                return 1
            if args.json:
                print(json.dumps(ledger, ensure_ascii=False, indent=2))
            else:
                print(ledger["summary"])
            return 0
        if args.cmd in ("arm", "disarm"):
            root = store_dir()
            state = load_state(root)
            wire = Path(args.wire).resolve() if args.wire else find_wire({"session_id": args.session_id, "cwd": args.cwd}, state)
            sid = args.session_id or infer_session_id(wire)
            if args.cmd == "arm":
                set_armed(root, sid, args.cwd, wire, args.user_requested)
                watch_pid = start_watcher(root, sid, wire)
                if watch_pid is None and os.environ.get("TIDE_DISABLE_WATCHER") != "1":
                    disarm(root, sid, "watcher-failed")
                    raise ValueError("潮汐心跳监视器未能启动；已撤销授权")
            else:
                watch_pid = None
                disarm(root, sid, "user-requested")
            result = status_report({"wire": str(wire) if wire else "", "session_id": sid, "cwd": args.cwd})
            print(json.dumps({"ok": True, "armed": result["armed"], "sessionId": result["sessionId"], "watchPid": result.get("watchPid")}, ensure_ascii=False))
            return 0
        if args.cmd == "status":
            result = status_report(vars(args))
            if args.json:
                print(json.dumps(result, ensure_ascii=False, indent=2))
            else:
                used = result["usedTokens"]
                ratio = f"{result['usageRatio']:.1%}" if result["usageRatio"] is not None else "未知"
                print(f"模型：{result['modelAlias'] or '未知'}；窗口：{result['windowTokens']:,} tokens")
                print(f"当前估算用量：{used if used is not None else '未知'}（{ratio}）")
                print(f"原生自动压缩线：{result['autoCompactThresholdTokens']:,}（比例线 {result['ratioThresholdTokens']:,}，预留余量线 {result['reserveThresholdTokens']:,}）")
                card = result["cardTurn"]
                print(f"潮汐开关：{'已开启' if result['armed'] else '关闭（默认）'}；游戏在跑：{result['gameRunning']}；当前回合牌局判定：{'是' if card['active'] else '否'}")
                if result["lastDisarm"]:
                    print(f"上次关闭：{result['lastDisarm']['atIso']}，原因 {result['lastDisarm']['reason']}")
                print(f"牌局潮汐阈值（需已装内核 0.5.3 适配）：{result['cardTideTriggerTokens']:,} 触发，至少保留 {result['cardRetainTokens']:,} tokens 逐字原文尾")
                print(f"租约心跳：{'新鲜' if result['leaseFresh'] else '无/过期'}；此刻满足潮汐条件：{result['effectiveCardTide']}（仍需内核 0.5.3 适配已装）")
                print(f"距离原生自动压缩：{result['distanceToAutoCompact'] if result['distanceToAutoCompact'] is not None else '未知'}")
                print(f"最近底账：{(result['latestLedger'] or {}).get('updatedAtIso', '无')}")
                for warning in result.get("warnings", []):
                    print(f"⚠ {warning}")
                if result["wirePath"]:
                    print(f"日志：{result['wirePath']}")
            return 0
        if args.cmd == "commit":
            root = store_dir()
            wire = Path(args.wire).resolve() if args.wire else None
            sid = args.session_id or infer_session_id(wire)
            state = load_state(root)
            if not is_armed(state, sid):
                raise ValueError("commit 被拒绝：该会话没有手动 arm 授权（需要 --session-id，或 --wire 能推出会话 ID）")
            if not is_game_running():
                raise ValueError("commit 被拒绝：SlayTheSpire2.exe 不在运行")
            raw = sys.stdin.read() if args.summary_file == "-" else Path(args.summary_file).read_text(encoding="utf-8")
            summary = validate_ledger(raw, args.allow_unstructured)
            stamp = now_ms()
            ledger = {
                "id": hashlib.sha256(f"{stamp}|{summary}".encode("utf-8")).hexdigest()[:20],
                "updatedAt": stamp,
                "updatedAtIso": iso_now(),
                "source": "manual-structured-ledger",
                "cwd": str(Path(args.cwd).resolve()),
                "sessionId": sid or None,
                "summary": summary,
                "tokensBefore": None,
                "tokensAfter": None,
                "wirePath": None,
                "wireArchive": None,
            }
            save_ledger(root, ledger)
            if sid:
                with store_lock(root):
                    state = load_state(root)
                    mark_delivered(state, sid, ledger["id"], None, ledger["cwd"])
                    write_json(root / "state.json", state)
            print(json.dumps({"ok": True, "id": ledger["id"], "store": str(root)}, ensure_ascii=False))
            return 0
        parser.print_help()
        return 2
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        print(f"潮汐插件错误：{exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
