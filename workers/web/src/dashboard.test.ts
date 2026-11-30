import { describe, expect, it } from 'vitest';
import jwt from 'jwt-simple';
import app from './index';

/**
 * 面板是一整段内联脚本，没有 DOM 测试框架。这里用手写的假 DOM 把它跑起来，
 * 只为验证「页面初始化时到底用了哪个刷新间隔」这一类接线问题——
 * 之前就是这么错的：真值要等用户点开设置面板才会被读到。
 *
 * HTML 从真实的 /dashboard 路由取，而不是把常量导出来跑测试：
 * Worker 的入口模块只允许导出 handler，多导出一个常量 workerd 会直接起不来。
 */
const JWT_SECRET = 'test-secret';

async function renderDashboard(): Promise<string> {
  const now = Math.floor(Date.now() / 1000);
  const token = jwt.encode({ iat: now, exp: now + 3600 }, JWT_SECRET);

  const res = await app.request(
    '/dashboard',
    { headers: { Cookie: `token=${token}` } },
    { JWT_SECRET, WEB_PASSWORD: 'pw' } as never,
  );

  expect(res.status).toBe(200);
  return res.text();
}

class FakeClassList {
  private set = new Set<string>();

  add(...names: string[]) {
    names.forEach((name) => this.set.add(name));
  }

  remove(...names: string[]) {
    names.forEach((name) => this.set.delete(name));
  }

  contains(name: string) {
    return this.set.has(name);
  }

  toggle(name: string, force?: boolean) {
    const on = force === undefined ? !this.set.has(name) : force;
    if (on) this.set.add(name);
    else this.set.delete(name);
    return on;
  }
}

class FakeElement {
  className = '';
  textContent = '';
  value = '';
  checked = false;
  disabled = false;
  style: Record<string, string> = {};
  dataset: Record<string, string> = {};
  classList = new FakeClassList();
  children: FakeElement[] = [];
  onclick: (() => void) | null = null;
  oninput: (() => void) | null = null;
  /** src 被写了几次——实时图的定时器就是干这个的（URL 里的 ?t= 会骗过内容比较） */
  srcWrites = 0;

  private _innerHTML = '';

  get innerHTML() {
    return this._innerHTML;
  }

  /** 面板清空容器只写 innerHTML=''；假 DOM 也照做，否则重画的节点会被当成新节点留着 */
  set innerHTML(value: string) {
    this._innerHTML = value;
    if (value === '') this.children = [];
  }

  constructor(readonly id: string) {}

  private _src = '';

  get src() {
    return this._src;
  }

  set src(value: string) {
    this._src = value;
    this.srcWrites += 1;
  }

  appendChild(child: FakeElement) {
    this.children.push(child);
    return child;
  }

  removeChild(child: FakeElement) {
    const index = this.children.indexOf(child);
    if (index !== -1) this.children.splice(index, 1);
    return child;
  }

  querySelectorAll(selector: string): FakeElement[] {
    return this.children.filter((child) => child.className === selector);
  }

  addEventListener() {}
  setAttribute() {}
  focus() {}
}

const jsonResponse = (data: unknown) => ({
  ok: true,
  status: 200,
  json: async () => data,
});

/** 树莓派传上来的拍摄参数摘要（R2 里的 latest.json） */
const CAMERA_INFO = {
  width: 1640,
  height: 1232,
  exposure_us: 30303,
  gain: 4.2,
  colour_temperature: 4200,
};

/** 实时图下方那行参数，一段一项 */
function cameraParts(h: Harness): string[] {
  return h.doc.getElementById('cameraInfo').children.map((child) => child.textContent);
}

const DASHBOARD_HTML = await renderDashboard();
const SCRIPT = DASHBOARD_HTML.match(/<script>([\s\S]*)<\/script>/)?.[1];

