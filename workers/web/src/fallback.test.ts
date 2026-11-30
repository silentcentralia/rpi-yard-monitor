import { describe, expect, it } from 'vitest';
import {
  COMMAND_TTL_SECONDS,
  HEARTBEAT_INTERVAL_SECONDS,
  enqueueCommand,
  getFallbackView,
  isAllowedAction,
  pollCommand,
  recordResult,
  shouldRefreshHeartbeat,
} from './fallback';

/** KV 的内存实现，语义与真实 KV 一致 */
class FakeKV {
  store = new Map<string, { value: string; ttl?: number }>();

  async get(key: string): Promise<string | null> {
    return this.store.get(key)?.value ?? null;
  }

  async put(key: string, value: string, options?: { expirationTtl?: number }) {
    this.store.set(key, { value, ttl: options?.expirationTtl });
  }

  async delete(key: string) {
    this.store.delete(key);
  }
}

const env = () => ({ KV: new FakeKV() as unknown as KVNamespace });

const NOW = 1_800_000_000;

const heartbeat = (over: Partial<Record<string, string>> = {}) => ({
  detector: 'active',
  tunnel: 'active',
  pid: '4747',
  ...over,
});

describe('command TTL', () => {
  // 这条曾经真的出过问题：轮询间隔从 5 分钟改成 30 分钟时，12 分钟的 TTL
  // 会让每条指令都在被取走之前过期——通道看起来完全正常，但按哪个按钮都没反应。
  it('stays longer than a 30-minute poll interval', () => {
    expect(COMMAND_TTL_SECONDS).toBeGreaterThan(30 * 60);
  });
});

describe('isAllowedAction', () => {
  it('accepts the five whitelisted actions', () => {
    for (const action of [
      'start',
      'stop',
      'restart',
      'restart-tunnel',
      'restart-control',
    ]) {
      expect(isAllowedAction(action)).toBe(true);
    }
  });

  it('rejects anything else', () => {
    for (const action of ['rm-rf', '', null, undefined, 42, 'Start', 'start ']) {
      expect(isAllowedAction(action)).toBe(false);
    }
  });
});

describe('shouldRefreshHeartbeat', () => {
  it('refreshes when nothing is stored yet', () => {
    expect(shouldRefreshHeartbeat(null, heartbeat(), NOW)).toBe(true);
  });

  it('refreshes when the detector state changed', () => {
    const previous = { at: NOW - 10, ...heartbeat() };
    const current = heartbeat({ detector: 'failed' });

    expect(shouldRefreshHeartbeat(previous, current, NOW)).toBe(true);
  });

  it('refreshes when the tunnel state changed', () => {
    const previous = { at: NOW - 10, ...heartbeat() };
    const current = heartbeat({ tunnel: 'inactive' });

    expect(shouldRefreshHeartbeat(previous, current, NOW)).toBe(true);
  });

  it('skips when nothing changed and the record is fresh', () => {
    const previous = { at: NOW - 10, ...heartbeat() };

    expect(shouldRefreshHeartbeat(previous, heartbeat(), NOW)).toBe(false);
  });

  it('refreshes once the interval has elapsed', () => {
    const previous = { at: NOW - HEARTBEAT_INTERVAL_SECONDS, ...heartbeat() };

    expect(shouldRefreshHeartbeat(previous, heartbeat(), NOW)).toBe(true);
  });

  it('treats a corrupt record as missing', () => {
    expect(shouldRefreshHeartbeat({ at: 'nonsense' }, heartbeat(), NOW)).toBe(true);
  });
});

