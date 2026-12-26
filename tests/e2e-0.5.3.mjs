/**
 * Offline sandbox e2e for Xun Context Tide 0.5.2.
 *
 * This is explicitly a SIMULATION of the Kimi compaction loop using the same
 * real patched kernel functions (estimateMessageTokens, planTideCompactionCut,
 * buildContextCompactionShape, defaultCompactionRetention and the patched
 * AgentFullCompactionService.checkAutoCompaction) with deterministic fake
 * summary text. It is NOT an actual Kimi Work LLM compaction.
 * 0.5.2 adds a harness that drives the real patched compactionWorker /
 * compactionRound methods with stubs only at the model gateway and storage
 * boundary, including missing-section and tail-audit failure injection.
 */
import assert from "node:assert/strict";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";

const here = path.dirname(fileURLToPath(import.meta.url));
const bundlePath = process.env.TIDE_TEST_BUNDLE || path.resolve(here, "../sandbox/kimi-code-v2/kernel-bundle.mjs");
const policy = await import(pathToFileURL(path.resolve(here, "../dist/kernel/tide-kernel-policy.mjs")).href);
const kernel = await import(pathToFileURL(bundlePath).href);
const T = kernel.__xunTideTest;
assert.ok(T, "patched kernel must expose __xunTideTest");

const result = { checks: [], failures: 0 };
function check(name, fn) {
	try {
		fn();
		result.checks.push({ name, ok: true });
	} catch (error) {
		result.failures += 1;
		result.checks.push({ name, ok: false, error: String(error?.stack || error) });
	}
}

// ---------------------------------------------------------------- state gate
const gateState = {
	armed: { "conv-sandbox": { armedAt: 123456 } },
	live: {
		"conv-sandbox": {
			armedAt: 123456, heartbeatAt: 1000000, gameRunning: true, cardActive: true
		}
	}
};
check("gate: armed + live + fresh + card is active exactly at lease boundary", () => {
	let g = policy.gateForState(gateState, "conv-sandbox", 1000000 + 5000, 5000);
	assert.equal(g.active, true);
	g = policy.gateForState(gateState, "conv-sandbox", 1000000 + 5001, 5000);
	assert.equal(g.active, false);
	assert.equal(g.reason, "lease-stale");
});
check("gate: non-card, game off, old-arm lease and unarmed all fail closed", () => {
	const mk = (fn) => { const s = JSON.parse(JSON.stringify(gateState)); fn(s); return s; };
	assert.equal(policy.gateForState(mk(s => s.live["conv-sandbox"].cardActive = false), "conv-sandbox", 1000000).active, false);
	assert.equal(policy.gateForState(mk(s => s.live["conv-sandbox"].gameRunning = false), "conv-sandbox", 1000000).active, false);
	assert.equal(policy.gateForState(mk(s => s.live["conv-sandbox"].armedAt = 999), "conv-sandbox", 1000000).active, false);
	assert.equal(policy.gateForState(mk(s => delete s.armed["conv-sandbox"]), "conv-sandbox", 1000000).active, false);
	assert.equal(policy.gateForState(gateState, "conv-other", 1000000).active, false);
});
check("gate: real path conv id is parents[2] equivalent", () => {
	assert.equal(policy.convIdFromWirePath("C:\\x\\conv-c38b24128b5c0660f4ac2512\\agents\\main\\wire.jsonl"), "conv-c38b24128b5c0660f4ac2512");
	assert.equal(policy.convIdFromWirePath("C:\\x\\agents\\main\\wire.jsonl"), null);
});
check("threshold: 199,999 does not trigger; 200,000 triggers tide; native fallback only when unarmed", () => {
	const g = policy.gateForState(gateState, "conv-sandbox", 1000000);
	assert.equal(policy.chooseCompactionMode(g, 199999, false), null);
	assert.equal(policy.chooseCompactionMode(g, 200000, false), "tide");
	assert.equal(policy.chooseCompactionMode(g, 200000, true), "tide", "unarmed native flag does not misroute when gate active");
	const inactive = { active: false };
	assert.equal(policy.chooseCompactionMode(inactive, 200000, false), null);
	assert.equal(policy.chooseCompactionMode(inactive, 445645, true), "native");
	assert.equal(policy.chooseCompactionMode(inactive, 445645, false), null);
});