interface Harness {
  doc: {
    getElementById: (id: string) => FakeElement;
  };
  /** 当前还活着的定时器——被 clearInterval 掉的不算 */
  activeIntervals: () => { fn: () => void; ms: number }[];
  /** 认领实时图那个定时器：跑一下看它会不会去换 realtimeImage 的 src */
  imageIntervalMs: () => number | undefined;
  /** 面板发出去的请求（和传给 fetch 的参数） */
  fetches: { url: string; init?: { method?: string; body?: string } }[];
  /**
   * setTimeout 登记的回调。
   *
   * 假 DOM 不自动跑 setTimeout：监看会话那个 5 分钟的定时器要是一注册就执行，
   * 页面立刻就"停止监看"了。所以只登记，测试想验哪一段就自己按毫秒数取了调。
   */
  timeouts: () => { fn: () => void; ms: number }[];
  resolveSettings: (settings: unknown) => void;
  resolveSettingsWithError: (error: string) => void;
  /** 让 /api/dates 返回这批日期——必须在 runDashboard 之后、flush 之前调 */
  resolveDates: (dates: string[]) => void;
}

/** 把面板脚本跑起来，返回可以断言的假 DOM 和定时器记录 */
function runDashboard(options: {
  dateNow?: number;
  /** /api/detections/:date 返回的记录 */
  detections?: unknown[];
  /** /api/manual-save 的响应 */
  manualSaveStatus?: number;
  manualSaveBody?: unknown;
  /** /image/latest.json 的响应（实时图的拍摄参数摘要） */
  cameraInfo?: unknown;
  cameraInfoStatus?: number;
} = {}): Harness {
  if (!SCRIPT) throw new Error('dashboard HTML 里没找到 <script>');

  const byId = new Map<string, FakeElement>();

  /** 深度优先在树上按 id 找节点（真实 DOM 里脚本建的节点也能被 getElementById 找到） */
  function findById(root: FakeElement, id: string): FakeElement | undefined {
    if (root.id === id) return root;
    for (const child of root.children) {
      const hit = findById(child, id);
      if (hit) return hit;
    }
    return undefined;
  }

  const doc = {
    getElementById(id: string) {
      // HTML 里静态写着的节点（实时图、记录区容器等）这里给它们建一个稳定实例；
      // 脚本动态建出来并挂进树里的，得从树上找——两套注册表会让脚本改的节点
      // 和断言读的节点不是同一个（按钮文案、展开态这类断言就会假失败）
      for (const root of byId.values()) {
        const hit = findById(root, id);
        if (hit) return hit;
      }
      let el = byId.get(id);
      if (!el) {
        el = new FakeElement(id);
        byId.set(id, el);
      }
      return el;
    },
    createElement: (tag: string) => new FakeElement(tag),
    addEventListener() {},
    querySelectorAll: () => [] as FakeElement[],
  };

  let resolveSettings!: (settings: unknown) => void;
  const settingsResponse = new Promise((resolve) => {
    resolveSettings = resolve;
  });

  let resolveDates!: (dates: unknown) => void;
  const datesResponse = new Promise((resolve) => {
    resolveDates = resolve;
  });

  const active = new Map<number, { fn: () => void; ms: number }>();
  const timeouts = new Map<number, { fn: () => void; ms: number }>();
  let nextTimerId = 1;

  const fetches: { url: string; init?: { method?: string; body?: string } }[] = [];
  const detections = options.detections ?? [];
  const manualSaveStatus = options.manualSaveStatus ?? 200;
  const manualSaveBody = options.manualSaveBody
    ?? { success: true, message: '已请求保存当前画面' };
  const cameraInfoStatus = options.cameraInfoStatus ?? 200;

  const fetchStub = (url: string, init?: { method?: string; body?: string }) => {
    fetches.push({ url, init });

    if (url === '/api/settings') return settingsResponse;
    if (url === '/api/status') return Promise.resolve(jsonResponse({ active: true, pid: '1' }));
    if (url === '/api/dates') return datesResponse;
    if (url === '/api/manual-save') {
      return Promise.resolve({
        ok: manualSaveStatus < 300,
        status: manualSaveStatus,
        json: async () => manualSaveBody,
      });
    }
    if (url.startsWith('/image/latest.json')) {
      return Promise.resolve({
        ok: cameraInfoStatus < 300,
        status: cameraInfoStatus,
        json: async () => options.cameraInfo ?? CAMERA_INFO,
      });
    }
    if (url.startsWith('/api/detections/')) return Promise.resolve(jsonResponse(detections));
    if (url === '/api/fallback/view') return Promise.resolve(jsonResponse({}));
    throw new Error('unexpected fetch: ' + url);
  };

  // 面板脚本里有 new Date()（月历要算当月第一天是星期几），固定住才能断言具体格子。
  // 用 Proxy 而不是继承 Date：脚本里既有 new Date() 也有带参数的 new Date(y, m, d)，
  // 前者要固定，后者必须原样透传。
  const dateNow = options.dateNow;
  const FixedDate = new Proxy(Date, {
    construct(target, args, newTarget) {
      if (args.length === 0 && dateNow !== undefined) {
        return Reflect.construct(target, [dateNow], newTarget);
      }
      return Reflect.construct(target, args, newTarget);
    },
    apply(target, thisArg, args) {
      if (args.length === 0 && dateNow !== undefined) {
        return new Date(dateNow).toString();
      }
      return Reflect.apply(target, thisArg, args);
    },
    get(target, prop, receiver) {
      if (prop === 'now' && dateNow !== undefined) {
        return () => dateNow;
      }
      return Reflect.get(target, prop, receiver);
    },
  });

  // eslint-disable-next-line no-new-func
  new Function(
    'document',
    'fetch',
    'setInterval',
    'clearInterval',
    'setTimeout',
    'clearTimeout',
    'console',
    'Date',
    SCRIPT,
  )(
    doc,
    fetchStub,
    (fn: () => void, ms: number) => {
      const id = nextTimerId;
      nextTimerId += 1;
      active.set(id, { fn, ms });
      return id;
    },
    (id: number) => {
      active.delete(id);
    },
    (fn: () => void, ms: number) => {
      const id = nextTimerId;
      nextTimerId += 1;
      timeouts.set(id, { fn, ms });
      return id;
    },
    () => {},
    { error() {}, log() {} },
    FixedDate,
  );

  const realtimeImage = () => doc.getElementById('realtimeImage');

  return {
    doc,
    activeIntervals: () => [...active.values()],
    fetches,
    timeouts: () => [...timeouts.values()],
    imageIntervalMs: () => {
      // 实时图的定时器就是那个会改写 realtimeImage.src 的
      const image = realtimeImage();
      const hit = [...active.values()].filter((timer) => {
        const before = image.srcWrites;
        timer.fn();
        return image.srcWrites > before;
      });
      return hit[hit.length - 1]?.ms;
    },
    resolveSettings: (settings) => resolveSettings(jsonResponse(settings)),
    resolveSettingsWithError: (error) => resolveSettings(jsonResponse({ error })),
    resolveDates: (dates) => resolveDates(jsonResponse(dates)),
  };
}

