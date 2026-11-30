import jwt from 'jwt-simple';
import { constantTimeCompare } from '../../shared/src/index';

/**
 * 认证相关功能
 */

interface Env {
  JWT_SECRET: string;
  WEB_PASSWORD: string;
  KV: KVNamespace;
}

interface TokenPayload {
  exp: number;
  iat: number;
}

const TOKEN_EXPIRY = 24 * 60 * 60; // 24小时
const MAX_LOGIN_ATTEMPTS = 5;
const LOCKOUT_DURATION = 15 * 60; // 15分钟

/**
 * 验证密码并生成 Token
 */
export async function login(
  password: string,
  ip: string,
  env: Env
): Promise<{ success: boolean; token?: string; error?: string }> {
  // 检查是否被锁定
  const lockoutKey = `lockout:${ip}`;
  const lockoutUntil = await env.KV.get(lockoutKey);
  if (lockoutUntil && Date.now() / 1000 < parseInt(lockoutUntil)) {
    return { success: false, error: '账号已被锁定，请稍后再试' };
  }

  // 锁定已过期，清除记录
  if (lockoutUntil) {
    await env.KV.delete(lockoutKey);
    await env.KV.delete(`attempts:${ip}`);
  }

  // 使用常量时间比较验证密码
  const passwordValid = constantTimeCompare(password, env.WEB_PASSWORD);

  if (!passwordValid) {
    // 记录失败次数
    const attemptsKey = `attempts:${ip}`;
    const attempts = parseInt(await env.KV.get(attemptsKey) || '0') + 1;
    await env.KV.put(attemptsKey, attempts.toString(), { expirationTtl: LOCKOUT_DURATION });

    // 达到最大次数，锁定
    if (attempts >= MAX_LOGIN_ATTEMPTS) {
      const lockoutTime = Math.floor(Date.now() / 1000) + LOCKOUT_DURATION;
      await env.KV.put(lockoutKey, lockoutTime.toString(), { expirationTtl: LOCKOUT_DURATION });
      return { success: false, error: '密码错误次数过多，已锁定15分钟' };
    }

    return { success: false, error: '密码错误' };
  }

  // 登录成功，清除失败记录
  await env.KV.delete(`attempts:${ip}`);

  // 生成 Token
  const now = Math.floor(Date.now() / 1000);
  const payload: TokenPayload = {
    iat: now,
    exp: now + TOKEN_EXPIRY,
  };
  const token = jwt.encode(payload, env.JWT_SECRET);

  return { success: true, token };
}

/**
 * 验证 Token
 */
export function verifyToken(token: string, env: Env): boolean {
  try {
    const payload = jwt.decode(token, env.JWT_SECRET) as TokenPayload;
    const now = Math.floor(Date.now() / 1000);
    return payload.exp > now;
  } catch {
    return false;
  }
}

/**
 * 从请求中提取 Token
 */
export function getTokenFromRequest(request: Request): string | null {
  const cookie = request.headers.get('Cookie');
  if (cookie) {
    const match = cookie.match(/token=([^;]+)/);
    if (match) return match[1];
  }

  const auth = request.headers.get('Authorization');
  if (auth && auth.startsWith('Bearer ')) {
    return auth.slice(7);
  }

  return null;
}

/**
 * 检查请求是否已认证
 */
export function isAuthenticated(request: Request, env: Env): boolean {
  const token = getTokenFromRequest(request);
  if (!token) return false;
  return verifyToken(token, env);
}