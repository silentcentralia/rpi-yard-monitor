import { Hono } from 'hono';
import { constantTimeCompare, isValidDetectionImageKey } from '../../shared/src/index';
import { sendPhotoByUpload, formatMessage } from './telegram';

interface Env {
  BUCKET: R2Bucket;
  PUSH_API_KEY: string;
  TELEGRAM_BOT_TOKEN: string;
  TELEGRAM_CHAT_ID: string;
}

interface PushRequest {
  target: 'cat' | 'person';
  confidence: number;
  image_key: string;
  timestamp: string;
}

const app = new Hono<{ Bindings: Env }>();

/**
 * 验证 API Key
 */
function validateApiKey(authHeader: string | undefined, apiKey: string): boolean {
  if (!authHeader) return false;
  if (!authHeader.startsWith('Bearer ')) return false;
  const token = authHeader.slice(7);
  return constantTimeCompare(token, apiKey);
}

/**
 * 推送接口
 */
app.post('/api/push', async (c) => {
  // 验证 API Key
  const authHeader = c.req.header('Authorization');
  if (!validateApiKey(authHeader, c.env.PUSH_API_KEY)) {
    return c.json({ success: false, error: 'Unauthorized' }, 401);
  }

  // 解析请求体
  const body = await c.req.json<Partial<PushRequest>>().catch(() => null);

  // 验证必要字段（置信度可能为 0，不能用真值判断）
  if (
    !body ||
    !body.target ||
    !body.image_key ||
    !body.timestamp ||
    typeof body.confidence !== 'number'
  ) {
    return c.json({ success: false, error: 'Missing required fields' }, 400);
  }

  // 验证 target 类型
  if (body.target !== 'cat' && body.target !== 'person') {
    return c.json({ success: false, error: 'Invalid target type' }, 400);
  }

  // 验证 image_key 格式（防止路径遍历）
  if (!isValidDetectionImageKey(body.image_key)) {
    return c.json({ success: false, error: 'Invalid image key format' }, 400);
  }

  // 从 R2 获取图像
  const imageObject = await c.env.BUCKET.get(body.image_key);
  if (!imageObject) {
    return c.json({ success: false, error: 'Image not found' }, 404);
  }

  // 获取图像 buffer
  const imageBuffer = await imageObject.arrayBuffer();

  // 格式化消息
  const caption = formatMessage(body.target, body.confidence, body.timestamp);

  // 使用 multipart/form-data 上传图片
  const result = await sendPhotoByUpload(imageBuffer, caption, c.env);

  if (result.success) {
    return c.json({ success: true, message_id: result.message_id });
  } else {
    return c.json({ success: false, error: result.error }, 500);
  }
});

/**
 * 健康检查
 */
app.get('/health', (c) => {
  return c.json({ status: 'ok' });
});

export default app;