// ---------------------------------------------------------- context fixtures
const usage = (total) => ({
	inputOther: Math.max(1, total - 200), inputCacheRead: 0, inputCacheCreation: 0, output: 200
});
const text = "字".repeat(1200);
const user = (i) => ({ role: "user", content: [{ type: "text", text: `U${i} ${text}` }] });
const assistant = (i) => ({ role: "assistant", content: [{ type: "text", text: `A${i} ${text}` }], toolCalls: [], usage: usage(1000) });
const estimate = T.estimateMessageTokens;

// Main fixture: normal alternating context + a tool result big enough that the
// naive 15k boundary starts *inside* the tool-result run. The planner must
// back up to include the assistant call, preserving the pair in the tail.
const history = [];
for (let i = 0; i < 36; i++) {
	history.push(user(i));
	history.push(assistant(i));
}
const callId = "tide-big-call";
const toolCall = { id: callId, name: "Bash", arguments: "{\"command\":\"curl -s http://127.0.0.1:15527/state\"}" };
const callAssistant = {
	role: "assistant", content: [{ type: "text", text: "出牌前先读接口" }],
	toolCalls: [toolCall], usage: usage(200000)
};
history.push(callAssistant);
// Pick a tool-result size that makes the naive start fall exactly on this tool message.
let toolText = "战况原文 ".repeat(5000);
history.push({ role: "tool", toolCallId: callId, content: [{ type: "text", text: toolText }] });

let naiveStart = history.length;
{
	let acc = 0;
	for (let i = history.length - 1; i >= 0; i--) {
		acc += estimate(history[i]);
		naiveStart = i;
		if (acc >= 15000) break;
	}
}
assert.equal(history[naiveStart]?.role, "tool");
assert.equal(naiveStart, history.length - 1);

const summary = [
	"## 1. 任务与目标", "打完当前牌局",
	"## 2. 硬约束与偏好", "不要替用户做别的任务",
	"## 3. 已验证的事实与规则", "无",
	"## 4. 失败尝试与报错特征", "无",
	"## 5. 未决假设与下一步", "无",
	"## 6. 要保留的资源与承诺", "无",
	"## 7. 牌局状态提示", "先现读 SpireLink 接口（默认 127.0.0.1:15527，以现读配置为准）；旧牌面数值不可信。"
].join("\n");

check("ledger instruction: all seven section headings + SpireLink live-read only", () => {
	assert.equal(policy.hasSevenTideSections(policy.TIDE_LEDGER_INSTRUCTION), true);
	const seventh = policy.TIDE_LEDGER_INSTRUCTION.slice(policy.TIDE_LEDGER_INSTRUCTION.indexOf("## 7. 牌局状态提示"));
	assert.match(seventh, /SpireLink/);
	assert.match(seventh, /现读/);
});

check("cut: naive 15k boundary lands on tool -> planner backs up to assistant call", () => {
	assert.equal(history[naiveStart].role, "tool");
	assert.equal(history[naiveStart - 1].role, "assistant");
	const cut = T.planTideCompactionCut(history, estimate, 15000);
	assert.ok(cut);
	assert.equal(cut.compactedCount, naiveStart - 1, "must include the assistant tool call in the verbatim tail");
	assert.equal(history[cut.compactedCount].role, "assistant");
	assert.equal(history[cut.compactedCount].toolCalls[0].id, callId);
	assert.equal(history.at(-1).role, "tool");
	assert.equal(history.at(-1).toolCallId, callId);
	assert.ok(cut.tailTokens >= 15000);
	assert.equal(cut.summaryPrefix.at(-1), history[naiveStart - 2]);
});

