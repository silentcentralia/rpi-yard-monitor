import { Hono } from 'hono';
import { cors } from 'hono/cors';
import { constantTimeCompare, isValidImageKey } from '../../shared/src/index';
import { login, isAuthenticated } from './auth';
import { getImage, getMetadata, listDetections, listDates } from './r2_proxy';
import { getProcessStatus, controlProcess, getConfig, updateConfig, manualSave, getSystemMetrics } from './control_proxy';
import { getRealtime } from './realtime_proxy';
import {
  enqueueCommand,
  getFallbackView,
  pollCommand,
  recordResult,
} from './fallback';

interface Env {
  BUCKET: R2Bucket;
  KV: KVNamespace;
  JWT_SECRET: string;
  WEB_PASSWORD: string;
  CONTROL_API_KEY: string;
  CONTROL_TUNNEL_URL: string;
}

const app = new Hono<{ Bindings: Env }>();

// CORS 配置 - 仅允许同源请求
app.use('/*', cors({
  origin: [],
  allowMethods: ['GET', 'POST'],
  allowHeaders: ['Content-Type', 'Authorization'],
}));

// 认证中间件
const authMiddleware = async (c: any, next: any) => {
  if (!isAuthenticated(c.req.raw, c.env)) {
    return c.json({ error: 'Unauthorized' }, 401);
  }
  await next();
};

/**
 * 树莓派侧接口的认证
 *
 * 用与控制服务共用的 CONTROL_API_KEY，而不是面板的 JWT：
 * 这条通道必须在隧道断开、登录态无关的情况下也能用。
 */
const agentMiddleware = async (c: any, next: any) => {
  const header = c.req.header('Authorization') || '';
  const token = header.startsWith('Bearer ') ? header.slice(7) : '';

  if (!c.env.CONTROL_API_KEY || !token) {
    return c.json({ error: 'Unauthorized' }, 401);
  }
  if (!constantTimeCompare(token, c.env.CONTROL_API_KEY)) {
    return c.json({ error: 'Unauthorized' }, 401);
  }

  await next();
};

// 对需要认证的路由应用中间件
app.use('/api/dates', authMiddleware);
app.use('/api/detections/*', authMiddleware);
app.use('/image/*', authMiddleware);
app.use('/api/status', authMiddleware);
app.use('/api/system', authMiddleware);
app.use('/api/control/*', authMiddleware);
app.use('/api/manual-save', authMiddleware);
app.use('/api/settings', authMiddleware);
app.use('/api/fallback/view', authMiddleware);
app.use('/api/fallback/command', authMiddleware);
app.use('/api/fallback/poll', agentMiddleware);
app.use('/api/fallback/result', agentMiddleware);

// 登录页面 HTML - 日本极简风格
const LOGIN_PAGE_HTML = `<!DOCTYPE html>
<html lang="zh-CN">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <title>猫检测系统</title>
  <style>
    * { box-sizing: border-box; margin: 0; padding: 0; }
    :root {
      --bg: #FFFFFF;
      --border: #E0E0E0;
      --text: #1A1A1A;
      --text-secondary: #666666;
      --accent: #1A1A1A;
    }
    body {
      font-family: -apple-system, BlinkMacSystemFont, 'Hiragino Sans', sans-serif;
      background: var(--bg);
      min-height: 100vh;
      display: flex;
      justify-content: center;
      align-items: center;
    }
    .login-box {
      width: 100%;
      max-width: 320px;
      padding: 48px 32px;
      border: 1px solid var(--border);
    }
    .title {
      font-size: 14px;
      color: var(--text);
      margin-bottom: 32px;
      letter-spacing: 0.02em;
    }
    .form-group { margin-bottom: 24px; }
    label {
      display: block;
      font-size: 12px;
      color: var(--text-secondary);
      margin-bottom: 8px;
    }
    input[type="password"] {
      width: 100%;
      padding: 12px 0;
      border: none;
      border-bottom: 1px solid var(--border);
      font-size: 16px;
      background: transparent;
      transition: border-color 0.2s;
    }
    input[type="password"]:focus {
      outline: none;
      border-bottom-color: var(--text);
    }
    button {
      width: 100%;
      padding: 14px;
      background: var(--accent);
      color: #FFFFFF;
      border: none;
      font-size: 13px;
      cursor: pointer;
      transition: background 0.2s;
    }
    button:hover { background: #333333; }
    .error {
      color: #C04A1A;
      font-size: 12px;
      margin-bottom: 24px;
    }
  </style>
</head>
<body>
  <div class="login-box">
    <div class="title">猫检测系统</div>
    <div class="error" id="error"></div>
    <form id="loginForm">
      <div class="form-group">
        <label for="password">密码</label>
        <input type="password" id="password" required>
      </div>
      <button type="submit">登录</button>
    </form>
  </div>
  <script>
    document.getElementById('loginForm').addEventListener('submit', async (e) => {
      e.preventDefault();
      const password = document.getElementById('password').value;
      const errorEl = document.getElementById('error');
      errorEl.textContent = '';
      try {
        const res = await fetch('/api/login', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ password })
        });
        const data = await res.json();
        if (data.success) {
          window.location.href = '/dashboard';
        } else {
          errorEl.textContent = data.error || '登录失败';
        }
      } catch (err) {
        errorEl.textContent = '网络错误';
      }
    });
  </script>
</body>
</html>`;