/** 冲干净 fetch 的微任务链 */
async function flush() {
  for (let i = 0; i < 20; i += 1) await Promise.resolve();
}

const SETTINGS = {
  cat_confidence: 17,
  person_confidence: 80,
  motion_threshold: 3,
  cooldown_seconds: 30,
  upload_interval: 10,
  // 故意取一个跟页面里写死的 5 和树莓派上的 10 都不一样的值，
  // 免得断言被巧合蒙对
  web_refresh_interval: 7,
  cat_enabled: true,
  person_enabled: true,
};

describe('dashboard 的实时刷新间隔', () => {
  // 用户实际遇到的现象：同一个面板，有时 5 秒刷一次、有时 10 秒刷一次。
  // 根因是 webRefreshInterval 只在 loadSettings() 里被赋值，而 loadSettings()
  // 只挂在「展开设置」上——不点开设置，页面就一直用写死的 5 秒，
  // 点开过就变成配置里的值。
  it('用配置里的间隔轮询，不需要先点开设置面板', async () => {
    const h = runDashboard();
    h.resolveSettings(SETTINGS);
    await flush();

    expect(h.imageIntervalMs()).toBe(SETTINGS.web_refresh_interval * 1000);
    // 开局那一轮写死的 5 秒必须被清掉，不能留下两个节奏同时轮询
    expect(h.activeIntervals().map((timer) => timer.ms)).not.toContain(5000);
  });

  it('把实际生效的间隔写进实时区文案', async () => {
    const h = runDashboard();
    h.resolveSettings(SETTINGS);
    await flush();

    expect(h.doc.getElementById('realtimeNote').textContent)
      .toBe(SETTINGS.web_refresh_interval + '秒刷新');
  });
});

