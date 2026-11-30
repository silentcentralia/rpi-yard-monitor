import { afterEach, describe, expect, it, vi } from 'vitest';
import { getRealtime } from './realtime_proxy';
import type { RealtimeEnv } from './realtime_proxy';

/** R2 的最小内存实现：记录 put 的内容，get 能读回来 */
class FakeBucket {
  store = new Map<string, { body: Uint8Array; contentType?: string }>();

  async put(
    key: string,
    value: Uint8Array | ArrayBuffer,
    options?: { httpMetadata?: { contentType?: string } },
  ) {
    const body = value instanceof Uint8Array ? value : new Uint8Array(value);
    this.store.set(key, {
      body,
      contentType: options?.httpMetadata?.contentType,
    });
  }

  async get(key: string) {
    const hit = this.store.get(key);
    if (!hit) return null;
    return { body: hit.body, httpMetadata: { contentType: hit.contentType } };
  }
}

function makeEnv(over: Partial<RealtimeEnv> = {}) {
  const bucket = new FakeBucket();
  return {
    env: {
      BUCKET: bucket as unknown as R2Bucket,
      CONTROL_TUNNEL_URL: 'https://tunnel.example.com',
      CONTROL_API_KEY: 'secret',
      ...over,
    },
    bucket,
  };
}

/** 造一个指向隧道路径的 fetch 替身，返回固定状态码和 body */
function stubFetch(status: number, body = ''): ReturnType<typeof vi.fn> {
  const stub = vi.fn(async () => new Response(body, { status }));
  vi.stubGlobal('fetch', stub);
  return stub;
}

describe('getRealtime 隧道现拉', () => {
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it('隧道拉取成功时返回帧，并镜像一份到 R2 兜底', async () => {
    stubFetch(200, 'fresh-jpeg');
    const { env, bucket } = makeEnv();

    const res = await getRealtime('latest.jpg', env);

    expect(res.status).toBe(200);
    expect(res.headers.get('Content-Type')).toBe('image/jpeg');
    expect(await res.text()).toBe('fresh-jpeg');
    // 镜像：R2 里存下了刚拉到的那张，Content-Type 也一并写了
    expect(bucket.store.get('latest.jpg')?.contentType).toBe('image/jpeg');
  });

  it('元数据走同一个镜像逻辑，对应 latest.json', async () => {
    stubFetch(200, '{"width": 1640}');
    const { env, bucket } = makeEnv();

    const res = await getRealtime('latest.json', env);

    expect(res.status).toBe(200);
    expect(await res.text()).toBe('{"width": 1640}');
    expect(bucket.store.get('latest.json')?.contentType).toBe('application/json');
  });

  it('隧道拉不到时退回 R2 里最后一张真正看过的图', async () => {
    stubFetch(502, 'tunnel down');
    const { env, bucket } = makeEnv();
    await bucket.put('latest.jpg', new TextEncoder().encode('old-mirror'));

    const res = await getRealtime('latest.jpg', env);

    expect(res.status).toBe(200);
    expect(await res.text()).toBe('old-mirror');
  });

  it('fetch 抛异常（隧道挂起/超时）时同样退回 R2 兜底', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(async () => {
        throw new Error('aborted');
      }),
    );
    const { env, bucket } = makeEnv();
    await bucket.put('latest.jpg', new TextEncoder().encode('mirror'));

    const res = await getRealtime('latest.jpg', env);

    expect(res.status).toBe(200);
    expect(await res.text()).toBe('mirror');
  });

  it('隧道拉不到且 R2 无兜底时返回 404（面板显示「实时图不可用」）', async () => {
    stubFetch(502, 'tunnel down');
    const { env } = makeEnv();

    const res = await getRealtime('latest.jpg', env);

    expect(res.status).toBe(404);
  });
});
