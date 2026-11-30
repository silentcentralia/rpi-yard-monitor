/**
 * Telegram Bot API 调用
 */

interface TelegramEnv {
  TELEGRAM_BOT_TOKEN: string;
  TELEGRAM_CHAT_ID: string;
}

interface TelegramResponse {
  ok: boolean;
  result?: { message_id: number };
  description?: string;
}

/** Telegram API 调用超时（毫秒） */
const TELEGRAM_TIMEOUT_MS = 15000;

/**
 * 发送图片消息（使用 multipart/form-data 上传）
 */
export async function sendPhotoByUpload(
  imageBuffer: ArrayBuffer,
  caption: string,
  env: TelegramEnv
): Promise<{ success: boolean; message_id?: number; error?: string }> {
  const apiUrl = `https://api.telegram.org/bot${env.TELEGRAM_BOT_TOKEN}/sendPhoto`;

  try {
    // 创建 FormData 格式的 multipart body
    const formData = new FormData();
    formData.append('chat_id', env.TELEGRAM_CHAT_ID);
    formData.append('photo', new Blob([imageBuffer], { type: 'image/jpeg' }), 'detection.jpg');
    formData.append('caption', caption);
    formData.append('parse_mode', 'HTML');

    const response = await fetch(apiUrl, {
      method: 'POST',
      body: formData,
      signal: AbortSignal.timeout(TELEGRAM_TIMEOUT_MS),
    });

    const result = await response.json() as TelegramResponse;

    if (result.ok) {
      return { success: true, message_id: result.result?.message_id };
    } else {
      return { success: false, error: result.description || 'Telegram API error' };
    }
  } catch (error) {
    return { success: false, error: String(error) };
  }
}

/**
 * 格式化推送消息
 */
export function formatMessage(
  target: string,
  confidence: number,
  timestamp: string
): string {
  const icon = target === 'cat' ? '🐱' : '👤';
  const targetName = target === 'cat' ? '猫' : '人';
  const time = new Date(timestamp).toLocaleString('zh-CN', {
    timeZone: 'Asia/Shanghai',
  });

  return `${icon} 检测到${targetName}\n时间：${time}\n置信度：${(confidence * 100).toFixed(0)}%`;
}