describe('实时区的拍摄参数', () => {
  // 用户要的：画面下方能看到这张图是在什么快门、增益下拍的，还有分辨率
  it('把拍摄参数显示在实时图下方', async () => {
    const h = runDashboard();
    h.resolveSettings(SETTINGS);
    await flush();

    expect(cameraParts(h)).toEqual([
      '分辨率 1640×1232',
      '快门 1/33s',
      '增益 4.2×',
      '色温 4200K',
    ]);
  });

  it('长曝光直接给秒数，不写成看不出所以然的分数', async () => {
    const h = runDashboard({
      cameraInfo: { width: 1640, height: 1232, exposure_us: 400000, gain: 22 },
    });
    h.resolveSettings(SETTINGS);
    await flush();

    expect(cameraParts(h)).toEqual(['分辨率 1640×1232', '快门 0.4s', '增益 22×']);
  });

  it('没有摘要时整行不显示，也不摆一份像真读数的占位值', async () => {
    // 树莓派还没升到带摘要的版本：latest.json 是 404
    const h = runDashboard({ cameraInfoStatus: 404 });
    h.resolveSettings(SETTINGS);
    await flush();

    expect(cameraParts(h)).toEqual([]);
  });

  it('停止监看时这行跟着实时图一起收起', async () => {
    const h = runDashboard();
    h.resolveSettings(SETTINGS);
    await flush();

    expect(h.doc.getElementById('cameraInfo').style.display).not.toBe('none');

    h.timeouts().filter((timer) => timer.ms === 5 * 60 * 1000)
      .forEach((timer) => timer.fn());

    expect(h.doc.getElementById('cameraInfo').style.display).toBe('none');
  });
});

describe('设置面板的初始状态', () => {
  // 展开设置时先看到一份写死的 50%，再跳到真值。
  // 修法是：读数之前不显示任何数值，只显示「读取中」。
  it('读数回来之前不显示设置项', () => {
    const h = runDashboard();
    expect(h.doc.getElementById('settingsBody').style.display).toBe('none');
  });

  it('读数成功后显示真实值', async () => {
    const h = runDashboard();
    h.resolveSettings(SETTINGS);
    await flush();

    expect(h.doc.getElementById('settingsBody').style.display).not.toBe('none');
    expect(h.doc.getElementById('catConfidenceInput').value).toBe(SETTINGS.cat_confidence);
    expect(h.doc.getElementById('personConfidenceInput').value).toBe(SETTINGS.person_confidence);
    expect(h.doc.getElementById('webRefreshIntervalInput').value)
      .toBe(SETTINGS.web_refresh_interval);
  });

  it('读数失败时说明原因，而不是留一份像真值的默认值', async () => {
    const h = runDashboard();
    h.resolveSettingsWithError('控制服务不可达（隧道未连接，HTTP 530）');
    await flush();

    const note = h.doc.getElementById('settingsNote').textContent;
    expect(note).toContain('隧道未连接');
    expect(h.doc.getElementById('settingsBody').style.display).toBe('none');
  });
});

/** 面板最近一次保存设置的请求体 */
function savedSettings(h: Harness): Record<string, unknown> {
  const call = h.fetches.find(
    (item) => item.url === '/api/settings' && item.init?.method === 'POST',
  );
  if (!call?.init?.body) throw new Error('面板没有保存设置');
  return JSON.parse(call.init.body);
}