let compacted = null;
let cut = null;
check("sandbox loop: buildContextCompactionShape keeps >=15,000 tokens of byte-for-byte original tail", () => {
	cut = T.planTideCompactionCut(history, estimate, 15000);
	const originalTail = history.slice(cut.compactedCount);
	compacted = T.buildContextCompactionShape(history, {
		summary,
		contextSummary: summary,
		compactedCount: cut.compactedCount,
		tokensBefore: 200000,
		protectedTailStart: history.length,
		postCompactionBudget: 450000,
		retentionStrategy: "head-tail-v1"
	}, undefined, T.defaultCompactionRetention);
	const audit = T.verifyTideVerbatimTail(originalTail, compacted.messages, estimate, 15000);
	assert.equal(audit.ok, true, JSON.stringify(audit));
	assert.ok(audit.tokens >= 15000, `only ${audit.tokens} tokens`);
	assert.ok(compacted.messages.length < history.length, "some older span must actually be replaced by the summary");
	assert.ok(compacted.messages.some((m) => m.role === "user" && m.content?.[0]?.text === summary), "summary message present");
	result.tail = {
		plannedTokens: cut.tailTokens, measuredKeptTokens: audit.tokens, originalMessages: originalTail.length,
		compactedMessages: compacted.messages.length,
		estimatedContextBefore: T.estimateMessagesTokens(history), estimatedContextAfter: T.estimateMessagesTokens(compacted.messages)
	};
});

check("sandbox loop: old usage anchors are stripped so a just-compacted context cannot immediately re-trigger", () => {
	assert.ok(compacted, "compaction shape must exist first");
	const stripped = T.stripAssistantUsageFromCompacted(compacted.messages);
	assert.equal(policy.findLatestAssistantUsageIndex(stripped), -1);
	assert.equal(stripped.some((m) => m.role === "assistant" && (m.usage !== undefined || m.attributes?.usage !== undefined)), false);
	// content stays untouched:
	const originalTail = history.slice(cut.compactedCount);
	assert.equal(T.verifyTideVerbatimTail(originalTail, stripped, estimate, 15000).ok, true);
});

check("sandbox loop: a summary that lost the tail is rejected by the invariant verifier", () => {
	const originalTail = history.slice(cut.compactedCount);
	const bad = compacted.messages.filter((m) => !originalTail.includes(m));
	const audit = T.verifyTideVerbatimTail(originalTail, bad, estimate, 15000);
	assert.equal(audit.ok, false);
});
check("0.5.2 source: tokensBefore is back to the stock anchor formula (no latestTideUsage override)", () => {
	const src = fs.readFileSync(bundlePath, "utf8");
	assert.ok(src.includes("const tokensBefore = anchorIndex >= 0 ? assistantUsageTotal(originalHistory[anchorIndex]) : this.historyRequestTokens(prefixToSummarize);"));
	assert.equal(src.includes("latestTideUsage"), false);
	assert.ok(src.includes("tideFailureBlocks"));
});

