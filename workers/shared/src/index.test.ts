import { describe, expect, it } from 'vitest';
import { constantTimeCompare, isValidImageKey } from './index';

/**
 * Worker 的 secret 没配置时 `c.env.XXX` 在运行时是 undefined，而 TS 类型写的是
 * string。此前比较函数会去读 undefined.length 抛 TypeError，把本该是 401 的
 * 鉴权失败变成 500。
 */
const unset = undefined as unknown as string;

describe('constantTimeCompare', () => {
  it('matches identical strings', () => {
    expect(constantTimeCompare('abc123', 'abc123')).toBe(true);
  });

  it('rejects a different string of the same length', () => {
    expect(constantTimeCompare('abc123', 'abc124')).toBe(false);
  });

  it('rejects a string of a different length', () => {
    expect(constantTimeCompare('abc', 'abcdef')).toBe(false);
  });

  it('rejects an unset secret instead of throwing', () => {
    expect(() => constantTimeCompare('token', unset)).not.toThrow();
    expect(constantTimeCompare('token', unset)).toBe(false);
  });

  it('rejects an unset candidate', () => {
    expect(constantTimeCompare(unset, 'secret')).toBe(false);
  });

  it('rejects an empty secret', () => {
    expect(constantTimeCompare('token', '')).toBe(false);
  });

  it('rejects when both sides are empty', () => {
    expect(constantTimeCompare('', '')).toBe(false);
  });
});

/**
 * 图像 key 是树莓派和 Worker 之间的契约：树莓派按 `detections/{日期}/{时间}_{目标}.jpg`
 * 拼，Worker 拿这个正则校验后再去 R2 取。两边对不上就是 400，面板上什么都看不到。
 * 手动保存的目标名是 manual，是后加的一档，单独钉住。
 */
describe('isValidImageKey', () => {
  it('accepts a detection image key', () => {
    expect(isValidImageKey('detections/2026-09-13/12-34-56_cat.jpg')).toBe(true);
    expect(isValidImageKey('detections/2026-09-13/12-34-56_person.json')).toBe(true);
  });

  it('accepts a manually saved frame', () => {
    expect(isValidImageKey('detections/2026-09-13/12-34-56_manual.jpg')).toBe(true);
    expect(isValidImageKey('detections/2026-09-13/12-34-56_manual.json')).toBe(true);
  });

  it('accepts the realtime image', () => {
    expect(isValidImageKey('latest.jpg')).toBe(true);
  });

  it('accepts the realtime camera summary', () => {
    expect(isValidImageKey('latest.json')).toBe(true);
  });

  it('rejects realtime keys that are neither the image nor its summary', () => {
    expect(isValidImageKey('latest.png')).toBe(false);
    expect(isValidImageKey('latest')).toBe(false);
    expect(isValidImageKey('latest.jpg.json')).toBe(false);
  });

  it('rejects keys that could reach outside the detections prefix', () => {
    expect(isValidImageKey('detections/2026-09-13/../../secret.jpg')).toBe(false);
    expect(isValidImageKey('other/2026-09-13/12-34-56_cat.jpg')).toBe(false);
  });
});