/** 按下「保存」并冲干净微任务 */
async function clickSave(h: Harness) {
  h.doc.getElementById('saveSettingsBtn').onclick?.();
  await flush();
}

describe('检测类别开关', () => {
  // 用户要的：设置区整块挪到页面最下方，排在记录区之后
  it('设置区排在记录区后面', () => {
    const at = (title: string) => DASHBOARD_HTML.indexOf(`class="section-title">${title}<`);

    expect(at('状态')).toBeGreaterThan(-1);
    expect(at('实时')).toBeGreaterThan(at('状态'));
    expect(at('记录')).toBeGreaterThan(at('实时'));
    expect(at('设置')).toBeGreaterThan(at('记录'));
  });

  it('系统监控区排在设置区后面', () => {
    const at = (title: string) => DASHBOARD_HTML.indexOf(`class="section-title">${title}<`);

    expect(at('系统监控')).toBeGreaterThan(at('设置'));
  });

  it('页面不可见时不请求系统监控', async () => {
    // 假 DOM 没有 visibilityState（等价于不可见），开局不应拉 /api/system
    const h = runDashboard();
    h.resolveSettings(SETTINGS);
    await flush();

    expect(h.fetches.map(f => f.url)).not.toContain('/api/system');
  });

  it('猫和人的开关在设置里', () => {
    expect(DASHBOARD_HTML).toMatch(/id="catEnabled"/);
    expect(DASHBOARD_HTML).toMatch(/id="personEnabled"/);
  });

  it('读数把开关状态落到勾选框上', async () => {
    const h = runDashboard();
    h.resolveSettings({ ...SETTINGS, cat_enabled: false, person_enabled: true });
    await flush();

    expect(h.doc.getElementById('catEnabled').checked).toBe(false);
    expect(h.doc.getElementById('personEnabled').checked).toBe(true);
  });

  it('保存把开关状态一起发出去', async () => {
    const h = runDashboard();
    h.resolveSettings(SETTINGS);
    await flush();

    h.doc.getElementById('catEnabled').checked = false;
    await clickSave(h);

    const body = savedSettings(h);
    expect(body.cat_enabled).toBe(false);
    expect(body.person_enabled).toBe(true);
  });

  // 老版本树莓派不报这两个字段。分不出「关掉了」和「没这个开关」时摆两个空
  // 勾选框，会被读成「两类都关了」，所以整组收起，保存也不带它们
  it('老版本树莓派不报字段时整组收起，保存也不发这两个字段', async () => {
    const { cat_enabled, person_enabled, ...legacy } = SETTINGS;
    const h = runDashboard();
    h.resolveSettings(legacy);
    await flush();

    expect(h.doc.getElementById('targetsGroup').style.display).toBe('none');

    await clickSave(h);

    const body = savedSettings(h);
    expect(body).not.toHaveProperty('cat_enabled');
    expect(body).not.toHaveProperty('person_enabled');
  });

  it('读到字段时整组显示', async () => {
    // 真值要等接口回来，HTML 里先收起来——假 DOM 不解析行内属性，
    // 所以这条对着页面源断言，不然元素不存在时它也会「通过」
    expect(DASHBOARD_HTML).toMatch(/id="targetsGroup"[^>]*style="display: none;"/);

    const h = runDashboard();
    h.resolveSettings(SETTINGS);
    await flush();

    expect(h.doc.getElementById('targetsGroup').style.display).not.toBe('none');
  });
});

/** 日历里按 className 取一块（假 DOM 的 children 是扁平数组，没有 querySelector 语义） */
function calendarPart(h: Harness, className: string): FakeElement | undefined {
  return h.doc.getElementById('calendarDays').children
    .find((child) => child.className === className);
}

/** 月历头：左箭头、标题、右箭头 */
function calendarHead(h: Harness): FakeElement[] {
  return calendarPart(h, 'calendar-head')?.children || [];
}