// ------------------------------------------- actual patched class method test
const temp = fs.mkdtempSync(path.join(os.tmpdir(), "xun-tide-e2e-"));
const statePath = path.join(temp, "state.json");
process.env.KIMI_TIDE_STATE = statePath;
const baseGate = {
	armed: { "conv-sandbox": { armedAt: 777 } },
	live: { "conv-sandbox": { armedAt: 777, heartbeatAt: Date.now(), gameRunning: true, cardActive: true } }
};
function writeGate(mut) {
	const s = JSON.parse(JSON.stringify(baseGate));
	s.live["conv-sandbox"].heartbeatAt = Date.now();
	if (mut) mut(s);
	fs.writeFileSync(statePath, JSON.stringify(s));
}
function historyAt(n, withTool = false) {
	const h = [
		{ role: "user", content: [{ type: "text", text: "继续打牌" }] },
		{ role: "assistant", content: [{ type: "text", text: "看牌" }], toolCalls: [], usage: usage(n) }
	];
	if (withTool) h.push({ role: "tool", toolCallId: "x", content: [{ type: "text", text: "tool result" }] });
	return h;
}
function makeSvc(historyForCheck) {
	const svc = Object.create(T.AgentFullCompactionService.prototype);
	const calls = { tide: [], native: 0 };
	const kv = new Map();
	svc.states = { get: (key) => kv.get(key), set: (key, value) => kv.set(key, value) };
	svc._compacting = null;
	svc.lastCompactedTokenCount = null;
	svc.compactionCountInTurn = 0;
	svc.loopService = { rawHistory: () => historyForCheck };
	svc.strategy = { shouldCompact: (used) => used >= 445645, maxCompactionPerTurn: Infinity, maxOverflowCompactionAttempts: 3 };
	svc.wire = { journalPath: () => "C:\\sandbox\\conv-sandbox\\agents\\main\\wire.jsonl" };
	svc.beginTideAutoCompaction = (_throwOnLimit, used) => { calls.tide.push(used); return true; };
	svc.beginAutoCompaction = () => { calls.native += 1; return true; };
	return { svc, calls };
}
const svcHistory = historyAt(200000);
let { svc, calls } = makeSvc(svcHistory);

check("patched checkAutoCompaction: live armed card 199,999 -> no trigger; 200,000 -> exactly one tide call", () => {
	writeGate();
	svc.lastCompactedTokenCount = null;
	svcHistory[1].usage = usage(199999);
	assert.equal(svc.checkAutoCompaction(), false);
	assert.deepEqual(calls.tide, []);
	svcHistory[1].usage = usage(200000);
	assert.equal(svc.checkAutoCompaction(), true);
	assert.deepEqual(calls.tide, [200000]);
	assert.equal(calls.native, 0);
	// Same height again: the watermark anchored to the trigger value blocks a double trigger.
	svc.lastCompactedTokenCount = 200000;
	assert.equal(svc.checkAutoCompaction(), false);
	assert.deepEqual(calls.tide, [200000]);
});
check("patched checkAutoCompaction: live card turn ignores the much later 445,645 native path", () => {
	svc.lastCompactedTokenCount = 30000;
	svcHistory[1].usage = usage(460000);
	assert.equal(svc.checkAutoCompaction(), true);
	assert.deepEqual(calls.tide, [200000, 460000]);
	assert.equal(calls.native, 0);
});
check("patched checkAutoCompaction: non-card/stale gate falls back to untouched native threshold", () => {
	let x = makeSvc(historyAt(250000));
	writeGate((s) => { s.live["conv-sandbox"].cardActive = false; });
	assert.equal(x.svc.checkAutoCompaction(), false);
	assert.deepEqual(x.calls.tide, []);
	writeGate((s) => { s.live["conv-sandbox"].heartbeatAt = Date.now() - 60000; });
	x = makeSvc(historyAt(250000));
	assert.equal(x.svc.checkAutoCompaction(), false);
	assert.deepEqual(x.calls.tide, []);
	writeGate((s) => { delete s.armed["conv-sandbox"]; });
	x = makeSvc(historyAt(250000));
	assert.equal(x.svc.checkAutoCompaction(), false);
	assert.deepEqual(x.calls.tide, []);
	writeGate((s) => { delete s.armed["conv-sandbox"]; });
	x = makeSvc(historyAt(450000));
	assert.equal(x.svc.checkAutoCompaction(), true);
	assert.equal(x.calls.native, 1);
	assert.deepEqual(x.calls.tide, []);
});

