/**
 * 后备控制通道（Worker 侧）
 *
 * 隧道断开时外部无法访问树莓派，所以反过来：树莓派主动轮询这里取指令。
 * KV 里只有一个指令槽，取走即删除，所以同一条指令只会被执行一次。
 */

export interface FallbackEnv {
  KV: KVNamespace;
}

/** 指令白名单。树莓派侧还有第二道校验，这里先挡住前端传来的非法值 */
export const ALLOWED_ACTIONS = [
  'start',
  'stop',
  'restart',
  'restart-tunnel',
  'restart-control',
] as const;

export type FallbackAction = (typeof ALLOWED_ACTIONS)[number];

/**
 * 指令存活时间（秒）。
 *
 * **必须大于树莓派的 `control.poll_interval`**，否则指令会在被取走之前就过期：
 * 通道看起来一切正常（轮询 200、心跳照写），但按哪个按钮都不会有反应。
 * 树莓派默认 30 分钟取一次，这里给两个周期加余量，顺便容忍一次取失败。
 *
 * 两边的值分居两个语言、两个文件，没法在编译期核对，所以树莓派会在轮询时
 * 拿到这个值并自我检查（见 src/control/fallback.py 的 `_check_command_ttl`）。
 */
export const COMMAND_TTL_SECONDS = 60 * 60;

/** 执行结果保留时间（秒），只为了让面板看得到 */
export const RESULT_TTL_SECONDS = 60 * 60;

/**
 * 心跳最短写入间隔（秒）。
 *
 * KV 免费版每天只有 1000 次写，而免费额度耗尽会让后备通道当天彻底失效，
 * 所以状态没变时不重复写。
 */
export const HEARTBEAT_INTERVAL_SECONDS = 30 * 60;

const COMMAND_KEY = 'fallback:command';
const RESULT_KEY = 'fallback:result';
const HEARTBEAT_KEY = 'fallback:heartbeat';

/** 心跳字段的长度上限，避免查询参数把 KV 值撑大 */
const MAX_STATE_LENGTH = 32;

export interface Heartbeat {
  at: number;
  detector: string;
  tunnel: string;
  pid: string;
}

export interface FallbackCommand {
  id: string;
  action: FallbackAction;
  created_at: number;
}

export interface FallbackResult {
  id: string;
  action: string;
  ok: boolean;
  message: string;
  finished_at: number;
}

export interface FallbackView {
  command: FallbackCommand | null;
  result: FallbackResult | null;
  heartbeat: Heartbeat | null;
}

export function isAllowedAction(action: unknown): action is FallbackAction {
  return (
    typeof action === 'string' &&
    (ALLOWED_ACTIONS as readonly string[]).includes(action)
  );
}

/**
 * 是否要把这次心跳写进 KV。
 *
 * 状态变化随时写，状态没变则按 HEARTBEAT_INTERVAL_SECONDS 节流；
 * 心跳是面板判断"树莓派是死是活"的唯一依据，所以优先保证它在变的时候是真的。
 */
export function shouldRefreshHeartbeat(
  previous: { at?: unknown; detector?: unknown; tunnel?: unknown } | null,
  current: { detector: string; tunnel: string },
  now: number,
): boolean {
  if (!previous || typeof previous.at !== 'number' || !Number.isFinite(previous.at)) {
    return true;
  }
  if (previous.detector !== current.detector) return true;
  if (previous.tunnel !== current.tunnel) return true;
  return now - previous.at >= HEARTBEAT_INTERVAL_SECONDS;
}

/** 面板下发一条指令 */
export async function enqueueCommand(
  action: unknown,
  env: FallbackEnv,
  now: number,
): Promise<{ success: boolean; error?: string }> {
  if (!isAllowedAction(action)) {
    return { success: false, error: `未知指令：${String(action)}` };
  }

  await env.KV.put(
    COMMAND_KEY,
    JSON.stringify({ id: crypto.randomUUID(), action, created_at: now }),
    { expirationTtl: COMMAND_TTL_SECONDS },
  );

  // 新指令下发了，上一条的回执就不再是当前状态
  await env.KV.delete(RESULT_KEY);

  return { success: true };
}

