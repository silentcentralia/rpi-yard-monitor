/**
 * 共享工具函数模块
 */

/**
 * 图像 key 验证正则模式
 */
export const IMAGE_KEY_PATTERNS = {
  /** 检测图像 (jpg 或 json) */
  detection: /^detections\/\d{4}-\d{2}-\d{2}\/\d{2}-\d{2}-\d{2}_[a-z]+\.(jpg|json)$/,
  /** 检测图像 (仅 jpg) */
  detectionImage: /^detections\/\d{4}-\d{2}-\d{2}\/\d{2}-\d{2}-\d{2}_[a-z]+\.jpg$/,
  /** 实时图像，以及跟着它一起传的拍摄参数摘要 */
  realtime: /^latest\.(jpg|json)$/,
} as const;

/**
 * 常量时间字符串比较（防止时序攻击）
 *
 * 任一侧不是非空字符串时一律判为不匹配。Worker 的 secret 没配置时
 * `c.env.XXX` 在运行时是 undefined（类型却写着 string），直接读 `.length`
 * 会抛 TypeError，把本该是 401 的鉴权失败变成 500。空串同样判为不匹配：
 * 否则两侧都为空（密码和 WEB_PASSWORD 都没设）反而会"比较成功"。
 *
 * @param a - 第一个字符串
 * @param b - 第二个字符串
 * @returns 如果字符串相等返回 true
 */
export function constantTimeCompare(
  a: string | null | undefined,
  b: string | null | undefined
): boolean {
  if (typeof a !== 'string' || typeof b !== 'string') return false;
  if (a.length === 0 || b.length === 0) return false;
  if (a.length !== b.length) return false;
  let result = 0;
  for (let i = 0; i < a.length; i++) {
    result |= a.charCodeAt(i) ^ b.charCodeAt(i);
  }
  return result === 0;
}

/**
 * 验证图像 key 格式是否有效
 *
 * @param key - 图像 key
 * @returns 是否有效
 */
export function isValidImageKey(key: string): boolean {
  return IMAGE_KEY_PATTERNS.realtime.test(key) ||
         IMAGE_KEY_PATTERNS.detection.test(key);
}

/**
 * 验证检测图像 key 格式是否有效（仅 jpg）
 *
 * @param key - 检测图像 key
 * @returns 是否有效
 */
export function isValidDetectionImageKey(key: string): boolean {
  return IMAGE_KEY_PATTERNS.detectionImage.test(key);
}