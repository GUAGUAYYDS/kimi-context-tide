/**
 * Xun's Context Tide 0.5.3 — Kimi kernel policy adapter.
 *
 * The 0.4 plugin could only react to PreCompact/PostCompact.  This module is
 * the small, auditable policy half of the 0.5.3 kernel patch.  It does NOT use
 * the network and it does NOT change anything unless the plugin's arm lease
 * says: this exact conversation is armed AND the game is alive AND the
 * current turn is a card-play turn.
 */
import { readFileSync } from "node:fs";

export const TIDE_TRIGGER_TOKENS = 200_000;
export const TIDE_MIN_TAIL_TOKENS = 15_000;
/** The watcher heartbeats every <=500 ms.  A dead watcher stops triggering. */
export const TIDE_LEASE_MS = 5_000;
export const TIDE_STATE_ENV = "KIMI_TIDE_STATE";
export const DEFAULT_TIDE_STATE_PATH =
	"D:\\KimiData\\kimi\\tasks\\2026-11-09\\02-21-57-c841759f\\chatroom\\memory\\context-tide\\state.json";

/** Seven-section ledger instruction, passed straight to the compaction model. */
export const TIDE_LEDGER_INSTRUCTION = `【潮汐 0.5.3 牌局压缩 · 摘要器指令，不是用户消息】
正在接续《杀戮尖塔2》对局；这是内核潮汐在存量达到 200,000 tokens 时触发的一次牌局压缩。内核已经把最近至少 15,000 tokens 的原文逐字保留，不要复述或改写它们。
只输出底账正文，不调用工具，不复述指令，不寒暄。按以下小节固定输出（没有内容写“无”）：
## 1. 任务与目标
## 2. 硬约束与偏好
## 3. 已验证的事实与规则
## 4. 失败尝试与报错特征
## 5. 未决假设与下一步
## 6. 要保留的资源与承诺
## 7. 牌局状态提示

写法要求：
- 只写有依据的内容；推断或没验证的标“未证实”。不编造数字、路径、结论。
- 这段压缩指令不是 master（用户）说的：不得把“只输出底账”“不要调用工具”等摘要器规矩写成用户偏好。只有会话里真实的用户消息才算用户原话。
- 先后发生、同时出现或相关不等于因果；没看到生效机制就只写观察到什么并注明原因未定位。
- 旧段状态一律写成“截至被压旧段末态”；最新状态以保留的尾部原文、落盘账本或现读接口为准。
- 保留 master 的偏好、禁令、待办、关键路径、参数、已完成项和未完成边界。
- 失败尝试写“症状 → 原因（未定位明说）→ 有效做法/不可行做法”，免得重踩。
- 已有压缩摘要或旧底账：保留仍为真的，用新证据更新或推翻旧说法，不要整段照抄。
- 第 7 节只写“先现读 SpireLink 接口（默认 127.0.0.1:15527，以现读配置为准）；旧牌面数值不可信”，不要抄手牌、血量、能量、敌人意图、费用、遗物、地图、奖励等数字。
- 正文约 2,500 个汉字以内，能一句说清就不写三句。`;

function valueNumber(v) {
	return typeof v === "number" && Number.isFinite(v);
}

/** Pull `conv-...` out of the real path conv-.../agents/main/wire.jsonl. */
export function convIdFromWirePath(wirePath) {
	if (typeof wirePath !== "string" || wirePath.length === 0) return null;
	const m = wirePath.match(/[\\/](conv-[^\\/]+)[\\/]/i);
	return m === null ? null : m[1];
}