// Dashboard 页面 HTML - 日本极简风格（原研哉式）
const DASHBOARD_PAGE_HTML = `<!DOCTYPE html>
<html lang="zh-CN">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <title>猫检测系统</title>
  <style>
    * { box-sizing: border-box; margin: 0; padding: 0; }
    :root {
      --bg: #FFFFFF;
      --border: #E0E0E0;
      --text: #1A1A1A;
      --text-secondary: #666666;
      --accent: #1A1A1A;
      --accent-light: #F5F5F5;
    }
    body {
      font-family: -apple-system, BlinkMacSystemFont, 'Hiragino Sans', sans-serif;
      background: var(--bg);
      min-height: 100vh;
      color: var(--text);
      line-height: 1.6;
    }
    .header {
      background: var(--bg);
      border-bottom: 1px solid var(--border);
      padding: 20px 32px;
      display: flex;
      justify-content: space-between;
      align-items: center;
    }
    .header-title {
      font-size: 14px;
      font-weight: 600;
      letter-spacing: 0.02em;
    }
    .header-link {
      color: var(--text-secondary);
      text-decoration: none;
      font-size: 13px;
    }
    .header-link:hover { color: var(--text); }
    .container {
      max-width: 960px;
      margin: 0 auto;
      padding: 32px;
    }
    .section {
      border: 1px solid var(--border);
      padding: 24px;
      margin-bottom: 24px;
    }
    .section-title {
      font-size: 11px;
      color: var(--text-secondary);
      margin-bottom: 20px;
      letter-spacing: 0.05em;
      font-weight: 500;
    }
    /* 状态卡片：颜色只用来区分「运行 / 停止 / 取不到状态」，不做装饰 */
    .status-card {
      display: flex;
      align-items: flex-start;
      gap: 12px;
      padding: 16px 20px;
      border: 1px solid var(--border);
      background: var(--accent-light);
      margin-bottom: 16px;
    }
    .status-dot {
      flex: none;
      width: 9px;
      height: 9px;
      margin-top: 6px;
      border: 1px solid var(--text-secondary);
      border-radius: 50%;
    }
    .status-label {
      font-size: 14px;
      font-weight: 600;
      letter-spacing: 0.02em;
    }
    .status-detail {
      font-size: 12px;
      color: var(--text-secondary);
      margin-top: 2px;
    }
    .status-card[data-tone="running"] .status-dot {
      background: #2E7D32;
      border-color: #2E7D32;
    }
    .status-card[data-tone="stopped"] .status-dot {
      background: transparent;
      border-color: var(--text-secondary);
    }
    .status-card[data-tone="pending"] .status-dot {
      background: var(--border);
      border-color: var(--border);
    }
    .status-card[data-tone="warn"] .status-dot {
      background: #C04A1A;
      border-color: #C04A1A;
    }
    .status-card[data-tone="warn"] .status-label { color: #C04A1A; }
    @media (prefers-reduced-motion: no-preference) {
      .status-card[data-tone="warn"] .status-dot {
        animation: status-pulse 2s ease-in-out infinite;
      }
    }
    @keyframes status-pulse {
      0%, 100% { opacity: 1; }
      50% { opacity: 0.3; }
    }
    /* 按钮统一描边：实心按钮挨着状态文字时会被读成状态，而不是可点的操作 */
    .btn {
      padding: 9px 18px;
      border: 1px solid var(--border);
      background: var(--bg);
      color: var(--text);
      font-size: 12px;
      font-family: inherit;
      letter-spacing: 0.02em;
      cursor: pointer;
      transition: background 0.15s, border-color 0.15s, color 0.15s;
    }
    .btn:hover:not(:disabled) {
      background: var(--accent-light);
      border-color: var(--text-secondary);
    }
    .btn:focus-visible {
      outline: 2px solid var(--text);
      outline-offset: 2px;
    }
    .btn:disabled {
      background: var(--bg);
      border-color: #EFEFEF;
      color: #BDBDBD;
      cursor: not-allowed;
    }
    .btn-primary {
      background: var(--accent);
      border-color: var(--accent);
      color: #FFFFFF;
    }
    .btn-primary:hover:not(:disabled) {
      background: #333333;
      border-color: #333333;
    }
    .btn-primary:disabled {
      background: var(--accent-light);
      border-color: var(--border);
      color: var(--text-secondary);
    }
    .btn-group { display: flex; gap: 8px; flex-wrap: wrap; }
    .btn-small {
      padding: 6px 12px;
      font-size: 11px;
    }
    .control-result {
      margin-top: 16px;
      padding: 12px;
      font-size: 12px;
      border: 1px solid var(--border);
      background: #F5F5F5;
      color: var(--text);
    }
    .control-result.error {
      background: #F5EDE9;
      border-color: #C04A1A;
      color: #C04A1A;
    }
    .control-result.success {
      background: #E8F5E9;
      border-color: #4CAF50;
      color: #2E7D32;
    }
    /* 后备通道心跳：并进状态卡当第二行。隧道断着时它是唯一还在动的信息，
       所以常驻显示，不跟操作项一起收进下拉菜单。 */
    .fallback-line {
      font-size: 12px;
      color: var(--text-secondary);
      line-height: 1.6;
      margin-top: 6px;
    }
    .fallback-tag { margin-right: 6px; }
    .fallback-heartbeat[data-tone="warn"] { color: #C04A1A; }
    /* 后备通道菜单：贴在三个控制按钮右侧，点开才露出五项操作。
       走的是树莓派主动轮询，隧道断着也能下发，所以主按钮禁用时它照样可用。 */
    .fallback-menu {
      position: relative;
      margin-left: auto;
    }
    .fallback-trigger::after {
      content: ' ▾';
      font-size: 10px;
    }
    .fallback-trigger.expanded::after { content: ' ▴'; }
    .fallback-dropdown {
      display: none;
      position: absolute;
      top: calc(100% + 4px);
      right: 0;
      min-width: 160px;
      background: var(--bg);
      border: 1px solid var(--border);
      z-index: 50;
    }
    .fallback-dropdown.active { display: block; }
    .fallback-item {
      display: block;
      width: 100%;
      padding: 10px 16px;
      border: none;
      background: none;
      color: var(--text-secondary);
      font-family: inherit;
      font-size: 12px;
      letter-spacing: 0.02em;
      text-align: left;
      cursor: pointer;
    }
    .fallback-item:hover {
      background: var(--accent-light);
      color: var(--text);
    }
    .fallback-item:focus-visible {
      outline: 2px solid var(--text);
      outline-offset: -2px;
    }
    .realtime-section { text-align: center; }
    .realtime-image {
      max-width: 100%;
      border: 1px solid var(--border);
    }
    /* 暂停时的占位：撑成和实时图一样大，免得停下来的瞬间整页跳一下。
       比例取决于树莓派的 camera.resolution（现在是 1640x1232，即 4:3），
       暂停时会按实时图的自然尺寸再校正一次，所以这里只是首屏兜底。 */
    .realtime-paused {
      display: flex;
      align-items: center;
      justify-content: center;
      max-width: 100%;
      aspect-ratio: 4 / 3;
      border: 1px solid var(--border);
    }
    .realtime-note {
      font-size: 11px;
      color: var(--text-secondary);
      margin-top: 12px;
    }
    /* 实时图的拍摄参数：这张图是在什么快门、增益下拍的。隔着玻璃调参时靠它
       判断自动曝光有没有顶到上限。取不到就整行不显示，不摆占位值。 */
    .camera-info {
      display: flex;
      flex-wrap: wrap;
      justify-content: center;
      gap: 4px 14px;
      font-size: 11px;
      color: var(--text-secondary);
      margin-top: 12px;
      /* 数字逐帧跳动时列宽不晃 */
      font-variant-numeric: tabular-nums;
    }
    .camera-info:empty { display: none; }
    /* 手动保存是作用在摄像头上的动作，跟暂停与否无关——停了轮询摄像头照常在拍，
       所以按钮常驻，不跟实时图一起被暂停态换掉。 */
    .realtime-actions { margin-top: 16px; }
    /* 日期导航：最近三天快捷条 + 「更多记录」开关。展开后月历在按钮下方，
       按钮标签跟着变「收起」。 */
    .date-nav { margin-bottom: 24px; }
    .date-actions {
      display: flex;
      align-items: center;
      flex-wrap: wrap;
      gap: 8px;
    }
    .date-recent {
      display: flex;
      align-items: center;
      flex-wrap: wrap;
      gap: 8px;
    }
    .date-recent-label {
      font-size: 11px;
      color: var(--text-secondary);
      letter-spacing: 0.05em;
    }
    .date-more-btn {
      padding: 6px 14px;
      border: 1px solid var(--border);
      background: var(--bg);
      color: var(--text-secondary);
      font-size: 12px;
      font-family: inherit;
      letter-spacing: 0.02em;
      cursor: pointer;
      transition: border-color 0.15s, color 0.15s, background 0.15s;
    }
    .date-more-btn:hover {
      border-color: var(--text-secondary);
      color: var(--text);
    }
    .date-chip {
      padding: 6px 14px;
      border: 1px solid var(--border);
      font-size: 12px;
      color: var(--text-secondary);
      cursor: pointer;
      transition: border-color 0.15s, color 0.15s;
    }
    .date-chip:hover { border-color: var(--text-secondary); color: var(--text); }
    .date-chip.active { border-color: var(--text); color: var(--text); }
    /* 月历默认收起，点「更多记录」才在按钮下方展开 */
    .calendar { display: none; margin-top: 20px; }
    .calendar.active { display: block; }
    .calendar-head {
      display: flex;
      align-items: center;
      justify-content: space-between;
      max-width: 320px;
      margin-bottom: 12px;
    }
    .calendar-title {
      font-size: 13px;
      font-weight: 600;
      letter-spacing: 0.02em;
    }
    .calendar-dow,
    .calendar-grid {
      display: grid;
      grid-template-columns: repeat(7, 1fr);
      max-width: 320px;
    }
    .calendar-dow span {
      text-align: center;
      padding: 4px 0;
      font-size: 11px;
      color: var(--text-secondary);
    }
    .calendar-day {
      display: flex;
      align-items: center;
      justify-content: center;
      aspect-ratio: 1;
      font-size: 12px;
      color: var(--text-secondary);
      cursor: default;
    }
    /* 有记录的日子描一圈黑框——这是它和「没记录」唯一的区别，得一眼能认出来 */
    .calendar-day.available {
      color: var(--text);
      border: 1px solid var(--text);
      cursor: pointer;
    }
    .calendar-day.available:hover { background: var(--accent-light); }
    /* 选中的那天框加粗，压在黑框上还能分出层次 */
    .calendar-day.selected {
      border: 2px solid var(--text);
      font-weight: 600;
    }
    .calendar-day.other { color: #BDBDBD; }
    .calendar-empty {
      font-size: 12px;
      color: var(--text-secondary);
    }
    /* 设置面板 */
    .settings-toggle {
      padding: 10px 20px;
      border: 1px solid var(--border);
      background: var(--bg);
      color: var(--text-secondary);
      font-size: 12px;
      cursor: pointer;
      transition: background 0.15s;
      width: 100%;
      text-align: left;
    }
    .settings-toggle:hover { background: #F5F5F5; color: var(--text); }
    .settings-toggle::after {
      content: ' ▾';
      float: right;
    }
    .settings-toggle.expanded::after {
      content: ' ▴';
    }
    .settings-panel {
      display: none;
      margin-top: 16px;
    }
    .settings-panel.active { display: block; }
    /* 真实值要等 /api/config 回来才有，读数之前只显示这行，不摆一份像真值的默认值 */
    .settings-note {
      font-size: 12px;
      color: var(--text-secondary);
      padding: 4px 0;
    }
    .settings-note[data-tone="warn"] { color: #C04A1A; }
    .settings-group {
      margin-bottom: 20px;
    }
    .settings-group-title {
      font-size: 11px;
      color: var(--text-secondary);
      margin-bottom: 12px;
      letter-spacing: 0.05em;
    }
    .setting-item {
      display: flex;
      align-items: center;
      gap: 12px;
      margin-bottom: 12px;
    }
    .setting-label {
      font-size: 12px;
      color: var(--text);
      min-width: 100px;
    }
    .setting-slider {
      flex: 1;
      height: 4px;
      background: var(--border);
      border-radius: 2px;
      appearance: none;
      cursor: pointer;
    }
    .setting-slider::-webkit-slider-thumb {
      appearance: none;
      width: 16px;
      height: 16px;
      background: var(--accent);
      border-radius: 50%;
      cursor: pointer;
    }
    .setting-input {
      width: 60px;
      padding: 6px 8px;
      border: 1px solid var(--border);
      font-size: 12px;
      text-align: right;
    }
    .setting-unit {
      font-size: 11px;
      color: var(--text-secondary);
      min-width: 30px;
    }
    /* 类别开关：跟滑杆行共用一套行内布局，勾选框推到右边缘，和数值输入框对齐。
       用 accent-color 让系统勾选框跟着页面的黑白配色走，不用自己画一个。
       （别跟上面的 .settings-toggle 混了，那个是「展开设置」按钮。） */
    .setting-checkbox {
      margin-left: auto;
      width: 16px;
      height: 16px;
      accent-color: var(--accent);
      cursor: pointer;
    }
    .settings-result {
      margin-top: 12px;
    }
    /* 检测网格 */
    .grid {
      display: grid;
      grid-template-columns: repeat(auto-fill, minmax(180px, 1fr));
      gap: 16px;
    }
    .grid-item {
      cursor: pointer;
      border: 1px solid var(--border);
      transition: border-color 0.15s;
    }
    .grid-item:hover { border-color: var(--text-secondary); }
    .grid-item img {
      width: 100%;
      height: 140px;
      object-fit: cover;
      display: block;
    }
    .grid-item-info { padding: 12px; }
    .grid-item-time {
      font-size: 11px;
      color: var(--text-secondary);
    }
    .grid-item-target {
      font-size: 13px;
      margin-top: 4px;
    }
    /* Modal */
    .modal {
      display: none;
      position: fixed;
      inset: 0;
      background: rgba(0,0,0,0.9);
      justify-content: center;
      align-items: center;
      z-index: 100;
    }
    .modal.active { display: flex; }
    .modal-close {
      position: absolute;
      top: 24px;
      right: 24px;
      width: 32px;
      height: 32px;
      background: #FFFFFF;
      color: #000;
      display: flex;
      align-items: center;
      justify-content: center;
      cursor: pointer;
      font-size: 18px;
    }
    .modal-content {
      max-width: 90vw;
      max-height: 85vh;
      background: #FFFFFF;
    }
    .modal-content img {
      width: 100%;
      max-height: 70vh;
      object-fit: contain;
    }
    .modal-details {
      padding: 16px;
      font-size: 12px;
      color: var(--text-secondary);
    }
    .loading, .empty {
      text-align: center;
      padding: 32px;
      color: var(--text-secondary);
      font-size: 12px;
    }
    /* 系统监控卡片：按需读取当前值，纯 CSS 进度条，不引图表库 */
    .sys-empty {
      color: var(--text-secondary);
      font-size: 12px;
      padding: 4px 0;
    }
    .sys-grid {
      display: grid;
      grid-template-columns: repeat(auto-fill, minmax(130px, 1fr));
      gap: 12px;
    }
    .sys-card {
      border: 1px solid var(--border);
      padding: 12px;
    }
    .sys-card-label {
      font-size: 11px;
      color: var(--text-secondary);
      letter-spacing: 0.05em;
    }
    .sys-card-value {
      font-size: 20px;
      font-weight: 500;
      margin: 4px 0 8px;
      font-variant-numeric: tabular-nums;
    }
    .sys-card-sub {
      font-size: 11px;
      color: var(--text-secondary);
      margin-bottom: 8px;
      font-variant-numeric: tabular-nums;
    }
    .sys-bar {
      height: 4px;
      background: var(--accent-light);
      border-radius: 2px;
      overflow: hidden;
    }
    .sys-bar-fill {
      height: 100%;
      width: 0%;
      background: var(--accent);
      border-radius: 2px;
      transition: width 0.5s ease;
    }
    .sys-note {
      margin-top: 12px;
      font-size: 11px;
      color: var(--text-secondary);
    }
  </style>
</head>
<body>
  <header class="header">
    <span class="header-title">猫检测系统</span>
    <a href="/api/logout" class="header-link">退出</a>
  </header>
  <main class="container">
    <!-- 控制面板 -->
    <section class="section">
      <div class="section-title">状态</div>
      <div class="status-card" id="statusCard" data-tone="pending">
        <span class="status-dot"></span>
        <div>
          <div class="status-label" id="statusLabel">加载中</div>
          <div class="status-detail" id="statusDetail"></div>
          <div class="fallback-line">
            <span class="fallback-tag">后备通道</span><span class="fallback-heartbeat" id="fallbackHeartbeat">正在读取…</span>
          </div>
        </div>
      </div>
      <div class="btn-group">
        <button class="btn" id="startBtn">启动</button>
        <button class="btn" id="stopBtn">停止</button>
        <button class="btn" id="restartBtn">重启</button>
        <!-- 后备通道：不经过隧道，靠树莓派主动轮询下发指令 -->
        <div class="fallback-menu" id="fallbackMenu">
          <button class="btn fallback-trigger" id="fallbackToggle" aria-expanded="false">后备通道</button>
          <div class="fallback-dropdown" id="fallbackPanel">
            <button class="fallback-item" id="fbStartBtn">启动检测</button>
            <button class="fallback-item" id="fbStopBtn">停止检测</button>
            <button class="fallback-item" id="fbRestartBtn">重启检测</button>
            <button class="fallback-item" id="fbTunnelBtn">重启隧道</button>
            <button class="fallback-item" id="fbControlBtn">重启控制服务</button>
          </div>
        </div>
      </div>
      <div class="control-result" id="controlResult" style="display: none;"></div>
      <div class="control-result" id="fallbackResult" style="display: none;"></div>
    </section>
    <!-- 实时监控 -->
    <section class="section realtime-section">
      <div class="section-title">实时</div>
      <img class="realtime-image" id="realtimeImage" src="/image/latest.jpg" alt="">
      <div class="realtime-paused" id="realtimePaused" style="display: none;">
        <button class="btn" id="resumeWatchBtn">继续监看</button>
      </div>
      <div class="camera-info" id="cameraInfo"></div>
      <p class="realtime-note" id="realtimeNote">5秒刷新</p>
      <div class="realtime-actions">
        <button class="btn btn-small" id="manualSaveBtn">手动保存</button>
      </div>
      <div class="control-result" id="manualSaveResult" style="display: none;"></div>
    </section>
    <!-- 检测记录 -->
    <section class="section">
      <div class="section-title">记录</div>
      <div class="date-nav" id="dateNav"></div>
      <div class="calendar" id="calendarDays"></div>
      <div class="grid" id="detectionGrid"><div class="loading">加载中</div></div>
    </section>
    <!-- 设置面板：放在页面最下方，看记录时不必先划过它 -->
    <section class="section">
      <div class="section-title">设置</div>
      <button class="settings-toggle" id="settingsToggle">展开设置</button>
      <div class="settings-panel" id="settingsPanel">
        <div class="settings-note" id="settingsNote">读取中…</div>
        <div class="settings-body" id="settingsBody" style="display: none;">
        <div class="settings-group" id="targetsGroup" style="display: none;">
          <div class="settings-group-title">检测类别</div>
          <div class="setting-item">
            <label class="setting-label" for="catEnabled">猫</label>
            <input type="checkbox" class="setting-checkbox" id="catEnabled">
          </div>
          <div class="setting-item">
            <label class="setting-label" for="personEnabled">人</label>
            <input type="checkbox" class="setting-checkbox" id="personEnabled">
          </div>
        </div>
        <div class="settings-group">
          <div class="settings-group-title">检测阈值</div>
          <div class="setting-item">
            <span class="setting-label">猫置信度</span>
            <input type="range" class="setting-slider" id="catConfidence" min="0" max="100" value="50">
            <input type="number" class="setting-input" id="catConfidenceInput" min="0" max="100" value="50">
            <span class="setting-unit">%</span>
          </div>
          <div class="setting-item">
            <span class="setting-label">人置信度</span>
            <input type="range" class="setting-slider" id="personConfidence" min="0" max="100" value="50">
            <input type="number" class="setting-input" id="personConfidenceInput" min="0" max="100" value="50">
            <span class="setting-unit">%</span>
          </div>
          <div class="setting-item">
            <span class="setting-label">运动阈值</span>
            <input type="range" class="setting-slider" id="motionThreshold" min="0" max="100" value="2">
            <input type="number" class="setting-input" id="motionThresholdInput" min="0" max="100" value="2">
            <span class="setting-unit">‰</span>
          </div>
        </div>
        <div class="settings-group">
          <div class="settings-group-title">时间间隔</div>
          <div class="setting-item">
            <span class="setting-label">推送冷却</span>
            <input type="range" class="setting-slider" id="cooldownSeconds" min="0" max="300" value="30">
            <input type="number" class="setting-input" id="cooldownSecondsInput" min="0" max="300" value="30">
            <span class="setting-unit">秒</span>
          </div>
          <div class="setting-item">
            <span class="setting-label">实时帧间隔</span>
            <input type="range" class="setting-slider" id="uploadInterval" min="5" max="300" value="10">
            <input type="number" class="setting-input" id="uploadIntervalInput" min="5" max="300" value="10">
            <span class="setting-unit">秒</span>
          </div>
        </div>
        <div class="settings-group">
          <div class="settings-group-title">Web 刷新</div>
          <div class="setting-item">
            <span class="setting-label">实时刷新</span>
            <input type="range" class="setting-slider" id="webRefreshInterval" min="1" max="30" value="5">
            <input type="number" class="setting-input" id="webRefreshIntervalInput" min="1" max="30" value="5">
            <span class="setting-unit">秒</span>
          </div>
        </div>
        <button class="btn btn-primary btn-small" id="saveSettingsBtn">保存</button>
        <div class="settings-result control-result" id="settingsResult" style="display: none;"></div>
        </div>
      </div>
    </section>
    <!-- 系统监控：只展示当前值，不做历史记录。页面在监看且可见时才读取 -->
    <section class="section">
      <div class="section-title">系统监控</div>
      <div id="systemMetrics">
        <div class="sys-empty" id="systemEmpty">页面未在监看，不读取</div>
        <div class="sys-grid" id="systemGrid" style="display: none;"></div>
      </div>
      <p class="sys-note" id="systemNote"></p>
    </section>
  </main>
  <div class="modal" id="modal">
    <div class="modal-close" onclick="closeModal()">×</div>
    <div class="modal-content">
      <img id="modalImage" src="" alt="">
      <div class="modal-details" id="modalDetails"></div>
    </div>
  </div>
  <script>
    let currentDate = '';
    let allDates = [];
    let webRefreshInterval = 5;
    let realtimeIntervalId = null;
    let watching = false;
    // 月历状态：视图停在哪个月，以及选中的那一格（换选中时只改这两格的样式）
    const MONTH_NAMES = ['1月', '2月', '3月', '4月', '5月', '6月', '7月', '8月', '9月', '10月', '11月', '12月'];
    const CALENDAR_DOW = ['日', '一', '二', '三', '四', '五', '六'];
    let calendarYear = 0;
    let calendarMonth = 0;
    let selectedDayEl = null;

    // 记录里出现过的目标名 -> 面板上的名字。R2 key 和元数据里存的都是左边这个，
    // 手动保存的记录目标名是 manual。
    const TARGET_LABELS = { cat: '猫', person: '人', manual: '手动保存' };

    // 状态控制
    // 关键区分：「进程停了」和「取不到状态」是两回事。以前两者都渲染成"已停止"，
    // 隧道掉线时会让人以为检测挂了，实际检测一直在跑。
    const IDLE_VIEW = {
      tone: 'stopped',
      label: '已停止',
      detail: '检测进程未在运行',
      controls: { start: true, stop: false, restart: false },
    };
    const STATUS_VIEW = {
      inactive: {
        tone: 'stopped',
        label: '已停止',
        detail: '检测进程未在运行',
        controls: { start: true, stop: false, restart: false },
      },
      failed: {
        tone: 'warn',
        label: '运行异常',
        detail: '检测进程已退出，请查看树莓派日志',
        controls: { start: true, stop: false, restart: true },
      },
      activating: {
        tone: 'pending',
        label: '启动中',
        detail: '检测进程正在启动',
        controls: { start: false, stop: true, restart: false },
      },
      deactivating: {
        tone: 'pending',
        label: '停止中',
        detail: '检测进程正在停止',
        controls: { start: false, stop: true, restart: false },
      },
      unknown: {
        tone: 'warn',
        label: '状态未知',
        detail: 'systemd 无法确认服务状态',
        controls: { start: false, stop: false, restart: false },
      },
    };
    const NO_CONTROLS = { start: false, stop: false, restart: false };

    function renderStatus(tone, label, detail) {
      document.getElementById('statusCard').dataset.tone = tone;
      document.getElementById('statusLabel').textContent = label;
      document.getElementById('statusDetail').textContent = detail || '';
    }
    function applyControls(controls) {
      document.getElementById('startBtn').disabled = !controls.start;
      document.getElementById('stopBtn').disabled = !controls.stop;
      document.getElementById('restartBtn').disabled = !controls.restart;
    }
    // status.state 里的 error:xxx 来自 Worker，表示根本没拿到状态（隧道/鉴权问题），
    // 不是检测进程的状态，所以不能复用 systemd 的那套文案。
    function unreachableDetail(state) {
      const code = String(state || '').replace('error:', '');
      if (code === 'network') return '无法连接控制服务，请检查树莓派与隧道';
      if (code === '530' || code === '502' || code === '504') return '隧道未连接，控制服务不可达';
      if (code === '401' || code === '403') return '控制服务鉴权失败';
      return '控制服务返回 HTTP ' + code;
    }
    let statusLoaded = false;
    async function loadStatus() {
      // 只在首次加载时显示"加载中"，否则每轮轮询都会闪一下
      if (!statusLoaded) renderStatus('pending', '加载中', '');
      try {
        const res = await fetch('/api/status');
        const status = await res.json();
        if (status.active) {
          const pid = status.pid && status.pid !== 'unknown' ? 'PID ' + status.pid : '检测进程正在运行';
          renderStatus('running', '运行中', pid);
          applyControls({ start: false, stop: true, restart: true });
        } else if (String(status.state || '').startsWith('error:')) {
          renderStatus('warn', '连接中断', unreachableDetail(status.state));
          applyControls(NO_CONTROLS);
        } else {
          const view = STATUS_VIEW[status.state] || IDLE_VIEW;
          renderStatus(view.tone, view.label, view.detail);
          applyControls(view.controls);
        }
      } catch (err) {
        renderStatus('warn', '连接中断', '无法连接控制服务，请检查树莓派与隧道');
        applyControls(NO_CONTROLS);
      }
      statusLoaded = true;
    }
    async function controlAction(action) {
      const resultDiv = document.getElementById('controlResult');
      resultDiv.style.display = 'none';
      applyControls(NO_CONTROLS);
      try {
        const res = await fetch('/api/control/' + action, { method: 'POST' });
        const result = await res.json();
        resultDiv.style.display = 'block';
        if (result.success) {
          resultDiv.className = 'control-result success';
          resultDiv.textContent = result.message || '操作成功';
        } else {
          resultDiv.className = 'control-result error';
          resultDiv.textContent = result.error || '操作失败';
        }
      } catch (err) {
        resultDiv.style.display = 'block';
        resultDiv.className = 'control-result error';
        resultDiv.textContent = '网络错误，无法连接控制服务';
      }
      setTimeout(loadStatus, 1500);
    }
    document.getElementById('startBtn').onclick = () => controlAction('start');
    document.getElementById('stopBtn').onclick = () => controlAction('stop');
    document.getElementById('restartBtn').onclick = () => controlAction('restart');

    // 后备通道：树莓派主动来取指令，所以下发后不会立刻生效，
    // 要等它下一次轮询（默认间隔 30 分钟）。隧道断着也能用。
    const FALLBACK_ACTIONS = {
      fbStartBtn: 'start',
      fbStopBtn: 'stop',
      fbRestartBtn: 'restart',
      fbTunnelBtn: 'restart-tunnel',
      fbControlBtn: 'restart-control',
    };
    const FALLBACK_LABELS = {
      'start': '启动检测',
      'stop': '停止检测',
      'restart': '重启检测',
      'restart-tunnel': '重启隧道',
      'restart-control': '重启控制服务',
    };
    const STATE_LABELS = {
      active: '运行中',
      inactive: '已停止',
      failed: '异常',
      activating: '启动中',
      deactivating: '停止中',
      reloading: '重载中',
      unknown: '未知',
    };
    // 心跳最长 30 分钟才刷新一次，加上树莓派 30 分钟才来取一次，最坏情况能拖到
    // 约 60 分钟（某一轮恰好差几秒没触发刷新时），所以阈值取 75 分钟。
    const HEARTBEAT_STALE_SECONDS = 75 * 60;
    // 与 Worker 侧的 COMMAND_TTL_SECONDS 对应：指令超过这个年纪就是过期了。
    // KV 的过期是惰性的，读到的可能是一条早就过期的指令，所以这里要自己判。
    const COMMAND_TTL_SECONDS = 60 * 60;

    function formatClock(epochSeconds) {
      const d = new Date(epochSeconds * 1000);
      return [d.getHours(), d.getMinutes(), d.getSeconds()]
        .map(n => String(n).padStart(2, '0'))
        .join(':');
    }
    function stateLabel(state) {
      return STATE_LABELS[state] || state;
    }
    function actionLabel(action) {
      return FALLBACK_LABELS[action] || action;
    }
    function renderHeartbeat(heartbeat) {
      const el = document.getElementById('fallbackHeartbeat');
      if (!heartbeat || typeof heartbeat.at !== 'number') {
        el.dataset.tone = 'warn';
        el.textContent = '尚未收到树莓派心跳，可能还没配置';
        return;
      }
      const age = Math.floor(Date.now() / 1000) - heartbeat.at;
      const stale = age > HEARTBEAT_STALE_SECONDS;
      el.dataset.tone = stale ? 'warn' : 'ok';
      let text = '树莓派最后在线 ' + formatClock(heartbeat.at)
        + ' · 检测 ' + stateLabel(heartbeat.detector)
        + ' · 隧道 ' + stateLabel(heartbeat.tunnel);
      if (stale) text += '（' + Math.floor(age / 60) + ' 分钟前，可能已离线）';
      el.textContent = text;
    }
    function renderFallbackResult(command, result) {
      const el = document.getElementById('fallbackResult');
      if (command) {
        el.style.display = 'block';
        const age = Math.floor(Date.now() / 1000) - (command.created_at || 0);
        if (age > COMMAND_TTL_SECONDS) {
          el.className = 'control-result error';
          el.textContent = '「' + actionLabel(command.action) + '」已过期：树莓派 '
            + Math.floor(age / 60) + ' 分钟没来取指令，请确认它是否离线';
          return;
        }
        el.className = 'control-result';
        el.textContent = '已下发「' + actionLabel(command.action) + '」，等待树莓派取走…';
        return;
      }
      if (result) {
        el.style.display = 'block';
        el.className = 'control-result ' + (result.ok ? 'success' : 'error');
        el.textContent = formatClock(result.finished_at) + ' ' + actionLabel(result.action)
          + ' · ' + (result.ok ? '成功' : '失败：' + (result.message || '未知原因'));
        return;
      }
      el.style.display = 'none';
    }
    async function loadFallback() {
      const el = document.getElementById('fallbackHeartbeat');
      try {
        const res = await fetch('/api/fallback/view');
        if (!res.ok) {
          // 认证失败跟"没有心跳"是两回事，不能都显示成尚未收到心跳
          el.dataset.tone = 'warn';
          el.textContent = res.status === 401
            ? '登录已过期，请重新登录'
            : '无法读取状态（HTTP ' + res.status + '）';
          return;
        }
        const view = await res.json();
        renderHeartbeat(view.heartbeat);
        renderFallbackResult(view.command, view.result);
      } catch (err) {
        el.dataset.tone = 'warn';
        el.textContent = '无法读取状态';
      }
    }
    async function sendFallbackCommand(action) {
      const el = document.getElementById('fallbackResult');
      el.style.display = 'block';
      el.className = 'control-result';
      el.textContent = '正在下发「' + actionLabel(action) + '」…';
      try {
        const res = await fetch('/api/fallback/command', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ action: action }),
        });
        const data = await res.json();
        if (!data.success) {
          el.className = 'control-result error';
          el.textContent = data.error || '下发失败';
          return;
        }
        await loadFallback();
      } catch (err) {
        el.className = 'control-result error';
        el.textContent = '网络错误，无法下发指令';
      }
    }
    const fallbackMenu = document.getElementById('fallbackMenu');
    const fallbackToggle = document.getElementById('fallbackToggle');
    const fallbackPanel = document.getElementById('fallbackPanel');
    function setFallbackMenu(open) {
      fallbackPanel.classList.toggle('active', open);
      fallbackToggle.classList.toggle('expanded', open);
      fallbackToggle.setAttribute('aria-expanded', open ? 'true' : 'false');
    }
    fallbackToggle.onclick = (e) => {
      e.stopPropagation();
      setFallbackMenu(!fallbackPanel.classList.contains('active'));
    };
    Object.keys(FALLBACK_ACTIONS).forEach(id => {
      document.getElementById(id).onclick = () => {
        setFallbackMenu(false);
        sendFallbackCommand(FALLBACK_ACTIONS[id]);
      };
    });
    // 点菜单外面收起，跟日期「更多」下拉一个收法
    document.addEventListener('click', (e) => {
      if (!fallbackMenu.contains(e.target)) setFallbackMenu(false);
    });
    document.addEventListener('keydown', (e) => {
      if (e.key !== 'Escape' || !fallbackPanel.classList.contains('active')) return;
      setFallbackMenu(false);
      fallbackToggle.focus();
    });
    // 轮询起停统一由 startWatching/stopWatching 管，这里只留事件绑定

    // 设置面板
    const settingsToggle = document.getElementById('settingsToggle');
    const settingsPanel = document.getElementById('settingsPanel');
    settingsToggle.onclick = () => {
      settingsPanel.classList.toggle('active');
      settingsToggle.classList.toggle('expanded');
      settingsToggle.textContent = settingsPanel.classList.contains('active') ? '收起设置' : '展开设置';
      if (settingsPanel.classList.contains('active')) {
        loadSettings();
      }
    };
    function syncSliderInput(sliderId, inputId) {
      const slider = document.getElementById(sliderId);
      const input = document.getElementById(inputId);
      slider.oninput = () => { input.value = slider.value; };
      input.oninput = () => { slider.value = input.value; };
    }
    syncSliderInput('catConfidence', 'catConfidenceInput');
    syncSliderInput('personConfidence', 'personConfidenceInput');
    syncSliderInput('motionThreshold', 'motionThresholdInput');
    syncSliderInput('cooldownSeconds', 'cooldownSecondsInput');
    syncSliderInput('uploadInterval', 'uploadIntervalInput');
    syncSliderInput('webRefreshInterval', 'webRefreshIntervalInput');
    // 设置项的真值在树莓派那边，要等 /api/config 回来才有。读数之前不显示任何数值，
    // 否则看到的是 HTML 里写死的默认值，等接口回来再跳一下，像设置自己变了。
    function setSettingsReady(ready) {
      document.getElementById('settingsBody').style.display = ready ? '' : 'none';
      document.getElementById('settingsNote').style.display = ready ? 'none' : '';
    }
    function showSettingsNote(text, warn) {
      const note = document.getElementById('settingsNote');
      note.dataset.tone = warn ? 'warn' : '';
      note.textContent = text;
      setSettingsReady(false);
    }
    // 类别开关读没读到真值。老版本树莓派不报这两个字段，那时整组收起——
    // 摆两个空勾选框会被读成「两类都关了」
    let targetsKnown = false;
    async function loadSettings() {
      try {
        const res = await fetch('/api/settings');
        const settings = await res.json();
        if (settings.error) {
          showSettingsNote('读取设置失败：' + settings.error, true);
          return;
        }
        targetsKnown = typeof settings.cat_enabled === 'boolean'
          && typeof settings.person_enabled === 'boolean';
        document.getElementById('targetsGroup').style.display = targetsKnown ? '' : 'none';
        if (targetsKnown) {
          document.getElementById('catEnabled').checked = settings.cat_enabled;
          document.getElementById('personEnabled').checked = settings.person_enabled;
        }
        document.getElementById('catConfidence').value = settings.cat_confidence;
        document.getElementById('catConfidenceInput').value = settings.cat_confidence;
        document.getElementById('personConfidence').value = settings.person_confidence;
        document.getElementById('personConfidenceInput').value = settings.person_confidence;
        document.getElementById('motionThreshold').value = settings.motion_threshold;
        document.getElementById('motionThresholdInput').value = settings.motion_threshold;
        document.getElementById('cooldownSeconds').value = settings.cooldown_seconds;
        document.getElementById('cooldownSecondsInput').value = settings.cooldown_seconds;
        document.getElementById('uploadInterval').value = settings.upload_interval;
        document.getElementById('uploadIntervalInput').value = settings.upload_interval;
        document.getElementById('webRefreshInterval').value = settings.web_refresh_interval;
        document.getElementById('webRefreshIntervalInput').value = settings.web_refresh_interval;
        // 实时刷新间隔必须开局就读到：以前只有展开设置才会走到这里，没点开设置的话
        // 页面一直按写死的 5 秒轮询，点开过才变成配置里的值——同一个面板两种节奏。
        webRefreshInterval = settings.web_refresh_interval;
        setSettingsReady(true);
        updateRealtimeRefresh();
      } catch (err) {
        console.error('加载设置失败:', err);
        showSettingsNote('网络错误，无法读取设置', true);
      }
    }
    async function saveSettings() {
      const resultDiv = document.getElementById('settingsResult');
      resultDiv.style.display = 'none';
      const updates = {
        cat_confidence: parseInt(document.getElementById('catConfidenceInput').value),
        person_confidence: parseInt(document.getElementById('personConfidenceInput').value),
        motion_threshold: parseInt(document.getElementById('motionThresholdInput').value),
        cooldown_seconds: parseInt(document.getElementById('cooldownSecondsInput').value),
        upload_interval: parseInt(document.getElementById('uploadIntervalInput').value),
        web_refresh_interval: parseInt(document.getElementById('webRefreshIntervalInput').value),
      };
      // 没读到真值就别发：那会是把两个没收起但也没填过的勾选框的 false 发出去，
      // 等于替用户关掉两类检测
      if (targetsKnown) {
        updates.cat_enabled = document.getElementById('catEnabled').checked;
        updates.person_enabled = document.getElementById('personEnabled').checked;
      }
      try {
        const res = await fetch('/api/settings', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(updates)
        });
        const result = await res.json();
        resultDiv.style.display = 'block';
        if (result.success) {
          resultDiv.className = 'settings-result control-result success';
          resultDiv.textContent = result.message;
          webRefreshInterval = updates.web_refresh_interval;
          updateRealtimeRefresh();
        } else {
          resultDiv.className = 'settings-result control-result error';
          resultDiv.textContent = result.error || '保存失败';
        }
      } catch (err) {
        resultDiv.style.display = 'block';
        resultDiv.className = 'settings-result control-result error';
        resultDiv.textContent = '网络错误';
      }
    }
    document.getElementById('saveSettingsBtn').onclick = saveSettings;

    // 实时刷新：图和它的拍摄参数一起换
    // 两者都在面板打开时从树莓派现拉（latest.json 挨着 latest.jpg，描述的
    // 一定是同一帧），拉到后 Worker 会镜像一份到 R2 兜底：隧道断着时这里
    // 显示的是最后一张真正看过的图。
    function formatShutter(exposureUs) {
      // 短曝光按摄影习惯写成 1/N 秒；到 0.1 秒以上就直接给秒数——「1/3s」看不出
      // 到底是 0.33 还是 0.4，而那正是调参时要分辨的区间
      if (exposureUs >= 100000) return (exposureUs / 1000000).toFixed(1) + 's';
      return '1/' + Math.round(1000000 / exposureUs) + 's';
    }
    function formatGain(gain) {
      return (gain < 10 ? gain.toFixed(1) : String(Math.round(gain))) + '×';
    }
    function renderCameraInfo(info) {
      const el = document.getElementById('cameraInfo');
      // 先清空再逐个建节点，不拼 HTML 字符串：值虽然出自自家树莓派，也没必要
      // 把 HTML 当数据通道
      el.innerHTML = '';
      if (!info) return;
      const parts = [];
      if (info.width && info.height) {
        parts.push('分辨率 ' + info.width + '×' + info.height);
      }
      if (info.exposure_us) parts.push('快门 ' + formatShutter(info.exposure_us));
      if (info.gain) parts.push('增益 ' + formatGain(info.gain));
      if (info.colour_temperature) parts.push('色温 ' + info.colour_temperature + 'K');
      parts.forEach(part => {
        const span = document.createElement('span');
        span.textContent = part;
        el.appendChild(span);
      });
    }
    async function loadCameraInfo() {
      try {
        const res = await fetch('/image/latest.json?t=' + Date.now());
        // 拉不到（隧道断开且 R2 无兜底，或刚开机还没写过第一帧）就整行不显示——
        // 故障状态由实时图下方的提示和状态卡管
        renderCameraInfo(res.ok ? await res.json() : null);
      } catch (err) {
        renderCameraInfo(null);
      }
    }
    // 实时图是「面板打开时才从树莓派现拉」的：隧道断着且 R2 里还没有兜底时
    // 拉不到，这里要把「拉不到」说出来，而不是留一张裂图。图恢复时 onload
    // 再把提示换回去。
    const realtimeImage = document.getElementById('realtimeImage');
    realtimeImage.onload = () => {
      if (!watching) return;
      document.getElementById('realtimeNote').textContent = webRefreshInterval + '秒刷新';
    };
    realtimeImage.onerror = () => {
      if (!watching) return;
      document.getElementById('realtimeNote').textContent = '实时图不可用（隧道断开）';
    };
    function refreshRealtimeImage() {
      realtimeImage.src = '/image/latest.jpg?t=' + Date.now();
      loadCameraInfo();
    }
    function updateRealtimeRefresh() {
      if (realtimeIntervalId) { clearInterval(realtimeIntervalId); realtimeIntervalId = null; }
      applyWatchingUI();
      // 暂停期间改「实时刷新」只更新间隔值，不能顺手把图片轮询重新拉起来
      if (!watching) return;
      refreshRealtimeImage();
      realtimeIntervalId = setInterval(refreshRealtimeImage, webRefreshInterval * 1000);
    }

    // 手动保存：把摄像头此刻的画面存成一条记录，用于记下没被检测到的东西
    function showManualSaveResult(message, tone) {
      const resultDiv = document.getElementById('manualSaveResult');
      resultDiv.className = 'control-result ' + tone;
      resultDiv.textContent = message;
      resultDiv.style.display = 'block';
    }
    async function saveManualFrame() {
      const btn = document.getElementById('manualSaveBtn');
      const resultDiv = document.getElementById('manualSaveResult');
      btn.disabled = true;
      resultDiv.style.display = 'none';

      try {
        const res = await fetch('/api/manual-save', { method: 'POST' });
        const data = await res.json().catch(() => null);

        if (res.ok && data && data.success) {
          showManualSaveResult('已保存，正在刷新记录…', 'success');
          // 成功只代表信号送到了树莓派，存图和传 R2 还在后面。等它落地再刷，
          // 刷早了新记录还没进 R2，看起来就像保存失败
          setTimeout(refreshAfterManualSave, 1500);
        } else {
          showManualSaveResult((data && data.error) || '保存失败', 'error');
        }
      } catch (err) {
        showManualSaveResult('网络错误', 'error');
      } finally {
        btn.disabled = false;
      }
    }
    document.getElementById('manualSaveBtn').onclick = saveManualFrame;

    /** 保存后刷新记录：停在最新那天时整页重拉（新的一天可能要冒出来），
        翻着旧日子时只重画那一格，别把人拽到别的日期去 */
    function refreshAfterManualSave() {
      if (allDates.length === 0 || currentDate === allDates[0]) {
        loadDates();
      } else {
        loadDetections();
      }
    }

    // 监看会话
    // 页面开着就一直在轮询（状态 10 秒、实时图 5 秒、后备心跳 30 秒），人走开忘了关
    // 就是纯烧 Workers 额度。所以打开页面起算一轮固定 5 分钟的监看，到点停掉这三个
    // 轮询，实时区换成「继续监看」按钮；按下再开新的一轮 5 分钟。
    // 停的只是网页自己发的请求：树莓派的检测进程照常跑，拍照和推送都不受影响。
    const WATCH_DURATION_MS = 5 * 60 * 1000;
    let watchTimerId = null;
    let statusIntervalId = null;
    let fallbackIntervalId = null;

    function applyWatchingUI() {
      const image = document.getElementById('realtimeImage');
      const paused = document.getElementById('realtimePaused');
      image.style.display = watching ? '' : 'none';
      // 占位得比着实时图的真实比例撑，否则暂停那一刻整页会跳一下。画面是 4:3 还是
      // 16:9 由树莓派的 camera.resolution 决定，读图片的自然尺寸比在 CSS 里写死稳
      if (!watching && image.naturalWidth > 0) {
        paused.style.aspectRatio = image.naturalWidth + ' / ' + image.naturalHeight;
      }
      paused.style.display = watching ? 'none' : 'flex';
      // 这行参数描述的是屏幕上那张图，图收起来了它也跟着收
      document.getElementById('cameraInfo').style.display = watching ? '' : 'none';
      document.getElementById('realtimeNote').textContent = watching ? webRefreshInterval + '秒刷新' : '';
    }
    function clearPolling() {
      if (statusIntervalId) { clearInterval(statusIntervalId); statusIntervalId = null; }
      if (fallbackIntervalId) { clearInterval(fallbackIntervalId); fallbackIntervalId = null; }
      if (realtimeIntervalId) { clearInterval(realtimeIntervalId); realtimeIntervalId = null; }
      if (systemIntervalId) { clearInterval(systemIntervalId); systemIntervalId = null; }
    }
    function startWatching() {
      clearPolling();
      clearTimeout(watchTimerId);
      watching = true;
      applyWatchingUI();
      statusIntervalId = setInterval(loadStatus, 10000);
      fallbackIntervalId = setInterval(loadFallback, 30000);
      updateRealtimeRefresh();
      loadStatus();
      loadFallback();
      systemSchedule();
      watchTimerId = setTimeout(stopWatching, WATCH_DURATION_MS);
    }
    function stopWatching() {
      watching = false;
      clearTimeout(watchTimerId);
      watchTimerId = null;
      clearPolling();
      applyWatchingUI();
      setSystemActive(false);
    }
    document.getElementById('resumeWatchBtn').onclick = startWatching;

    // 日期导航：最近三天快捷条 + 「更多记录」按钮（点开才在按钮下方展开月历）
    const RECENT_DAYS = 3;
    let dateChips = [];
    let calendarOpen = false;

    async function loadDates() {
      const dateNav = document.getElementById('dateNav');
      dateNav.innerHTML = '';
      calendarOpen = false;
      setCalendarVisible(false);
      try {
        const res = await fetch('/api/dates');
        allDates = await res.json();
      } catch (err) { console.error('加载日期失败:', err); }
      dateChips = [];
      if (allDates.length === 0) {
        currentDate = '';
        selectedDayEl = null;
        setCalendarMonth(new Date().getFullYear(), new Date().getMonth());
        renderMonth();
        loadDetections();
        return;
      }
      currentDate = allDates[0];
      // 快捷条：最近三天 + 「更多记录」开关
      const recentDiv = document.createElement('div');
      recentDiv.className = 'date-actions';
      const strip = document.createElement('div');
      strip.className = 'date-recent';
      const label = document.createElement('span');
      label.className = 'date-recent-label';
      label.textContent = '最近';
      strip.appendChild(label);
      allDates.slice(0, RECENT_DAYS).forEach(date => {
        const chip = document.createElement('span');
        chip.className = 'date-chip';
        chip.dataset.date = date;
        chip.textContent = date.slice(5);
        chip.onclick = () => selectDate(date);
        dateChips.push(chip);
        strip.appendChild(chip);
      });
      recentDiv.appendChild(strip);
      const moreBtn = document.createElement('button');
      moreBtn.className = 'date-more-btn';
      moreBtn.id = 'dateMoreBtn';
      moreBtn.textContent = '更多记录';
      moreBtn.onclick = () => toggleCalendar(!calendarOpen);
      recentDiv.appendChild(moreBtn);
      dateNav.appendChild(recentDiv);
      // 月历：视图先停在最近有记录的月份，选中态由 renderMonth 统一落
      setCalendarMonth(Number(currentDate.slice(0, 4)), Number(currentDate.slice(5, 7)) - 1);
      renderMonth();
      loadDetections();
    }

    function setCalendarVisible(open) {
      calendarOpen = open;
      document.getElementById('calendarDays').classList.toggle('active', open);
      const btn = document.getElementById('dateMoreBtn');
      if (btn) btn.textContent = open ? '收起' : '更多记录';
    }

    function toggleCalendar(open) {
      setCalendarVisible(open);
      // 展开时把视图拉回当前选中的那天所在的月份，免得上次翻到的月份盖着选中日
      if (open && currentDate) {
        setCalendarMonth(Number(currentDate.slice(0, 4)), Number(currentDate.slice(5, 7)) - 1);
        renderMonth();
      }
    }

    function setCalendarMonth(year, month) {
      // 月份先归一化到 0-11，避免 12 月和 0 月的边界写错
      calendarYear = year + Math.floor(month / 12);
      calendarMonth = ((month % 12) + 12) % 12;
    }

    function shiftMonth(delta) {
      setCalendarMonth(calendarYear, calendarMonth + delta);
      renderMonth();
    }

    /** 重画当前月份，并把选中态落在当前日期那一格上 */
    function renderMonth() {
      renderCalendar();
      setSelectedDay(currentDate);
    }

    function renderCalendar() {
      const container = document.getElementById('calendarDays');
      container.innerHTML = '';
      const available = new Set(allDates);
      const prefix = calendarYear + '-' + String(calendarMonth + 1).padStart(2, '0') + '-';

      const head = document.createElement('div');
      head.className = 'calendar-head';
      const prev = document.createElement('button');
      prev.className = 'btn btn-small';
      prev.textContent = '‹';
      prev.onclick = () => shiftMonth(-1);
      const title = document.createElement('span');
      title.className = 'calendar-title';
      title.textContent = calendarYear + '年 ' + MONTH_NAMES[calendarMonth];
      const next = document.createElement('button');
      next.className = 'btn btn-small';
      next.textContent = '›';
      next.onclick = () => shiftMonth(1);
      head.appendChild(prev);
      head.appendChild(title);
      head.appendChild(next);
      container.appendChild(head);

      const dow = document.createElement('div');
      dow.className = 'calendar-dow';
      CALENDAR_DOW.forEach(name => {
        const cell = document.createElement('span');
        cell.textContent = name;
        dow.appendChild(cell);
      });
      container.appendChild(dow);

      const grid = document.createElement('div');
      grid.className = 'calendar-grid';
      const firstWeekday = new Date(calendarYear, calendarMonth, 1).getDay();
      const daysInMonth = new Date(calendarYear, calendarMonth + 1, 0).getDate();
      // 前后补齐到 7 的整数格，月历边框才齐
      const totalCells = Math.ceil((firstWeekday + daysInMonth) / 7) * 7;
      selectedDayEl = null;
      for (let i = 0; i < totalCells; i += 1) {
        const dayNumber = i - firstWeekday + 1;
        const cell = document.createElement('span');
        cell.className = 'calendar-day';
        if (dayNumber < 1 || dayNumber > daysInMonth) {
          cell.classList.add('other');
        } else {
          const dateStr = prefix + String(dayNumber).padStart(2, '0');
          cell.textContent = String(dayNumber);
          cell.dataset.date = dateStr;
          if (available.has(dateStr)) {
            cell.classList.add('available');
            if (dateStr === currentDate) {
              cell.classList.add('selected');
              selectedDayEl = cell;
            }
            cell.onclick = () => selectDate(dateStr);
          }
        }
        grid.appendChild(cell);
      }
      container.appendChild(grid);
    }

    /** 选中态只落在当前视图里那一格上；切月/切日期时由调用方重画 */
    function setSelectedDay(date) {
      if (selectedDayEl) selectedDayEl.classList.remove('selected');
      selectedDayEl = null;
      const container = document.getElementById('calendarDays');
      for (const cell of container.children) {
        for (const child of cell.children || []) {
          if (child.dataset && child.dataset.date === date) {
            child.classList.add('selected');
            selectedDayEl = child;
          }
        }
      }
      dateChips.forEach(chip => {
        chip.classList.toggle('active', chip.dataset.date === date);
      });
    }

    function selectDate(date) {
      currentDate = date;
      setSelectedDay(date);
      loadDetections();
    }
    async function loadDetections() {
      const grid = document.getElementById('detectionGrid');
      grid.innerHTML = '<div class="loading">加载中</div>';
      if (!currentDate) { grid.innerHTML = '<div class="empty">暂无记录</div>'; return; }
      try {
        const res = await fetch('/api/detections/' + currentDate);
        const items = await res.json();
        if (items.length === 0) { grid.innerHTML = '<div class="empty">当日无记录</div>'; return; }
        grid.innerHTML = '';
        items.forEach(item => {
          if (item.type === 'image') {
            const timeMatch = item.key.match(/(\\d{2}-\\d{2}-\\d{2})_(cat|person|manual)/);
            if (timeMatch) {
              const time = timeMatch[1].replace(/-/g, ':');
              const target = TARGET_LABELS[timeMatch[2]] || timeMatch[2];
              const div = document.createElement('div');
              div.className = 'grid-item';
              div.innerHTML = '<img src="/image/' + encodeURIComponent(item.key) + '" alt=""><div class="grid-item-info"><div class="grid-item-time">' + time + '</div><div class="grid-item-target">' + target + '</div></div>';
              div.onclick = () => openModal(item.key);
              grid.appendChild(div);
            }
          }
        });
      } catch (err) { grid.innerHTML = '<div class="empty">加载失败</div>'; }
    }
    async function openModal(imageKey) {
      const modal = document.getElementById('modal');
      const modalImage = document.getElementById('modalImage');
      const modalDetails = document.getElementById('modalDetails');
      modalImage.src = '/image/' + encodeURIComponent(imageKey);
      const metaKey = imageKey.replace('.jpg', '.json');
      try {
        const res = await fetch('/image/' + encodeURIComponent(metaKey));
        if (res.ok) {
          const meta = await res.json();
          const targetText = TARGET_LABELS[meta.target] || meta.target;
          // 手动保存没有推理过程，元数据里的 confidence 只是占位，显示成
          // 「100%」会让人以为检测器认出了它
          const detail = meta.target === 'manual'
            ? meta.timestamp
            : (meta.confidence * 100).toFixed(0) + '% · ' + meta.timestamp;
          modalDetails.textContent = targetText + ' · ' + detail;
        } else { modalDetails.textContent = ''; }
      } catch (err) { modalDetails.textContent = ''; }
      modal.classList.add('active');
    }
    function closeModal() { document.getElementById('modal').classList.remove('active'); }
    document.getElementById('modal').addEventListener('click', (e) => {
      if (e.target.id === 'modal') closeModal();
    });
    // 只在页面可见时读取系统监控：切到可见立刻补读，切走立即停
    document.addEventListener('visibilitychange', () => {
      if (watching) systemSchedule();
    });

    // 系统监控：只在「监看会话进行中且页面可见」时读取，60 秒一次，不保存历史。
    // 人走开（标签页隐藏或监看超时）就停，回到可见立刻补读一次，不展示旧数据。
    const SYSTEM_REFRESH_MS = 60 * 1000;
    let systemIntervalId = null;

    function fmtPercent(v) {
      return v == null ? '—' : Math.round(v) + '%';
    }
    function fmtMem(usedMb, totalMb) {
      if (usedMb == null || totalMb == null) return '';
      return (usedMb / 1024).toFixed(1) + ' / ' + (totalMb / 1024).toFixed(1) + ' GB';
    }
    function fmtDisk(usedGb, totalGb) {
      if (usedGb == null || totalGb == null) return '';
      return usedGb + ' / ' + totalGb + ' GB';
    }
    function fmtUptime(seconds) {
      if (seconds == null) return '—';
      const d = Math.floor(seconds / 86400);
      const h = Math.floor((seconds % 86400) / 3600);
      const m = Math.floor((seconds % 3600) / 60);
      if (d > 0) return d + '天 ' + h + '时';
      if (h > 0) return h + '时 ' + m + '分';
      return m + '分';
    }
    function systemCard(label, valueText, subText, barPercent) {
      const card = document.createElement('div');
      card.className = 'sys-card';
      let html = '<div class="sys-card-label">' + label + '</div>';
      html += '<div class="sys-card-value">' + valueText + '</div>';
      if (subText) html += '<div class="sys-card-sub">' + subText + '</div>';
      if (barPercent != null) {
        const pct = Math.max(0, Math.min(100, barPercent));
        html += '<div class="sys-bar"><div class="sys-bar-fill" style="width:' + pct + '%"></div></div>';
      }
      card.innerHTML = html;
      return card;
    }
    function renderSystemMetrics(m) {
      const grid = document.getElementById('systemGrid');
      const empty = document.getElementById('systemEmpty');
      grid.innerHTML = '';
      empty.textContent = '页面未在监看，不读取';
      const cards = [
        systemCard('CPU', fmtPercent(m.cpu_percent), '', m.cpu_percent),
        systemCard('内存', fmtPercent(m.mem_percent), fmtMem(m.mem_used_mb, m.mem_total_mb), m.mem_percent),
        systemCard('磁盘', fmtPercent(m.disk_percent), fmtDisk(m.disk_used_gb, m.disk_total_gb), m.disk_percent),
        systemCard('温度', m.temp_c == null ? '—' : m.temp_c + '°C', '', null),
        systemCard('负载', m.load_1m == null ? '—' : m.load_1m, '', null),
        systemCard('运行', fmtUptime(m.uptime_seconds), '', null),
      ];
      cards.forEach(card => grid.appendChild(card));
    }
    function setSystemActive(active) {
      const grid = document.getElementById('systemGrid');
      const empty = document.getElementById('systemEmpty');
      const note = document.getElementById('systemNote');
      grid.style.display = active ? '' : 'none';
      empty.style.display = active ? 'none' : '';
      empty.textContent = '页面未在监看，不读取';
      note.textContent = active
        ? SYSTEM_REFRESH_MS / 1000 + ' 秒刷新 · 仅在页面可见时读取'
        : (watching ? '标签页不可见，暂停读取' : '页面未在监看，暂停读取');
    }
    function showSystemUnavailable(message) {
      const grid = document.getElementById('systemGrid');
      const empty = document.getElementById('systemEmpty');
      const note = document.getElementById('systemNote');
      grid.style.display = 'none';
      empty.style.display = '';
      empty.textContent = '无法读取系统监控';
      note.textContent = message || '';
    }
    async function loadSystemMetrics() {
      try {
        const res = await fetch('/api/system');
        if (!res.ok) {
          let message = '';
          try { message = (await res.json()).error || ''; } catch (err) {}
          showSystemUnavailable(message || '控制服务不可达');
          return;
        }
        const data = await res.json();
        if (data && typeof data === 'object' && data.error) {
          showSystemUnavailable(data.error);
          return;
        }
        renderSystemMetrics(data);
        document.getElementById('systemNote').textContent =
          SYSTEM_REFRESH_MS / 1000 + ' 秒刷新 · 仅在页面可见时读取';
      } catch (err) {
        showSystemUnavailable('网络错误');
      }
    }
    function systemSchedule() {
      if (systemIntervalId) { clearInterval(systemIntervalId); systemIntervalId = null; }
      const active = watching && document.visibilityState === 'visible';
      if (active) {
        loadSystemMetrics();
        systemIntervalId = setInterval(loadSystemMetrics, SYSTEM_REFRESH_MS);
      }
      setSystemActive(active);
    }
    // 只在页面可见时读取系统监控：切到可见立刻补读，切走立即停
    document.addEventListener('visibilitychange', () => {
      if (watching) systemSchedule();
    });

    loadDates();
    startWatching();
    // 开局就读一次设置，把实时刷新间隔拿到手；展开面板时会再读一次
    setSettingsReady(false);
    loadSettings();
  </script>
</body>
</html>`;