/** 从日历里把某一天的那一格找出来 */
function dayCell(h: Harness, date: string): FakeElement | undefined {
  return calendarPart(h, 'calendar-grid')?.children
    .find((cell) => cell.dataset.date === date);
}

/** 当天有记录的日期集合（面板用 .available 标记） */
function availableDays(h: Harness, prefix: string): string[] {
  return (calendarPart(h, 'calendar-grid')?.children || [])
    .filter((cell) => cell.classList.contains('available'))
    .map((cell) => cell.dataset.date)
    .filter((date) => date.startsWith(prefix));
}

/** 「更多记录」开关——点一下展开/收起月历 */
function moreBtn(h: Harness): FakeElement {
  return h.doc.getElementById('dateNav').children[0].children
    .find((child) => child.id === 'dateMoreBtn') as FakeElement;
}

/** 快捷条上的日期（最近三天） */
function chips(h: Harness): FakeElement[] {
  const recent = h.doc.getElementById('dateNav').children[0].children
    .find((child) => child.className === 'date-recent');
  return (recent?.children || []).filter((child) => child.className.startsWith('date-chip'));
}

/** 展开月历（多数断言都在展开态下做） */
function openCalendar(h: Harness) {
  moreBtn(h).onclick?.();
}

// 面板默认落在最近有记录的月份：这里挑一个月中旬的「今天」，
// 月历首屏必然是 2025-09，断言不受月初/月末补格影响。
const FAKE_NOW = new Date(2025, 8, 13).getTime();
const DATES = ['2025-09-13', '2025-09-12', '2025-09-11', '2025-08-30', '2025-07-04'];

describe('记录区日期导航', () => {
  // 用户要的：默认只给最近三天，其余日期收进「更多记录」
  it('快捷条只列最近三天，月历默认收起', async () => {
    const h = runDashboard({ dateNow: FAKE_NOW });
    h.resolveDates(DATES);
    await flush();

    const recentChips = chips(h);
    expect(recentChips.map((chip) => chip.dataset.date)).toEqual(DATES.slice(0, 3));
    // 选中态落在最近那天上
    expect(recentChips[0].classList.contains('active')).toBe(true);

    // 月历在按钮后面，没点开之前不显示
    const calendar = h.doc.getElementById('calendarDays');
    expect(calendar.classList.contains('active')).toBe(false);
    expect(moreBtn(h).textContent).toBe('更多记录');

    openCalendar(h);
    expect(calendar.classList.contains('active')).toBe(true);
    expect(moreBtn(h).textContent).toBe('收起');
  });

  it('月历只让有记录的日子可点', async () => {
    const h = runDashboard({ dateNow: FAKE_NOW });
    h.resolveDates(DATES);
    await flush();
    openCalendar(h);

    // 首屏停在最近有记录的月份
    expect(calendarHead(h)[1].textContent).toBe('2025年 9月');

    expect(availableDays(h, '2025-09')).toEqual(['2025-09-11', '2025-09-12', '2025-09-13']);
    // 没记录的日子只是普通格子：不可点，点了也不会换日期
    const boring = dayCell(h, '2025-09-05');
    expect(boring?.onclick).toBeFalsy();
  });

  it('点月历换日期，选中态跟着走', async () => {
    const h = runDashboard({ dateNow: FAKE_NOW });
    h.resolveDates(DATES);
    await flush();
    openCalendar(h);

    expect(dayCell(h, '2025-09-13')?.classList.contains('selected')).toBe(true);
    dayCell(h, '2025-09-11')?.onclick?.();

    expect(dayCell(h, '2025-09-13')?.classList.contains('selected')).toBe(false);
    expect(dayCell(h, '2025-09-11')?.classList.contains('selected')).toBe(true);
  });

  it('翻到没有记录的月份也不报错，格子照画', async () => {
    const h = runDashboard({ dateNow: FAKE_NOW });
    h.resolveDates(DATES);
    await flush();
    openCalendar(h);

    calendarHead(h)[0].onclick?.(); // ‹ 上个月

    expect(calendarHead(h)[1].textContent).toBe('2025年 8月');
    expect(availableDays(h, '2025-08')).toEqual(['2025-08-30']);
  });

  // 翻到 7 月后关掉再打开：视图该回到选中那天（9-13）所在的月份，
  // 否则再打开时日历停在一个和下面记录列表对不上的月份
  it('重新展开月历会回到选中日期所在的月份', async () => {
    const h = runDashboard({ dateNow: FAKE_NOW });
    h.resolveDates(DATES);
    await flush();
    openCalendar(h);

    calendarHead(h)[0].onclick?.();
    expect(calendarHead(h)[1].textContent).toBe('2025年 8月');

    moreBtn(h).onclick?.(); // 收起
    moreBtn(h).onclick?.(); // 再展开

    expect(calendarHead(h)[1].textContent).toBe('2025年 9月');
  });
});