check("0.5.2 cooldown: a failed tide stays blocked across resetForTurn; native fallback still works at 445,645; a new arm clears it", () => {
	// blocked at the same 200k usage / after turn reset -> no tide call
	let x = makeSvc(historyAt(200000));
	writeGate();
	x.svc._tideFailed = { armedAt: 777, tokenCount: 200000 };
	x.svc.lastCompactedTokenCount = 200000;
	assert.equal(x.svc.checkAutoCompaction(), false);
	assert.deepEqual(x.calls.tide, []);
	x.svc.resetForTurn();
	writeGate();
	assert.equal(x.svc.checkAutoCompaction(), false);
	assert.deepEqual(x.calls.tide, []);
	assert.equal(x.svc.lastCompactedTokenCount, null);
	// at the later native threshold the gate is treated as inactive for tide decision -> native
	x = makeSvc(historyAt(450000));
	writeGate();
	x.svc._tideFailed = { armedAt: 777, tokenCount: 200000 };
	x.svc.lastCompactedTokenCount = 200000;
	assert.equal(x.svc.checkAutoCompaction(), true);
	assert.equal(x.calls.native, 1);
	assert.deepEqual(x.calls.tide, []);
	// a fresh arm (armedAt changes) gets a fresh chance at tide
	x = makeSvc(historyAt(200000));
	writeGate((s) => { s.armed["conv-sandbox"].armedAt = 888; s.live["conv-sandbox"].armedAt = 888; });
	x.svc._tideFailed = { armedAt: 777, tokenCount: 200000 };
	x.svc.lastCompactedTokenCount = null;
	assert.equal(x.svc.checkAutoCompaction(), true);
	assert.deepEqual(x.calls.tide, [200000]);
	assert.equal(x.svc._tideFailed, null);
});

// --------------------------------------------------------------------------
// 0.5.2 failure-injection harness: drive the REAL patched compactionWorker /
// compactionRound methods (not stubbed begin methods). Only the model gateway,
// loopService storage, dispatcher and telemetry are deterministic fakes.
// --------------------------------------------------------------------------
const harnessRaw = JSON.parse(JSON.stringify(history));
for (const m of harnessRaw) {
	if (m.role === "assistant" && m.usage) {
		m.attributes = { ...(m.attributes ?? {}), usage: m.usage };
		delete m.usage;
	}
}
function makeFullHarness(summaryForCall, mutateRaw = null) {
	const svc = Object.create(T.AgentFullCompactionService.prototype);
	const kv = new Map();
	svc.states = { get: (k) => kv.get(k), set: (k, v) => kv.set(k, v) };
	svc._compacting = null;
	svc._tideFailed = null;
	svc.lastCompactedTokenCount = null;
	svc.compactionCountInTurn = 0;
	const telemetry = [];
	const dispatches = [];
	const requests = [];
	let raw = JSON.parse(JSON.stringify(harnessRaw));
	if (mutateRaw) mutateRaw(raw);
	const out = { svc, telemetry, dispatches, requests, replaced: 0 };
	const model = {
		compactionTriggerRatio: 0.85, reservedContextSize: 50000,
		maxInputSize: 524288, maxContextSize: 524288, maxOutputSize: 4096
	};
	svc.agent = { agentId: "sandbox-agent", agentContext: {} };
	svc.dispatcher = { dispatch: (e) => dispatches.push(e), afterRestore: () => () => {} };
	svc.telemetry = { track2: (name, props) => telemetry.push({ name, props }) };
	svc.todo = { get: () => [] };
	svc.hooks = { onWillCompact: { run: async () => {} } };
	svc.wire = { journalPath: () => "C:\\sandbox\\conv-sandbox\\agents\\main\\wire.jsonl" };
	svc.tokenCounting = {
		estimateMessage: (m) => T.estimateMessageTokens(m),
		estimateMessages: (ms) => ms.reduce((n, m) => n + T.estimateMessageTokens(m), 0),
		estimateText: (s) => Math.ceil(String(s).length / 2),
		statusSize: () => 43000
	};
	svc.strategy = new T.RuntimeCompactionStrategy(() => ({ model }), T.estimateMessageTokens, T.defaultCompactionRetention);
	svc.getEffectiveMaxContextTokens = () => 524288;
	svc.requestTokens = (messages) => 64 + svc.tokenCounting.estimateMessages(messages);
	svc.postCompactionOverheadTokens = () => 64;
	svc.loopService = {
		flushReminders() {},
		rawHistory: () => raw,
		previewRequestContent: () => ({ systemPrompt: "system", tools: [], messages: raw }),
		data: () => ({ thinkingLevel: "off", modelAlias: "k3d2-flash" }),
		resolveModelContext: () => ({ model, thinkingLevel: "off", maxOutputSize: 4096 }),
		resolveMaxOutputTokens: (x) => x,
		requester: {
			with(req) {
				return {
					async generate() {
						requests.push(req);
						const s = summaryForCall(requests.length);
						return {
							type: "done", requestId: `probe-req-${requests.length}`,
							finish: { finishReason: "stop" },
							message: { content: [{ type: "text", text: s }] },
							usage: { inputOther: 1000, inputCacheRead: 0, inputCacheCreation: 0, output: 100, source: "remote" }
						};
					}
				};
			}
		},
		replaceHistory: (messages, _reason, onAccepted) => { out.replaced += 1; raw = messages; onAccepted?.(); return true; }
	};
	svc._onDidFinishCompaction = { fire() {} };
	svc.captureWireLines = async () => undefined;
	return out;
}
async function acheck(name, fn) {
	try {
		await fn();
		result.checks.push({ name, ok: true });
	} catch (error) {
		result.failures += 1;
		result.checks.push({ name, ok: false, error: String(error?.stack || error) });
	}
}