// 登录 API
app.post('/api/login', async (c) => {
  const body = await c.req.json().catch(() => null);
  const password = typeof body?.password === 'string' ? body.password : '';

  const ip = c.req.header('CF-Connecting-IP')
    || c.req.header('X-Forwarded-For')?.split(',')[0]
    || '127.0.0.1';

  const result = await login(password, ip.trim(), c.env);

  if (result.success && result.token) {
    const isLocalDev = c.req.url.startsWith('http://localhost') || c.req.url.startsWith('http://192.168');
    const secureFlag = isLocalDev ? '' : 'Secure;';

    return c.json({ success: true }, {
      headers: {
        'Set-Cookie': `token=${result.token}; Path=/; Max-Age=86400; HttpOnly; ${secureFlag}SameSite=Strict`
      }
    });
  } else {
    return c.json({ success: false, error: result.error }, 401);
  }
});

// 登出 API
app.get('/api/logout', (c) => {
  return c.html(`<html><body><script>
    document.cookie = 'token=; path=/; max-age=0';
    window.location.href = '/login';
  </script></body></html>`);
});

// 获取日期列表 API
app.get('/api/dates', async (c) => {
  const dates = await listDates(c.env);
  return c.json(dates);
});

// 获取检测记录 API
app.get('/api/detections/:date', async (c) => {
  const date = c.req.param('date');
  if (!date.match(/^\d{4}-\d{2}-\d{2}$/)) {
    return c.json({ error: 'Invalid date format' }, 400);
  }
  const items = await listDetections(date, c.env);
  return c.json(items);
});