describe('手动保存', () => {
  // 用户要的：画面里有意思但没被检测到的东西，能按一下存进记录
  const MANUAL_ITEM = { key: 'detections/2025-09-13/12-00-00_manual.jpg', type: 'image' };

  /** 面板发往记录接口的请求次数——用来判断记录有没有被重新拉过 */
  const recordFetches = (h: Harness) =>
    h.fetches.filter((call) => call.url.startsWith('/api/detections/')).length;

  it('实时区有「手动保存」按钮，按下会 POST 到 Worker 的接口', async () => {
    // 按钮的文案和位置写在静态 HTML 里，假 DOM 只认脚本动态建出来的节点，
    // 所以对着页面源断言
    expect(DASHBOARD_HTML).toMatch(/id="manualSaveBtn"[^>]*>手动保存</);

    const h = runDashboard({ dateNow: FAKE_NOW });
    h.resolveDates(DATES);
    await flush();

    h.doc.getElementById('manualSaveBtn').onclick?.();
    await flush();

    const call = h.fetches.find((item) => item.url === '/api/manual-save');
    expect(call?.init?.method).toBe('POST');
  });

  it('保存成功后给出反馈，并等图像落地再刷新记录', async () => {
    const h = runDashboard({ dateNow: FAKE_NOW, detections: [MANUAL_ITEM] });
    h.resolveDates(DATES);
    await flush();

    const before = recordFetches(h);

    h.doc.getElementById('manualSaveBtn').onclick?.();
    await flush();

    expect(h.doc.getElementById('manualSaveResult').textContent).toContain('已保存');
    // 接口返回只代表信号送到了树莓派，存图和传 R2 还在后面；立刻重拉会刷在
    // 新记录进 R2 之前，看着就像保存失败
    expect(recordFetches(h)).toBe(before);

    h.timeouts().filter((timer) => timer.ms === 1500).forEach((timer) => timer.fn());
    await flush();

    expect(recordFetches(h)).toBeGreaterThan(before);
  });

  it('树莓派没能保存时说明原因，而不是报成功', async () => {
    const h = runDashboard({
      dateNow: FAKE_NOW,
      manualSaveStatus: 500,
      manualSaveBody: { success: false, error: '检测进程未运行' },
    });
    h.resolveDates(DATES);
    await flush();

    h.doc.getElementById('manualSaveBtn').onclick?.();
    await flush();

    expect(h.doc.getElementById('manualSaveResult').textContent).toBe('检测进程未运行');
    expect(recordFetches(h)).toBe(1);
  });

  it('记录里的 manual 显示成「手动保存」，元数据条目不成格子', async () => {
    const h = runDashboard({
      dateNow: FAKE_NOW,
      detections: [
        MANUAL_ITEM,
        { key: 'detections/2025-09-13/12-00-00_manual.json', type: 'metadata' },
        { key: 'detections/2025-09-13/11-00-00_cat.jpg', type: 'image' },
      ],
    });
    h.resolveDates(DATES);
    await flush();

    const grid = h.doc.getElementById('detectionGrid');
    expect(grid.children.length).toBe(2);
    expect(grid.children.map((child) => child.innerHTML).join()).toContain('手动保存');
  });
});
