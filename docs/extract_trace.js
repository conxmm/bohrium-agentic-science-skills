#!/usr/bin/env node
/**
 * 从 DSH 原生会话日志（session.v4.jsonl.zstd）提取**真实**轨迹，输出 Playground
 * 可直接接受的归一化 ARM trace steps（`{"steps":[...]}`）。
 *
 * 设计原则（重要）：
 *  - 只做「读 + 忠实映射」。每个 step 的 body / tool_args / tool_output /
 *    tool_call_id / timestamp 都来自会话事件本身，不编造内容。
 *  - tool_call 与 tool_result 用会话里真实的 callId 配对；没有对应结果的
 *    tool_call 降级为 observation，避免产生无法配对的调用。
 *  - tokens_in / tokens_out 取会话事件里真实记录的 usage；
 *    cost_usd 用与 Playground CLI 相同的价目表由真实 token 换算而来（估值，非实测账单）。
 *  - 全程对凭据做脱敏。
 *
 * 用法:
 *   node docs/extract_trace.js --list
 *   node docs/extract_trace.js --session <目录|文件> --out <trace.json>
 *   node docs/extract_trace.js --session <目录> --out <t.json> --model deepseek-v4.1-flash
 */
'use strict';

const fs = require('fs');
const path = require('path');
const zlib = require('zlib');

const SESSIONS_ROOT = 'C:\\Users\\Lenovo\\.dsh\\sessions';

// 与 Playground CLI dist/index.js 中的 PRICE_IN / PRICE_OUT 保持一致
const PRICE_IN = {
  'deepseek-v4-pro': 0.27, 'deepseek-v3': 0.14,
  'claude-opus-4-7': 15.0, 'claude-sonnet-4-6': 3.0,
  'claude-opus-4-5': 15.0, 'claude-sonnet-4-5': 3.0,
  'gpt-4o': 2.5, 'gpt-4o-mini': 0.15, 'gpt-5': 5.0,
};
const PRICE_OUT = {
  'deepseek-v4-pro': 1.10, 'deepseek-v3': 0.28,
  'claude-opus-4-7': 75.0, 'claude-sonnet-4-6': 15.0,
  'claude-opus-4-5': 75.0, 'claude-sonnet-4-5': 15.0,
  'gpt-4o': 10.0, 'gpt-4o-mini': 0.60, 'gpt-5': 15.0,
};

const SECRET_PATTERNS = [
  [/asp_[0-9a-f]{40,}/g, 'asp_<REDACTED>'],
  [/ghp_[A-Za-z0-9]{30,}/g, 'ghp_<REDACTED>'],
  [/github_pat_[A-Za-z0-9_]{30,}/g, 'github_pat_<REDACTED>'],
  [/sk-[A-Za-z0-9]{20,}/g, 'sk-<REDACTED>'],
  [/AKIA[0-9A-Z]{16}/g, 'AKIA<REDACTED>'],
];

function redact(text) {
  if (typeof text !== 'string') return text;
  let out = text;
  for (const [re, rep] of SECRET_PATTERNS) out = out.replace(re, rep);
  return out;
}

function tracePrice(model, kind) {
  const lower = (model || '').toLowerCase();
  const table = kind === 'in' ? PRICE_IN : PRICE_OUT;
  for (const [name, price] of Object.entries(table)) {
    if (lower.includes(name)) return price;
  }
  return kind === 'in' ? 0.50 : 1.50;
}

function estimateCostUsd(model, tokensIn, tokensOut) {
  return Number(((tokensIn * tracePrice(model, 'in') + tokensOut * tracePrice(model, 'out')) / 1e6).toFixed(6));
}

/* ------------------------------------------------------------ 解压 */

function findSessionFiles(root) {
  const out = [];
  (function walk(dir) {
    let ents;
    try { ents = fs.readdirSync(dir, { withFileTypes: true }); } catch { return; }
    for (const e of ents) {
      const p = path.join(dir, e.name);
      if (e.isDirectory()) walk(p);
      else if (e.name.endsWith('.jsonl.zstd')) out.push(p);
    }
  })(root);
  return out;
}

/** 多 zstd frame 追加格式：按魔数切帧逐帧解压。 */
function readZstd(file) {
  const buf = fs.readFileSync(file);
  const MAGIC = Buffer.from([0x28, 0xb5, 0x2f, 0xfd]);
  const starts = [];
  let i = 0;
  for (;;) {
    const k = buf.indexOf(MAGIC, i);
    if (k < 0) break;
    starts.push(k);
    i = k + 4;
  }
  if (!starts.length) return buf.toString('utf8');
  const parts = [];
  for (let j = 0; j < starts.length; j++) {
    const start = starts[j];
    const end = j + 1 < starts.length ? starts[j + 1] : buf.length;
    try { parts.push(zlib.zstdDecompressSync(buf.subarray(start, end)).toString('utf8')); }
    catch { /* 坏帧跳过 */ }
  }
  return parts.join('');
}