// 获取图像 API
app.get('/image/:key', async (c) => {
  const key = decodeURIComponent(c.req.param('key'));
  if (!isValidImageKey(key)) {
    return c.json({ error: 'Invalid image key' }, 400);
  }
  // 实时图特殊处理：面板打开时经隧道从树莓派现拉，拉到才镜像 R2 兜底
  // （见 realtime_proxy.ts）。其余 key（检测记录）固定存在 R2 里，直接读。
  if (key === 'latest.jpg' || key === 'latest.json') {
    return getRealtime(key, c.env);
  }
  if (key.endsWith('.json')) {
    return getMetadata(key, c.env);
  } else {
    return getImage(key, c.env);
  }
});

// 获取进程状态 API
app.get('/api/status', async (c) => {
  const status = await getProcessStatus(c.env);
  return c.json(status);
});

// 系统监控指标 API：面板请求时才从树莓派现读，不做缓存、不存历史
app.get('/api/system', async (c) => {
  const metrics = await getSystemMetrics(c.env);
  if ('error' in metrics) {
    return c.json(metrics, 502);
  }
  return c.json(metrics, { headers: { 'Cache-Control': 'no-store' } });
});

// 控制进程 API
app.post('/api/control/:action', async (c) => {
  const action = c.req.param('action');
  if (action !== 'start' && action !== 'stop' && action !== 'restart') {
    return c.json({ error: 'Invalid action' }, 400);
  }
  const result = await controlProcess(action, c.env);
  return c.json(result, result.success ? 200 : 500);
});