/** 面板读取：待执行指令、最后一次回执、心跳 */
export async function getFallbackView(env: FallbackEnv): Promise<FallbackView> {
  const [command, result, heartbeat] = await Promise.all([
    readJson<FallbackCommand>(env, COMMAND_KEY),
    readJson<FallbackResult>(env, RESULT_KEY),
    readJson<Heartbeat>(env, HEARTBEAT_KEY),
  ]);

  return { command, result, heartbeat };
}

/**
 * 树莓派取指令
 *
 * 取走即删除，保证同一条指令只执行一次；顺带上报心跳。
 * 同时把指令存活时间告诉对方，让它能自查轮询间隔有没有配得比 TTL 还大。
 */
export async function pollCommand(
  heartbeat: unknown,
  env: FallbackEnv,
  now: number,
): Promise<{ command: FallbackCommand | null; command_ttl_seconds: number }> {
  const raw = await env.KV.get(COMMAND_KEY);
  let command: FallbackCommand | null = null;

  if (raw) {
    command = normalizeCommand(parseJson(raw));
    // 先删再执行：指令执行完才删的话，自重启那条指令会因为进程被杀而无限重放
    await env.KV.delete(COMMAND_KEY);
  }

  const current = normalizeHeartbeat(heartbeat);
  const previous = await readJson<Heartbeat>(env, HEARTBEAT_KEY);

  // 取到指令说明树莓派活着，这时候的心跳一定要写，面板正等着看结果
  if (command || shouldRefreshHeartbeat(previous, current, now)) {
    await env.KV.put(HEARTBEAT_KEY, JSON.stringify({ at: now, ...current }));
  }

  return { command, command_ttl_seconds: COMMAND_TTL_SECONDS };
}

/** 树莓派回执执行结果 */
export async function recordResult(
  body: unknown,
  env: FallbackEnv,
  now: number,
): Promise<{ success: boolean; error?: string }> {
  if (!body || typeof body !== 'object' || Array.isArray(body)) {
    return { success: false, error: 'Invalid result body' };
  }

  const payload = body as Record<string, unknown>;

  await env.KV.put(
    RESULT_KEY,
    JSON.stringify({
      id: String(payload.id ?? ''),
      action: String(payload.action ?? ''),
      ok: payload.ok === true,
      message: String(payload.message ?? '').slice(0, 200),
      finished_at: now,
    }),
    { expirationTtl: RESULT_TTL_SECONDS },
  );

  return { success: true };
}

function normalizeHeartbeat(heartbeat: unknown) {
  const source = (
    heartbeat && typeof heartbeat === 'object' ? heartbeat : {}
  ) as Record<string, unknown>;

  return {
    detector: normalizeState(source.detector),
    tunnel: normalizeState(source.tunnel),
    pid: normalizeState(source.pid),
  };
}

function normalizeState(value: unknown): string {
  if (typeof value !== 'string') return 'unknown';

  const trimmed = value.trim();
  if (!trimmed || trimmed.length > MAX_STATE_LENGTH) return 'unknown';

  return trimmed;
}

async function readJson<T>(env: FallbackEnv, key: string): Promise<T | null> {
  const raw = await env.KV.get(key);
  return raw ? (parseJson(raw) as T | null) : null;
}

function parseJson(raw: string): unknown | null {
  try {
    return JSON.parse(raw);
  } catch {
    return null;
  }
}

/** 解析指令，内容坏掉时当作没有指令 */
function normalizeCommand(value: unknown): FallbackCommand | null {
  if (!value || typeof value !== 'object') return null;

  const record = value as Record<string, unknown>;
  if (typeof record.action !== 'string') return null;

  return {
    id: typeof record.id === 'string' ? record.id : '',
    action: record.action as FallbackAction,
    created_at: typeof record.created_at === 'number' ? record.created_at : 0,
  };
}