describe('enqueueCommand', () => {
  it('rejects an action outside the whitelist without writing', async () => {
    const e = env();

    const result = await enqueueCommand('rm-rf', e, NOW);

    expect(result.success).toBe(false);
    expect(await getFallbackView(e)).toMatchObject({ command: null });
  });

  it('stores the command with a TTL covering two poll cycles', async () => {
    const e = env();

    const result = await enqueueCommand('stop', e, NOW);

    expect(result.success).toBe(true);
    const view = await getFallbackView(e);
    expect(view.command).toMatchObject({ action: 'stop' });
    expect(view.command!.id).toEqual(expect.any(String));
    expect((e.KV as unknown as FakeKV).store.get('fallback:command')?.ttl).toBe(
      COMMAND_TTL_SECONDS,
    );
  });

  it('replaces a pending command and clears the previous result', async () => {
    const e = env();
    await enqueueCommand('stop', e, NOW);
    await recordResult({ id: 'old', action: 'start', ok: true, message: 'ok' }, e, NOW);

    await enqueueCommand('restart', e, NOW);

    const view = await getFallbackView(e);
    expect(view.command).toMatchObject({ action: 'restart' });
    expect(view.result).toBeNull();
  });
});

describe('pollCommand', () => {
  it('returns null when the slot is empty', async () => {
    const e = env();

    expect(await pollCommand(heartbeat(), e, NOW)).toMatchObject({ command: null });
  });

  it('consumes the command so it only runs once', async () => {
    const e = env();
    await enqueueCommand('start', e, NOW);

    const first = await pollCommand(heartbeat(), e, NOW);
    const second = await pollCommand(heartbeat(), e, NOW);

    expect(first.command).toMatchObject({ action: 'start' });
    expect(second.command).toBeNull();
  });

  it('reports the command TTL so the Pi can sanity-check itself', async () => {
    const e = env();

    const result = await pollCommand(heartbeat(), e, NOW);

    expect(result.command_ttl_seconds).toBe(COMMAND_TTL_SECONDS);
  });

  it('records the heartbeat alongside the poll', async () => {
    const e = env();

    await pollCommand(heartbeat({ tunnel: 'failed', pid: '999' }), e, NOW);

    const view = await getFallbackView(e);
    expect(view.heartbeat).toMatchObject({
      at: NOW,
      detector: 'active',
      tunnel: 'failed',
      pid: '999',
    });
  });

  it('does not rewrite an unchanged, fresh heartbeat', async () => {
    const e = env();
    await pollCommand(heartbeat(), e, NOW);
    const kv = e.KV as unknown as FakeKV;
    kv.store.get('fallback:heartbeat')!.value = JSON.stringify({
      at: NOW - 60,
      ...heartbeat(),
    });

    await pollCommand(heartbeat(), e, NOW);

    const view = await getFallbackView(e);
    expect(view.heartbeat!.at).toBe(NOW - 60);
  });

  it('refreshes the heartbeat when it consumed a command', async () => {
    const e = env();
    await pollCommand(heartbeat(), e, NOW);
    const kv = e.KV as unknown as FakeKV;
    kv.store.get('fallback:heartbeat')!.value = JSON.stringify({
      at: NOW - 60,
      ...heartbeat(),
    });
    await enqueueCommand('stop', e, NOW);

    await pollCommand(heartbeat(), e, NOW);

    const view = await getFallbackView(e);
    expect(view.heartbeat!.at).toBe(NOW);
  });

  it('ignores a heartbeat that is missing fields', async () => {
    const e = env();

    const result = await pollCommand({ detector: 'active' }, e, NOW);

    expect(result.command).toBeNull();
    const view = await getFallbackView(e);
    expect(view.heartbeat!.tunnel).toBe('unknown');
  });
});

describe('recordResult', () => {
  it('stores the result for the dashboard to read', async () => {
    const e = env();

    await recordResult(
      { id: 'abc', action: 'restart-tunnel', ok: false, message: '未授权' },
      e,
      NOW,
    );

    const view = await getFallbackView(e);
    expect(view.result).toEqual({
      id: 'abc',
      action: 'restart-tunnel',
      ok: false,
      message: '未授权',
      finished_at: NOW,
    });
  });

  it('rejects a body that is not an object', async () => {
    const e = env();

    const result = await recordResult('nope' as unknown as object, e, NOW);

    expect(result.success).toBe(false);
  });
});