// 手动保存当前画面 API
app.post('/api/manual-save', async (c) => {
  const result = await manualSave(c.env);
  return c.json(result, result.success ? 200 : 500);
});

// 获取设置 API
app.get('/api/settings', async (c) => {
  const config = await getConfig(c.env);
  return c.json(config);
});

// 更新设置 API
app.post('/api/settings', async (c) => {
  const updates = await c.req.json().catch(() => null);
  if (!updates || typeof updates !== 'object' || Array.isArray(updates)) {
    return c.json({ success: false, error: 'Invalid request body' }, 400);
  }
  const result = await updateConfig(updates, c.env);
  return c.json(result, result.success ? 200 : 500);
});

// 后备通道：面板读取待执行指令、回执和心跳
app.get('/api/fallback/view', async (c) => {
  return c.json(await getFallbackView(c.env));
});

// 后备通道：面板下发指令
app.post('/api/fallback/command', async (c) => {
  const body = await c.req.json().catch(() => null);
  const now = Math.floor(Date.now() / 1000);

  const result = await enqueueCommand(
    (body as { action?: unknown } | null)?.action,
    c.env,
    now,
  );

  return c.json(result, result.success ? 200 : 400);
});

// 后备通道：树莓派取指令，同时上报心跳
app.get('/api/fallback/poll', async (c) => {
  const now = Math.floor(Date.now() / 1000);

  const result = await pollCommand(
    {
      detector: c.req.query('detector'),
      tunnel: c.req.query('tunnel'),
      pid: c.req.query('pid'),
    },
    c.env,
    now,
  );

  return c.json(result);
});

// 后备通道：树莓派回执执行结果
app.post('/api/fallback/result', async (c) => {
  const body = await c.req.json().catch(() => null);
  const now = Math.floor(Date.now() / 1000);

  const result = await recordResult(body, c.env, now);

  return c.json(result, result.success ? 200 : 400);
});

// 登录页面
app.get('/login', (c) => {
  return c.html(LOGIN_PAGE_HTML);
});

// 首页重定向
app.get('/', (c) => {
  if (isAuthenticated(c.req.raw, c.env)) {
    return c.redirect('/dashboard');
  } else {
    return c.redirect('/login');
  }
});

// Dashboard 页面
app.get('/dashboard', async (c) => {
  if (!isAuthenticated(c.req.raw, c.env)) {
    return c.redirect('/login');
  }
  return c.html(DASHBOARD_PAGE_HTML);
});

export default app;