await acheck("0.5.2 full compactionRound success: real patched methods compact once, tail>=15k, usage stripped, tokensBefore=anchor(1000), tokensAfter callback=43000", async () => {
	const h = makeFullHarness(() => summary);
	writeGate();
	assert.equal(h.svc.checkAutoCompaction(), true);
	const task = h.svc._compacting;
	assert.ok(task && task.promise, "begin must create a real compaction task");
	const out = await task.promise;
	assert.equal(h.requests.length, 1);
	assert.equal(h.replaced, 1);
	assert.equal(out.tokensBefore, 1000, "tokensBefore must be the anchor usage, never the 200k latest trigger usage");
	assert.equal(out.tokensAfter, 43000);
	assert.ok(task.tideTailTokens >= 15000, `tide tail was ${task.tideTailTokens}`);
	assert.equal(h.svc.lastCompactedTokenCount, 200000, "watermark anchored to trigger tokens");
	assert.equal(h.svc._tideFailed, null);
	assert.ok(h.telemetry.some((t) => t.name === "compaction_finished" && t.props?.tokens_before === 1000));
	const beginEvent = h.dispatches.find((e) => e.type === "full_compaction.begin");
	assert.equal(beginEvent?.tide, true);
	assert.equal(beginEvent?.tideSource, "armed-card-compaction-auto");
	assert.equal(beginEvent?.serialize().tideSource, "armed-card-compaction-auto");
	writeGate();
	assert.equal(h.svc.checkAutoCompaction(), false);
	assert.equal(h.requests.length, 1);
	result.checks.push({ name: "0.5.2 success harness evidence", ok: true, detail: { tokensBefore: out.tokensBefore, tokensAfter: out.tokensAfter, tideTailTokens: task.tideTailTokens, llmRequests: h.requests.length, replaceHistoryCalls: h.replaced } });
});