export function gateForState(state, sessionId, now = Date.now(), leaseMs = TIDE_LEASE_MS) {
	const armed = state && state.armed && state.armed[sessionId];
	if (!armed) return { active: false, reason: "not-armed", sessionId };
	const live = state.live && state.live[sessionId];
	if (!live || typeof live !== "object") return { active: false, reason: "no-live-lease", sessionId };
	if (valueNumber(live.armedAt) && valueNumber(armed.armedAt) && live.armedAt !== armed.armedAt) {
		return { active: false, reason: "lease-from-old-arm", sessionId };
	}
	if (live.gameRunning !== true) return { active: false, reason: "game-not-running", sessionId };
	if (live.cardActive !== true) return { active: false, reason: "not-card-turn", sessionId };
	if (!valueNumber(live.heartbeatAt) || now - live.heartbeatAt > leaseMs || live.heartbeatAt - now > leaseMs) {
		return { active: false, reason: "lease-stale", sessionId };
	}
	return { active: true, reason: "armed-card-live", sessionId, armedAt: armed.armedAt, live };
}

export function readTideGateForWire(wirePath, options = {}) {
	const statePath = options.statePath ?? process.env[TIDE_STATE_ENV] ?? DEFAULT_TIDE_STATE_PATH;
	const sessionId = options.sessionId ?? convIdFromWirePath(wirePath);
	let state;
	try {
		state = JSON.parse(readFileSync(statePath, "utf8"));
	} catch {
		return { active: false, reason: "state-missing", sessionId };
	}
	return gateForState(state, sessionId, options.now ?? Date.now(), options.leaseMs ?? TIDE_LEASE_MS);
}

/** Pure trigger decision (also exported for the sandbox e2e test). */
export function chooseCompactionMode(gate, usedTokens, nativeShouldCompact) {
	if (gate && gate.active === true) {
		return valueNumber(usedTokens) && usedTokens >= TIDE_TRIGGER_TOKENS ? "tide" : null;
	}
	return nativeShouldCompact ? "native" : null;
}

function usageTotal(usage) {
	if (!usage || typeof usage !== "object") return undefined;
	let total = 0;
	for (const value of Object.values(usage)) if (valueNumber(value)) total += value;
	return total > 0 ? total : undefined;
}

export function assistantUsageTotalForPlanning(message) {
	if (!message || message.role !== "assistant" || message.partial === true || message.attributes?.partial === true) return undefined;
	const usage = message.usage ?? message.attributes?.usage;
	return usageTotal(usage);
}

export function findLatestAssistantUsageIndex(messages) {
	for (let i = messages.length - 1; i >= 0; i--) {
		if (assistantUsageTotalForPlanning(messages[i]) !== undefined) return i;
	}
	return -1;
}

function makeTideToolStub(call) {
	return {
		role: "tool",
		content: [{ type: "text", text: "[Tool result omitted for compaction]" }],
		toolCallId: call.id
	};
}

/**
 * Choose an *older* balanced prefix to summarize, so that the contiguous
 * surviving tail is >= minTailTokens as measured by the caller's estimator.
 *
 * - starts at a non-tool message;
 * - if that boundary lands in a tool-result run, backs up to include the
 *   assistant call as well;
 * - if the prefix then ends on an assistant tool call, returns the same
 *   omission stubs the stock planner uses (the real results stay in tail).
 */
export function planTideCompactionCut(history, estimateMessage, minTailTokens = TIDE_MIN_TAIL_TOKENS) {
	if (!Array.isArray(history) || history.length === 0) return null;
	let start = history.length;
	let tailTokens = 0;
	for (let i = history.length - 1; i >= 0; i--) {
		tailTokens += Math.max(0, estimateMessage(history[i]) || 0);
		start = i;
		if (tailTokens >= minTailTokens) break;
	}
	if (tailTokens < minTailTokens) return null;
	while (start > 0 && history[start]?.role === "tool") start -= 1;
	if (start <= 0) return null;
	const summaryPrefix = history.slice(0, start);
	const tail = history.slice(start);
	tailTokens = 0;
	for (const m of tail) tailTokens += Math.max(0, estimateMessage(m) || 0);
	if (tailTokens < minTailTokens) return null;
	const anchorIndex = findLatestAssistantUsageIndex(summaryPrefix);
	let toolStubs = [];
	const last = summaryPrefix[summaryPrefix.length - 1];
	if (anchorIndex === summaryPrefix.length - 1 && last?.role === "assistant" && Array.isArray(last.toolCalls) && last.toolCalls.length > 0) {
		toolStubs = last.toolCalls.map(makeTideToolStub);
	}
	return {
		anchorIndex,
		summaryPrefix,
		toolStubs,
		compactedCount: start,
		tailTokens
	};
}

