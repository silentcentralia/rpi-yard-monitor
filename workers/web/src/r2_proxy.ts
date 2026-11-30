/**
 * R2 图像代理
 */

interface Env {
  BUCKET: R2Bucket;
}

/**
 * 获取图像
 */
export async function getImage(key: string, env: Env): Promise<Response> {
  const object = await env.BUCKET.get(key);
  if (!object) {
    return new Response('Not Found', { status: 404 });
  }

  const headers = new Headers();
  headers.set('Content-Type', object.httpMetadata?.contentType || 'image/jpeg');
  headers.set('Cache-Control', 'max-age=60');

  return new Response(object.body, { headers });
}

/**
 * 获取元数据 JSON
 */
export async function getMetadata(key: string, env: Env): Promise<Response> {
  const object = await env.BUCKET.get(key);
  if (!object) {
    return new Response('Not Found', { status: 404 });
  }

  const text = await object.text();
  return new Response(text, {
    headers: { 'Content-Type': 'application/json' },
  });
}

/**
 * 列出检测图像
 */
export async function listDetections(
  date: string,
  env: Env
): Promise<{ key: string; type: 'image' | 'metadata' }[]> {
  const prefix = `detections/${date}/`;

  const items: { key: string; type: 'image' | 'metadata' }[] = [];
  let cursor: string | undefined;

  // R2 单次 list 最多返回 1000 个对象，必须分页取完，否则当天的记录会被截断
  do {
    const listed = await env.BUCKET.list(cursor ? { prefix, cursor } : { prefix });

    for (const object of listed.objects) {
      if (object.key.endsWith('.jpg')) {
        items.push({ key: object.key, type: 'image' });
      } else if (object.key.endsWith('.json')) {
        items.push({ key: object.key, type: 'metadata' });
      }
    }

    cursor = listed.truncated ? listed.cursor : undefined;
  } while (cursor);

  // 按时间排序
  items.sort((a, b) => b.key.localeCompare(a.key));

  return items;
}

/**
 * 列出有检测记录的日期
 */
export async function listDates(env: Env): Promise<string[]> {
  const dates: string[] = [];
  let cursor: string | undefined;

  do {
    const options = { prefix: 'detections/', delimiter: '/', ...(cursor ? { cursor } : {}) };
    const listed = await env.BUCKET.list(options);

    for (const folder of listed.delimitedPrefixes || []) {
      // folder 格式: detections/2024-04-03/
      const match = folder.match(/detections\/(\d{4}-\d{2}-\d{2})\/$/);
      if (match) {
        dates.push(match[1]);
      }
    }

    cursor = listed.truncated ? listed.cursor : undefined;
  } while (cursor);

  // 按日期倒序
  dates.sort((a, b) => b.localeCompare(a));

  return dates;
}