await acheck("0.5.2 failure injection A: missing seven-section ledger -> 1 LLM request, replaceHistory 0, same watermark and next turn never re-burn", async () => {
	const h = makeFullHarness(() => "## 1. 任务与目标\n缺了节");
	writeGate();
	assert.equal(h.svc.checkAutoCompaction(), true);
	const task = h.svc._compacting;
	await assert.rejects(task.promise, /ledger missing sections/);
	assert.equal(h.requests.length, 1, "exactly one summarisation LLM request");
	assert.equal(h.replaced, 0, "replaceHistory must not run on validation failure");
	assert.deepEqual(h.svc._tideFailed, { armedAt: 777, tokenCount: 200000 });
	assert.equal(h.svc.lastCompactedTokenCount, 200000);
	assert.equal(h.svc.compactionCountInTurn, 1);
	assert.ok(h.telemetry.some((t) => t.name === "compaction_failed" && t.props?.tokens_before === 1000));
	writeGate();
	assert.equal(h.svc.checkAutoCompaction(), false);
	assert.equal(h.svc.checkAutoCompaction(), false);
	assert.equal(h.requests.length, 1);
	const evidenceA = { llmRequests: h.requests.length, replaceHistoryCalls: h.replaced, tideFailed: { ...h.svc._tideFailed }, lastCompactedTokenCount: h.svc.lastCompactedTokenCount };
	h.svc.resetForTurn();
	writeGate();
	assert.equal(h.svc.checkAutoCompaction(), false, "failure cooldown must survive resetForTurn");
	assert.equal(h.requests.length, 1);
	assert.equal(h.replaced, 0);
	result.checks.push({ name: "0.5.2 failure harness A evidence", ok: true, detail: evidenceA });
});

await acheck("0.5.2 failure injection B: good ledger but tail invariant broken -> 1 LLM request, replaceHistory 0, no re-burn", async () => {
	const h = makeFullHarness(() => summary);
	const original = h.svc.strategy.retentionStrategy;
	h.svc.strategy.retentionStrategy = {
		...original,
		retain(args) {
			const out = original.retain(args);
			return { ...out, afterSummary: out.afterSummary.slice(0, -1) };
		}
	};
	writeGate();
	assert.equal(h.svc.checkAutoCompaction(), true);
	const task = h.svc._compacting;
	await assert.rejects(task.promise, /verbatim tail invariant failed/);
	assert.equal(h.requests.length, 1, "exactly one summarisation LLM request");
	assert.equal(h.replaced, 0, "replaceHistory must not run when tail audit fails");
	assert.deepEqual(h.svc._tideFailed, { armedAt: 777, tokenCount: 200000 });
	assert.equal(h.svc.lastCompactedTokenCount, 200000);
	writeGate();
	assert.equal(h.svc.checkAutoCompaction(), false);
	assert.equal(h.requests.length, 1);
	assert.equal(h.replaced, 0);
	result.checks.push({ name: "0.5.2 failure harness B evidence", ok: true, detail: { llmRequests: h.requests.length, replaceHistoryCalls: h.replaced, tideFailed: h.svc._tideFailed, lastCompactedTokenCount: h.svc.lastCompactedTokenCount } });
});

await acheck("0.5.2 failure injection C: a tool-budget projected trigger (used 199,000 but projected >=200,000) also cannot re-burn after failure", async () => {
	const h = makeFullHarness(() => "## 1. 任务与目标\n缺了节", (raw) => {
		const idx = raw.findLastIndex((m) => m.role === "assistant" && m.attributes?.usage);
		raw[idx].attributes.usage = usage(199000);
	});
	writeGate();
	assert.equal(h.svc.checkAutoCompaction(), true);
	const task = h.svc._compacting;
	await assert.rejects(task.promise, /ledger missing sections/);
	assert.equal(h.requests.length, 1);
	assert.equal(h.replaced, 0);
	const failedAt = h.svc._tideFailed?.tokenCount;
	assert.ok(failedAt > 200000, `projected trigger must be recorded (>200k), got ${failedAt}`);
	writeGate();
	assert.equal(h.svc.checkAutoCompaction(), false, "lower raw usage than projected trigger must not clear the failure cooldown");
	assert.equal(h.svc.checkAutoCompaction(), false);
	assert.equal(h.requests.length, 1);
	assert.equal(h.replaced, 0);
	result.checks.push({ name: "0.5.2 failure harness C evidence", ok: true, detail: { llmRequests: h.requests.length, replaceHistoryCalls: h.replaced, tideFailedTokenCount: failedAt, rawUsedTokens: 199000 } });
});

