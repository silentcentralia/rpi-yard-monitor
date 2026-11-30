interface Env {
  CONTROL_API_KEY: string;
  CONTROL_TUNNEL_URL: string;
}

interface ProcessStatus {
  active: boolean;
  pid?: string;
  uptime?: string;
  state?: string;
}

interface ControlResult {
  success: boolean;
  message?: string;
  error?: string;
}

interface ConfigSettings {
  cat_confidence: number;
  person_confidence: number;
  motion_threshold: number;
  cooldown_seconds: number;
  upload_interval: number;
  web_refresh_interval: number;
  /** 检测类别开关。老版本树莓派不返回这两个字段，面板据此决定收起开关组 */
  cat_enabled: boolean;
  person_enabled: boolean;
}

interface SystemMetrics {
  cpu_percent?: number | null;
  mem_percent?: number | null;
  mem_used_mb?: number | null;
  mem_total_mb?: number | null;
  disk_percent?: number | null;
  disk_used_gb?: number | null;
  disk_total_gb?: number | null;
  temp_c?: number | null;
  uptime_seconds?: number | null;
  load_1m?: number | null;
}

/**
 * 从失败响应里提取原因。
 *
 * 隧道没有连接器时 Cloudflare 返回的是 530 的 HTML 错误页，直接 response.json()
 * 会抛错，被 catch 吞成统一的 "Network error"，真实原因全部丢失。
 */
async function describeFailure(response: Response): Promise<string> {
  const text = await response.text();
  let message = '';
  try {
    const data = JSON.parse(text) as { error?: string; errors?: string[] };
    message = data.errors?.length ? data.errors.join('，') : (data.error || '');
  } catch {
    // 不是 JSON（例如 Cloudflare 的错误页），退回到下面的状态码判断
  }
  if (message) return message;
  if (response.status === 530 || response.status === 502 || response.status === 504) {
    return `控制服务不可达（隧道未连接，HTTP ${response.status}）`;
  }
  if (response.status === 401 || response.status === 403) {
    return '控制服务鉴权失败，请检查 CONTROL_API_KEY';
  }
  return `控制服务返回 HTTP ${response.status}`;
}

/**
 * 获取检测进程状态
 */
export async function getProcessStatus(env: Env): Promise<ProcessStatus> {
  try {
    const response = await fetch(`${env.CONTROL_TUNNEL_URL}/api/status`, {
      method: 'GET',
      headers: {
        'Authorization': `Bearer ${env.CONTROL_API_KEY}`,
      },
    });

    if (!response.ok) {
      return { active: false, state: `error:${response.status}` };
    }

    const data = await response.json() as ProcessStatus;
    return data;
  } catch (error) {
    return { active: false, state: `error:network` };
  }
}

/**
 * 控制检测进程
 */
export async function controlProcess(
  action: 'start' | 'stop' | 'restart',
  env: Env
): Promise<ControlResult> {
  try {
    const response = await fetch(`${env.CONTROL_TUNNEL_URL}/api/${action}`, {
      method: 'POST',
      headers: {
        'Authorization': `Bearer ${env.CONTROL_API_KEY}`,
        'Content-Type': 'application/json',
      },
    });

    if (!response.ok) {
      return { success: false, error: await describeFailure(response) };
    }

    const data = await response.json() as ControlResult;
    return data;
  } catch (error) {
    return { success: false, error: 'Network error' };
  }
}

/**
 * 请求树莓派保存当前画面
 *
 * 返回成功只代表信号送到了检测进程：存图和上传是异步的，结果不经过控制服务，
 * 面板靠刷新记录来确认。
 */
export async function manualSave(env: Env): Promise<ControlResult> {
  try {
    const response = await fetch(`${env.CONTROL_TUNNEL_URL}/api/manual-save`, {
      method: 'POST',
      headers: {
        'Authorization': `Bearer ${env.CONTROL_API_KEY}`,
      },
    });

    if (!response.ok) {
      return { success: false, error: await describeFailure(response) };
    }

    return await response.json() as ControlResult;
  } catch (error) {
    return { success: false, error: 'Network error' };
  }
}

/**
 * 获取树莓派系统监控指标（当前值，不保存历史）
 *
 * 只在面板请求时现读现转，Worker 侧不缓存、不预取。隧道断着时返回错误信息。
 */
export async function getSystemMetrics(env: Env): Promise<SystemMetrics | { error: string }> {
  try {
    const response = await fetch(`${env.CONTROL_TUNNEL_URL}/api/system`, {
      method: 'GET',
      headers: {
        'Authorization': `Bearer ${env.CONTROL_API_KEY}`,
      },
    });

    if (!response.ok) {
      return { error: await describeFailure(response) };
    }

    return await response.json() as SystemMetrics;
  } catch (error) {
    return { error: 'Network error' };
  }
}

/**
 * 获取当前配置
 */
export async function getConfig(env: Env): Promise<ConfigSettings | { error: string }> {
  try {
    const response = await fetch(`${env.CONTROL_TUNNEL_URL}/api/config`, {
      method: 'GET',
      headers: {
        'Authorization': `Bearer ${env.CONTROL_API_KEY}`,
      },
    });

    if (!response.ok) {
      return { error: await describeFailure(response) };
    }

    return await response.json() as ConfigSettings;
  } catch (error) {
    return { error: 'Network error' };
  }
}

/**
 * 更新配置
 */
export async function updateConfig(
  updates: Partial<ConfigSettings>,
  env: Env
): Promise<ControlResult> {
  try {
    const response = await fetch(`${env.CONTROL_TUNNEL_URL}/api/config`, {
      method: 'POST',
      headers: {
        'Authorization': `Bearer ${env.CONTROL_API_KEY}`,
        'Content-Type': 'application/json',
      },
      body: JSON.stringify(updates),
    });

    if (!response.ok) {
      return { success: false, error: await describeFailure(response) };
    }

    return await response.json() as ControlResult;
  } catch (error) {
    return { success: false, error: 'Network error' };
  }
}