function comparableMessage(message) {
	if (!message || message.role !== "assistant") return message;
	const hasUsage = Object.prototype.hasOwnProperty.call(message, "usage")
		|| (message.attributes && Object.prototype.hasOwnProperty.call(message.attributes, "usage"));
	if (!hasUsage) return message;
	const copy = { ...message };
	delete copy.usage;
	if (copy.attributes) {
		copy.attributes = { ...copy.attributes };
		delete copy.attributes.usage;
	}
	return copy;
}

function sameMessage(a, b) {
	return JSON.stringify(comparableMessage(a)) === JSON.stringify(comparableMessage(b));
}

/**
 * Check the original tail is still a contiguous verbatim block in the new context.
 * Assistant usage metadata is ignored for comparison; content, tool calls and tool
 * results are compared exactly. Token count is the caller's estimateMessage sum.
 */
export function verifyTideVerbatimTail(originalTail, compactedMessages, estimateMessage, minTailTokens = TIDE_MIN_TAIL_TOKENS) {
	if (!Array.isArray(originalTail) || originalTail.length === 0) return { ok: false, reason: "empty-tail", tokens: 0 };
	const filtered = compactedMessages.filter((m) => m?.origin?.variant !== "compaction_continuation");
	const width = originalTail.length;
	let found = -1;
	outer: for (let i = 0; i + width <= filtered.length; i++) {
		for (let j = 0; j < width; j++) {
			if (!sameMessage(filtered[i + j], originalTail[j])) continue outer;
		}
		found = i;
		break;
	}
	if (found < 0) return { ok: false, reason: "tail-not-verbatim", tokens: 0 };
	let tokens = 0;
	for (const m of originalTail) tokens += Math.max(0, estimateMessage(m) || 0);
	if (tokens < minTailTokens) return { ok: false, reason: "tail-too-short", tokens };
	return { ok: true, tokens, start: found, tailMessageCount: width };
}

/**
 * Old assistant `usage` anchors are provider-reported numbers for the old,
 * un-compacted request.  Keeping them in a verbatim tail would make the next
 * check think the context is still 200k although it was just compacted.  Drop
 * only those numeric anchors; content, calls and results stay untouched.
 */
export function stripAssistantUsageFromCompacted(messages) {
	return messages.map((m) => {
		if (!m || m.role !== "assistant") return m;
		const top = Object.prototype.hasOwnProperty.call(m, "usage") && m.usage !== undefined;
		const attr = m.attributes && typeof m.attributes === "object"
			&& Object.prototype.hasOwnProperty.call(m.attributes, "usage") && m.attributes.usage !== undefined;
		if (!top && !attr) return m;
		const copy = { ...m };
		if (top) delete copy.usage;
		if (attr) {
			copy.attributes = { ...m.attributes };
			delete copy.attributes.usage;
		}
		return copy;
	});
}

/** The seven mandatory section headings (test + report convenience). */
export const TIDE_LEDGER_SECTIONS = [
	"## 1. 任务与目标",
	"## 2. 硬约束与偏好",
	"## 3. 已验证的事实与规则",
	"## 4. 失败尝试与报错特征",
	"## 5. 未决假设与下一步",
	"## 6. 要保留的资源与承诺",
	"## 7. 牌局状态提示"
];

export function hasSevenTideSections(text) {
	return TIDE_LEDGER_SECTIONS.every((heading) => typeof text === "string" && text.includes(heading));
}