check("0.5.2 C-1 direct: an inactive gate without armedAt never clears the failure cooldown; a numeric new armedAt still clears", () => {
	const svc = Object.create(T.AgentFullCompactionService.prototype);
	svc._tideFailed = { armedAt: 777, tokenCount: 200000 };
	const now = Date.now();
	const armedState = {
		armed: { "conv-sandbox": { armedAt: 777 } },
		live: { "conv-sandbox": { armedAt: 777, heartbeatAt: now, gameRunning: true, cardActive: true, pid: 1 } }
	};
	const cardGate = policy.gateForState(armedState, "conv-sandbox", now);
	assert.equal(cardGate.active, true);
	assert.equal(cardGate.armedAt, 777);
	assert.equal(svc.tideFailureBlocks(cardGate), true);
	const nonCardState = JSON.parse(JSON.stringify(armedState));
	nonCardState.live["conv-sandbox"].cardActive = false;
	const nonCardGate = policy.gateForState(nonCardState, "conv-sandbox", now);
	assert.equal(nonCardGate.active, false);
	assert.equal(Object.prototype.hasOwnProperty.call(nonCardGate, "armedAt"), false, "not-card-turn gate intentionally carries no armedAt");
	assert.equal(svc.tideFailureBlocks(nonCardGate), true, "undefined armedAt must NOT be treated as a different arm");
	assert.deepEqual(svc._tideFailed, { armedAt: 777, tokenCount: 200000 });
	assert.equal(svc.tideFailureBlocks(cardGate), true);
	const newArmState = {
		armed: { "conv-sandbox": { armedAt: 888 } },
		live: { "conv-sandbox": { armedAt: 888, heartbeatAt: now, gameRunning: true, cardActive: true, pid: 1 } }
	};
	const newArmGate = policy.gateForState(newArmState, "conv-sandbox", now);
	assert.equal(newArmGate.active, true);
	assert.equal(newArmGate.armedAt, 888);
	assert.equal(svc.tideFailureBlocks(newArmGate), false, "a new numeric armedAt must still clear");
	assert.equal(svc._tideFailed, null);
});

await acheck("0.5.2 C-1 regression through checkAutoCompaction: failed tide -> non-card chat/status turn -> same-armedAt card turn stays blocked with 1 LLM request", async () => {
	const h = makeFullHarness(() => "## 1. 任务与目标\n缺了节");
	writeGate();
	assert.equal(h.svc.checkAutoCompaction(), true);
	await assert.rejects(h.svc._compacting.promise, /ledger missing sections/);
	assert.equal(h.requests.length, 1);
	assert.deepEqual(h.svc._tideFailed, { armedAt: 777, tokenCount: 200000 });
	// A non-card turn starts: resetForTurn clears lastCompactedTokenCount; the
	// fresh gate is {active:false, reason:"not-card-turn"} with no armedAt field.
	h.svc.resetForTurn();
	writeGate((s) => { s.live["conv-sandbox"].cardActive = false; });
	assert.equal(h.svc.checkAutoCompaction(), false);
	assert.deepEqual(h.svc._tideFailed, { armedAt: 777, tokenCount: 200000 }, "non-card checkAutoCompaction must not clear _tideFailed");
	assert.equal(h.requests.length, 1);
	// Back to a card turn with the SAME arm: resetForTurn again, fresh card gate.
	h.svc.resetForTurn();
	writeGate();
	assert.equal(h.svc.checkAutoCompaction(), false, "same armedAt card turn after an interleaved non-card turn must stay in cooldown");
	assert.equal(h.requests.length, 1);
	assert.equal(h.replaced, 0);
	assert.deepEqual(h.svc._tideFailed, { armedAt: 777, tokenCount: 200000 });
	result.checks.push({ name: "0.5.2 C-1 regression evidence", ok: true, detail: { llmRequests: h.requests.length, replaceHistoryCalls: h.replaced, tideFailed: h.svc._tideFailed, sequence: "fail -> resetForTurn -> not-card-turn check -> resetForTurn -> same armedAt card check" } });
});

fs.rmSync(temp, { recursive: true, force: true });
console.log(JSON.stringify(result, null, 2));
if (result.failures > 0) process.exit(1);