function parseEvents(text) {
  const events = [];
  for (const line of text.split('\n')) {
    const t = line.trim();
    if (!t) continue;
    try {
      const o = JSON.parse(t);
      if (o && typeof o === 'object' && o.type) events.push(o);
    } catch { /* 跳过坏行 */ }
  }
  events.sort((a, b) => (a.seq ?? 0) - (b.seq ?? 0));
  return events;
}

/* ------------------------------------------------------------ 转换 */

function blocksToText(content) {
  if (content == null) return '';
  if (typeof content === 'string') return content;
  if (!Array.isArray(content)) return '';
  const parts = [];
  for (const b of content) {
    if (typeof b === 'string') { parts.push(b); continue; }
    if (!b || typeof b !== 'object') continue;
    if (b.type === 'text' && typeof b.text === 'string') parts.push(b.text);
    else if (b.type === 'thinking' && typeof b.thinking === 'string') parts.push(`[thinking] ${b.thinking}`);
  }
  return parts.join('\n');
}

function asString(v) {
  if (v == null) return '';
  if (typeof v === 'string') return v;
  try { return JSON.stringify(v); } catch { return String(v); }
}

function isoFromMs(ms) {
  try { return new Date(ms).toISOString().replace(/\.\d{3}Z$/, 'Z'); } catch { return null; }
}

/**
 * 会话事件 -> ARM steps。
 * 依赖：tool/call 事件带 callId，tool/result 事件带 message.toolCallId。
 */
function buildSteps(events, model) {
  // 先收集所有 tool/result 的 callId，用于配对判断
  const resultIds = new Set();
  for (const ev of events) {
    if (ev.type !== 'tool/result') continue;
    const id = ev.data?.message?.toolCallId || ev.data?.toolCallId;
    if (id) resultIds.add(String(id));
  }

  const steps = [];
  let order = 0;
  const push = (s) => { order += 1; steps.push(Object.assign({ step_order: order, step_id: `${s.step_type}_${order}_${order.toString(16)}` }, s)); };

  for (const ev of events) {
    const d = ev.data || {};
    const ts = isoFromMs(ev.time) || undefined;

    if (ev.type === 'user/message') {
      const text = blocksToText(d.content).trim();
      if (!text) continue;
      push({
        step_type: 'observation', type: 'observation',
        title: 'user instruction',
        body: redact(text).slice(0, 8000),
        ...(ts ? { timestamp: ts } : {}),
      });
      continue;
    }

    if (ev.type === 'assistant/message') {
      const content = d.message?.content;
      const t = blocksToText(content).trim();
      const usage = d.usage || {};
      const tin = Number(usage.inputTokens) || 0;
      const tout = Number(usage.outputTokens) || 0;

      if (t) {
        const step = {
          step_type: 'thought', type: 'thought',
          title: 'reasoning',
          body: redact(t).slice(0, 8000),
          ...(ts ? { timestamp: ts } : {}),
        };
        if (tin || tout) {
          step.tokens_in = tin;
          step.tokens_out = tout;
          step.cost_usd = estimateCostUsd(model, tin, tout);
          if (model) step.model_id = model;
        }
        push(step);
      } else if (tin || tout) {
        // 只有工具调用没有文本时，把 usage 记在第一个 tool_call 上
        const step = {
          step_type: 'thought', type: 'thought',
          title: 'reasoning',
          body: '(assistant issued tool calls without prose)',
          ...(ts ? { timestamp: ts } : {}),
          tokens_in: tin, tokens_out: tout,
          cost_usd: estimateCostUsd(model, tin, tout),
        };
        if (model) step.model_id = model;
        push(step);
      }

      // 工具调用块
      if (Array.isArray(content)) {
        for (const b of content) {
          if (!b || b.type !== 'tool-call') continue;
          const callId = String(b.id || '');
          const name = String(b.name || '');
          const argsText = redact(asString(b.arguments)).slice(0, 4000);
          if (callId && resultIds.has(callId)) {
            push({
              step_type: 'tool_call', type: 'tool_call',
              title: `tool call: ${name}`,
              tool_name: name,
              tool_call_id: callId,
              tool_args: { raw: argsText },
              body: `${name}(${argsText})`.slice(0, 8000),
              ...(ts ? { timestamp: ts } : {}),
            });
          } else {
            // 没有对应结果：不制造无法配对的 tool_call
            push({
              step_type: 'observation', type: 'observation',
              title: `tool call without result: ${name}`,
              body: redact(`${name}(${argsText}) — no matching tool_result in session`).slice(0, 8000),
              ...(ts ? { timestamp: ts } : {}),
            });
          }
        }
      }
      continue;
    }

    if (ev.type === 'tool/result') {
      const callId = d.message?.toolCallId || d.toolCallId;
      if (!callId) continue;
      const text = blocksToText(d.message?.content).trim();
      push({
        step_type: 'tool_result', type: 'tool_result',
        title: 'tool result',
        tool_call_id: String(callId),
        body: redact(text).slice(0, 8000),
        ...(ts ? { timestamp: ts } : {}),
      });
      continue;
    }

    if (ev.type === 'error' || ev.type === 'session/error') {
      const text = asString(d.message || d.error || 'error');
      push({
        step_type: 'error', type: 'error',
        title: 'session error',
        body: redact(text).slice(0, 8000),
        ...(ts ? { timestamp: ts } : {}),
      });
    }
  }

  return steps;
}

