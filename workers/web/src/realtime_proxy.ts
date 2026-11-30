/**
 * 实时图按需拉取代理
 *
 * 树莓派不再定时往 R2 上传实时图（不开网页时零实时图流量）。面板打开时，
 * 这里经 Cloudflare Tunnel 从树莓派控制服务现拉最新帧，拉到后镜像一份到
 * R2 作兜底；隧道拉不到时退回 R2 里最后一张真正看过的图。也就是说：
 * R2 里的 latest.* 只会在真的有人看的时候更新。
 */
/** 经隧道拉帧的超时（毫秒）。隧道断开时通常很快 5xx，这个兜住「连接挂起」 */
const TUNNEL_TIMEOUT_MS = 3000;

const LATEST_IMAGE_KEY = 'latest.jpg';
const LATEST_META_KEY = 'latest.json';

/** 拉实时图需要用到的最小环境 */
export interface RealtimeEnv {
  BUCKET: R2Bucket;
  CONTROL_TUNNEL_URL: string;
  CONTROL_API_KEY: string;
}

/**
 * 处理 /image/latest.jpg 与 /image/latest.json
 *
 * 成功从树莓派拉到就返回给面板，同时镜像到 R2；隧道断开或树莓派侧已停写
 * （控制服务返回 404）时退回 R2 兜底——都没有就是 404，面板会显示
 * 「实时图不可用」。
 *
 * @param key latest.jpg 或 latest.json
 * @param env Worker 环境
 * @returns 图像/摘要的响应
 */
export async function getRealtime(
  key: 'latest.jpg' | 'latest.json',
  env: RealtimeEnv,
): Promise<Response> {
  const isImage = key === LATEST_IMAGE_KEY;
  const tunnelPath = isImage ? '/api/frame' : '/api/frame-meta';
  const r2Key = isImage ? LATEST_IMAGE_KEY : LATEST_META_KEY;
  const contentType = isImage ? 'image/jpeg' : 'application/json';

  const fresh = await fetchFromPi(tunnelPath, env);
  if (fresh) {
    // 拉到就镜像到 R2 兜底：下次隧道断着时面板还能看到这张（真正看过的）图
    await env.BUCKET.put(r2Key, fresh, {
      httpMetadata: { contentType },
    });
    // 实时帧是现拉的，禁止一切缓存
    return new Response(fresh, {
      headers: { 'Content-Type': contentType, 'Cache-Control': 'no-store' },
    });
  }

  // 隧道拉不到 → R2 兜底。还没有兜底（从来没打开过页面）就是真的看不到
  const object = await env.BUCKET.get(r2Key);
  if (!object) {
    return new Response('Not Found', { status: 404 });
  }
  const headers = new Headers();
  headers.set('Content-Type', object.httpMetadata?.contentType || contentType);
  headers.set('Cache-Control', 'max-age=60');
  return new Response(object.body, { headers });
}

/**
 * 经隧道从树莓派现拉实时帧
 *
 * 隧道断开时 cloudflared 主机名通常很快返回 5xx，这里另加超时兜住「连接
 * 挂起」的情况。拉不到返回 null，调用方负责降级到 R2。
 */
async function fetchFromPi(
  path: string,
  env: RealtimeEnv,
): Promise<ArrayBuffer | null> {
  if (!env.CONTROL_TUNNEL_URL) return null;
  try {
    const response = await fetch(`${env.CONTROL_TUNNEL_URL}${path}`, {
      headers: { Authorization: `Bearer ${env.CONTROL_API_KEY}` },
      signal: AbortSignal.timeout(TUNNEL_TIMEOUT_MS),
    });
    if (!response.ok) return null;
    return await response.arrayBuffer();
  } catch {
    return null;
  }
}