/* ------------------------------------------------------------ main */

function main() {
  const argv = process.argv.slice(2);
  const arg = (k, dflt) => {
    const i = argv.indexOf('--' + k);
    return i >= 0 && argv[i + 1] ? argv[i + 1] : dflt;
  };

  if (argv.includes('--list')) {
    for (const f of findSessionFiles(SESSIONS_ROOT)) {
      const st = fs.statSync(f);
      let info = '（解析失败）';
      try {
        const steps = buildSteps(parseEvents(readZstd(f)), 'deepseek-v4.1-flash');
        const cost = steps.reduce((s, x) => s + (x.cost_usd || 0), 0);
        const tokens = steps.reduce((s, x) => s + (x.tokens_in || 0) + (x.tokens_out || 0), 0);
        info = `steps=${String(steps.length).padStart(4)}  tokens=${String(tokens).padStart(7)}  cost=$${cost.toFixed(4)}`;
      } catch { /* ignore */ }
      console.log(`${st.mtime.toISOString()}  ${String(st.size).padStart(9)}B  ${info}  ${f}`);
    }
    return 0;
  }

  const session = arg('session');
  const outPath = arg('out');
  const model = arg('model', 'deepseek-v4.1-flash');
  if (!session || !outPath) {
    console.error('用法: node extract_trace.js --session <目录|文件> --out <trace.json> [--model M]');
    return 2;
  }

  let file = session;
  if (fs.existsSync(session) && fs.statSync(session).isDirectory()) {
    const found = findSessionFiles(session);
    if (!found.length) { console.error('目录下没有 .jsonl.zstd: ' + session); return 2; }
    file = found.sort((a, b) => fs.statSync(b).mtimeMs - fs.statSync(a).mtimeMs)[0];
  }
  if (!fs.existsSync(file)) { console.error('文件不存在: ' + file); return 2; }

  const steps = buildSteps(parseEvents(readZstd(file)), model);
  if (!steps.length) { console.error('未能提取任何步骤: ' + file); return 1; }

  // 严格校验（与 CLI validateTraceSteps 同规则），提前暴露问题
  const failures = [];
  const calls = new Set(), results = new Set(), ids = new Set();
  let cost = 0, tokens = 0, longThoughts = 0;
  let prev = null, monotonic = true;
  for (const s of steps) {
    if (!['thought', 'tool_call', 'tool_result', 'artifact', 'decision', 'error', 'observation'].includes(s.step_type)) {
      failures.push(`非法 step_type: ${s.step_type}`);
    }
    if (s.step_type === 'tool_call' && s.tool_call_id) calls.add(s.tool_call_id);
    if (s.step_type === 'tool_result' && s.tool_call_id) results.add(s.tool_call_id);
    cost += s.cost_usd || 0;
    tokens += (s.tokens_in || 0) + (s.tokens_out || 0);
    if (s.step_type === 'thought' && String(s.body || '').length >= 80) longThoughts += 1;
    if (ids.has(s.step_id)) failures.push(`重复 step_id: ${s.step_id}`);
    ids.add(s.step_id);
    if (s.timestamp) {
      if (prev && s.timestamp < prev) monotonic = false;
      prev = s.timestamp;
    }
  }
  const unpaired = [...calls].filter((x) => !results.has(x));
  if (unpaired.length) failures.push(`tool_call 未配对: ${unpaired.length}`);
  if (cost < 0.01) failures.push(`cost_floor: total=${cost.toFixed(6)} < 0.01`);
  if (longThoughts < 3) failures.push(`thought_chain_thin: ${longThoughts} 条 >=80 字符`);
  if (!monotonic) failures.push('timestamp 非单调递增');
  if (!tokens && !cost) failures.push('zero_resource_signals');

  const payload = { steps };
  fs.mkdirSync(path.dirname(path.resolve(outPath)), { recursive: true });
  fs.writeFileSync(outPath, JSON.stringify(payload, null, 2), 'utf8');

  console.log(JSON.stringify({
    source: path.basename(file),
    out: outPath,
    total_steps: steps.length,
    long_thoughts: longThoughts,
    paired_tool_calls: `${[...calls].filter((x) => results.has(x)).length}/${calls.size}`,
    total_tokens: tokens,
    total_cost_usd: Number(cost.toFixed(6)),
    valid: failures.length === 0,
    failures,
  }, null, 2));

  return failures.length ? 1 : 0;
}

process.exit(main());
