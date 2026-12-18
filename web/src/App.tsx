import { useCallback, useEffect, useRef, useState, type ReactNode } from 'react';
import { api, type Bootstrap, type UpdateInfo } from './api';
import { syncThemeFromServer } from './theme';
import ThemeSwitch from './ThemeSwitch';
import SourcesPage from './Sources';
import SubscriptionsPage from './Subscriptions';
import PreferencesPage from './Preferences';
import { AccountsPage } from './Accounts';
import { AboutPage, AdFilterPage, CachePage, LogsPage, PlaybackPage, VirtualLibPage } from './Settings';
import { DanmakuPage } from './Danmaku';

export type Page =
  | 'overview' | 'sources' | 'subscriptions' | 'playback' | 'adfilter'
  | 'danmaku' | 'vlib' | 'accounts' | 'cache' | 'logs' | 'settings' | 'about';
export type Notify = (message: string, kind?: 'ok' | 'err' | '') => void;

/** 线性描边图标（24 网格，1.5 描边），与设计系统一致 */
const ICONS: Record<Page, ReactNode> = {
  overview: (
    <>
      <rect x="3" y="3" width="7" height="7" rx="1.4" />
      <rect x="14" y="3" width="7" height="7" rx="1.4" />
      <rect x="3" y="14" width="7" height="7" rx="1.4" />
      <rect x="14" y="14" width="7" height="7" rx="1.4" />
    </>
  ),
  sources: (
    <>
      <rect x="3" y="4.5" width="18" height="15" rx="2" />
      <path d="M8 4.5v15M16 4.5v15M3 9.5h5M3 14.5h5M16 9.5h5M16 14.5h5" />
    </>
  ),
  subscriptions: (
    <>
      <path d="M10.5 13.5a4.5 4.5 0 0 0 6.4 0l2.6-2.6a4.5 4.5 0 0 0-6.4-6.4l-1.2 1.2" />
      <path d="M13.5 10.5a4.5 4.5 0 0 0-6.4 0l-2.6 2.6a4.5 4.5 0 0 0 6.4 6.4l1.2-1.2" />
    </>
  ),
  playback: (
    <>
      <circle cx="12" cy="12" r="8.6" />
      <path d="M10.2 8.6 16 12l-5.8 3.4z" />
    </>
  ),
  adfilter: (
    <>
      <circle cx="12" cy="12" r="8.6" />
      <path d="M5.9 5.9 18.1 18.1" />
    </>
  ),
  danmaku: (
    <>
      <path d="M20.5 12a7.5 7.5 0 0 1-7.5 7.5H8.4L4 22.2v-4.9A7.5 7.5 0 1 1 20.5 12z" />
      <path d="M8.8 11.2h.01M12 11.2h.01M15.2 11.2h.01" />
    </>
  ),
  vlib: (
    <>
      <path d="M4 5.4A1.4 1.4 0 0 1 5.4 4H9v16H5.4A1.4 1.4 0 0 1 4 18.6z" />
      <path d="M9 4h4.2v16H9z" />
      <path d="m13.4 5.3 3.4-.9 3.2 14.3-3.4.9z" />
    </>
  ),
  accounts: (
    <>
      <circle cx="9.2" cy="8" r="3.2" />
      <path d="M3.6 19.2c0-3 2.5-5 5.6-5s5.6 2 5.6 5" />
      <path d="M16.2 5.3a3 3 0 0 1 0 5.5M17.8 14.4c1.9.7 3.1 2.3 3.1 4.6" />
    </>
  ),
  cache: (
    <>
      <ellipse cx="12" cy="6" rx="7.4" ry="2.9" />
      <path d="M4.6 6v5.8c0 1.6 3.3 2.9 7.4 2.9s7.4-1.3 7.4-2.9V6" />
      <path d="M4.6 11.8V18c0 1.6 3.3 2.9 7.4 2.9s7.4-1.3 7.4-2.9v-6.2" />
    </>
  ),
  logs: (
    <>
      <path d="M4 6.5h16M4 12h10.5M4 17.5h13" />
    </>
  ),
  settings: (
    <>
      <path d="M4 7h8.6M17.4 7H20M4 17h2.6M11.4 17H20" />
      <circle cx="15" cy="7" r="2.3" />
      <circle cx="9" cy="17" r="2.3" />
    </>
  ),
  about: (
    <>
      <circle cx="12" cy="12" r="8.6" />
      <path d="M12 11.2v5.6M12 7.8h.01" />
    </>
  ),
};

function Icon({ name }: { name: Page }) {
  return (
    <svg viewBox="0 0 24 24" aria-hidden="true">
      {ICONS[name]}
    </svg>
  );
}

const NAV: { key: Page; label: string }[] = [
  { key: 'overview', label: '总览' },
  { key: 'sources', label: '片源配置' },
  { key: 'subscriptions', label: '订阅配置' },
  { key: 'playback', label: '搜索播放' },
  { key: 'adfilter', label: '广告过滤' },
  { key: 'danmaku', label: '弹幕' },
  { key: 'vlib', label: '虚拟媒体库' },
  { key: 'accounts', label: '账号权限' },
  { key: 'cache', label: '缓存记录' },
  { key: 'logs', label: '日志诊断' },
  { key: 'settings', label: '设置' },
  { key: 'about', label: '关于' },
];

export default function App() {
  // 初始页支持 #hash 深链（便于刷新/收藏回到同一页），非法值回落到总览。
  const [page, setPage] = useState<Page>(() => {
    const hash = (typeof location !== 'undefined' ? location.hash.slice(1) : '') as Page;
    return NAV.some((item) => item.key === hash) ? hash : 'overview';
  });
  const [boot, setBoot] = useState<Bootstrap | null>(null);
  const [error, setError] = useState('');
  const [toast, setToast] = useState<{ message: string; kind: string } | null>(null);
  const [updateInfo, setUpdateInfo] = useState<UpdateInfo | null>(null);
  const [checkingUpdate, setCheckingUpdate] = useState(false);

  const checkUpdate = useCallback(async (force = false) => {
    setCheckingUpdate(true);
    try {
      setUpdateInfo(await api.checkUpdate(force));
    } catch {
      setUpdateInfo({
        current: '', latest: '', has_update: false, html_url: '',
        notes: '', assets: [], pkg: null, published_at: '',
        error: 'unavailable', cached: false,
      });
    } finally {
      setCheckingUpdate(false);
    }
  }, []);

  const notify: Notify = useCallback((message, kind = '') => {
    setToast({ message, kind });
    window.setTimeout(() => setToast(null), 3200);
  }, []);

  const refresh = useCallback(async (attempt = 0): Promise<void> => {
    try {
      const data = await api.bootstrap();
      setBoot(data);
      setError('');
    } catch (err) {
      if (attempt < 4) {
        window.setTimeout(() => void refresh(attempt + 1), 600 * (attempt + 1));
      }
      setError(err instanceof Error ? err.message : '服务尚未就绪');
    }
  }, []);

  useEffect(() => { void refresh(); }, [refresh]);
  useEffect(() => { void checkUpdate(); }, [checkUpdate]);
  // 主题以服务端为准：localStorage 在部分内嵌环境下不可用，只靠本机会「忘」。
  const themeSynced = useRef(false);
  useEffect(() => {
    if (themeSynced.current || !boot) return;
    themeSynced.current = true;
    syncThemeFromServer(boot.config.ui_theme);
  }, [boot]);
  // 手机端底部导航可横向滑动：切页后把当前项滚到可见区域，
  // 否则从深层页面返回时当前标签可能停在屏幕外。
  useEffect(() => {
    const el = document.querySelector('.nav-item.active');
    if (el && window.matchMedia('(max-width: 860px)').matches) {
      el.scrollIntoView({ block: 'nearest', inline: 'center' });
    }
  }, [page]);

  // 导航与地址栏 hash 双向同步：刷新后停在原页，也便于直接分享某一页。
  useEffect(() => {
    if (location.hash.slice(1) !== page) {
      history.replaceState(null, '', `#${page}`);
    }
  }, [page]);
  useEffect(() => {
    const onHash = () => {
      const next = location.hash.slice(1) as Page;
      if (NAV.some((item) => item.key === next)) setPage(next);
    };
    window.addEventListener('hashchange', onHash);
    return () => window.removeEventListener('hashchange', onHash);
  }, []);

  const hasUpdate = !!updateInfo?.has_update;
  const version = boot?.version || '0.0.2.25';
  const current = NAV.find((item) => item.key === page)?.label || '总览';

  return (
    <div className="layout">
      <aside className="sidebar">
        <div className="brand">
          <img
            className="brand-mark"
            src={`/v/ext/app-icon.png?v=${boot?.version || '2'}`}
            alt=""
          />
          <div>
            <div className="brand-name">fnmedia</div>
            <div className="brand-sub">飞牛影视扩展</div>
          </div>
        </div>
        <nav className="nav" aria-label="主导航">
          <div className="nav-label">管理</div>
          {NAV.map((item) => (
            <button
              key={item.key}
              type="button"
              className={`nav-item ${page === item.key ? 'active' : ''}`}
              aria-current={page === item.key ? 'page' : undefined}
              onClick={() => setPage(item.key)}
            >
              <span className="ico"><Icon name={item.key} /></span>
              <span>{item.label}</span>
              {item.key === 'about' && hasUpdate && <span className="nav-dot" />}
            </button>
          ))}
        </nav>
        <div className="sidebar-foot">
          <span className="foot-status" aria-hidden="true" />
          <span>v{version} · 零内置源</span>
        </div>
      </aside>

      <div className="main">
        <header className="topbar">
          <div className="breadcrumb">
            <span>管理台</span>
            <span className="sep">/</span>
            <strong>{current}</strong>
          </div>
          <div className="mobile-brand">
            <img
              className="brand-mark"
              src={`/v/ext/app-icon.png?v=${boot?.version || '2'}`}
              alt=""
            />
            <span className="brand-name">fnmedia</span>
            <span className="mobile-page">{current}</span>
          </div>
          <div className="topbar-actions">
            {hasUpdate && (
              <button type="button" className="update-chip" onClick={() => setPage('about')}>
                <span className="dot-live" />
                有新版本 {updateInfo?.latest}
              </button>
            )}
            <ThemeSwitch />
            <span className="topbar-version">v{version}</span>
          </div>
        </header>

        <div className="content">
          {!boot && error ? (
            <div className="center-state">
              <div className="spinner" />
              <div>服务启动中，正在自动重试…</div>
              <div className="small mt">{error}</div>
              <button className="btn mt" onClick={() => void refresh()}>立即重试</button>
            </div>
          ) : (
            <>
              {page === 'overview' && (
                <Overview boot={boot}
                          onGo={() => setPage('subscriptions')}
                          onGoSources={() => setPage('sources')} />
              )}
              {page === 'sources' && boot && (
                <SourcesPage boot={boot} refresh={refresh} notify={notify} />
              )}
              {page === 'subscriptions' && boot && (
                <SubscriptionsPage boot={boot} refresh={refresh} notify={notify} />
              )}
              {page === 'playback' && boot && (
                <PlaybackPage boot={boot} refresh={refresh} notify={notify} />
              )}
              {page === 'adfilter' && boot && (
                <AdFilterPage boot={boot} refresh={refresh} notify={notify} />
              )}
              {page === 'danmaku' && boot && (
                <DanmakuPage boot={boot} refresh={refresh} notify={notify} />
              )}
              {page === 'vlib' && boot && (
                <VirtualLibPage boot={boot} refresh={refresh} notify={notify} />
              )}
              {page === 'accounts' && boot && (
                <AccountsPage boot={boot} refresh={refresh} notify={notify} />
              )}
              {page === 'cache' && boot && (
                <CachePage boot={boot} refresh={refresh} notify={notify} />
              )}
              {page === 'logs' && <LogsPage notify={notify} />}
              {page === 'settings' && boot && (
                <PreferencesPage boot={boot} refresh={refresh} notify={notify} />
              )}
              {page === 'about' && boot && (
                <AboutPage boot={boot} refresh={refresh} notify={notify}
                           update={updateInfo} checking={checkingUpdate}
                           onCheck={() => void checkUpdate(true)} />
              )}
            </>
          )}
        </div>
      </div>

      {toast && (
        <div className={`toast ${toast.kind}`} role="status" aria-live="polite">
          {toast.message}
        </div>
      )}
    </div>
  );
}

/** 概览页顶部的产品能力带：不触发任何请求，纯静态说明 */
function Capability({ boot }: { boot: Bootstrap | null }) {
  const cfg = boot?.config;
  return (
    <section className="capability">
      <div>
        <p className="eyebrow">当前能力</p>
        <h2>{boot?.online_enabled ? '在线接入已就绪' : '零侵入 · 订阅驱动'}</h2>
        <p>
          停用或卸载，官方影视立即原样恢复；包内不含任何资源站地址，
          零源是合法的默认状态。在线结果只在配置了源之后才注入原生搜索与媒体库。
        </p>
      </div>
      <div className="capability-list">
        <div className="capability-item">
          <strong>{cfg?.search_timeout ?? 2.5}s</strong><span>搜索总预算</span>
        </div>
        <div className="capability-item">
          <strong>{cfg?.play_timeout ?? 3}s</strong><span>起播竞速换线</span>
        </div>
        <div className="capability-item">
          <strong>{boot?.sources_enabled ?? 0}</strong><span>启用中的源</span>
        </div>
        <div className="capability-item">
          <strong>0</strong><span>常驻轮询任务</span>
        </div>
      </div>
    </section>
  );
}

/** 把秒数说成人话：概览页只做展示，不参与任何计算逻辑 */
function fmtUptime(sec: number): string {
  const total = Math.max(0, Math.round(sec));
  const day = Math.floor(total / 86400);
  const hour = Math.floor((total % 86400) / 3600);
  const minute = Math.floor((total % 3600) / 60);
  if (day) return `${day} 天 ${hour} 小时`;
  if (hour) return `${hour} 小时 ${minute} 分`;
  return `${minute} 分钟`;
}

function fmtTime(ts: number | undefined): string {
  if (!ts) return '从未';
  return new Date(ts * 1000).toLocaleString('zh-CN', {
    month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit',
  });
}

/** 当前管理端的浏览器 / 系统 / 访问位置（纯前端推断，不上报） */
function clientInfo() {
  const ua = typeof navigator === 'undefined' ? '' : navigator.userAgent;
  const browser = /Edg\//.test(ua) ? 'Edge'
    : /OPR\//.test(ua) ? 'Opera'
      : /Firefox\//.test(ua) ? 'Firefox'
        : /Chrome\//.test(ua) ? 'Chrome'
          : /Safari\//.test(ua) ? 'Safari' : '未知浏览器';
  const os = /Windows NT/.test(ua) ? 'Windows'
    : /Mac OS X/.test(ua) ? 'macOS'
      : /Android/.test(ua) ? 'Android'
        : /(iPhone|iPad|iPod)/.test(ua) ? 'iOS'
          : /Linux/.test(ua) ? 'Linux' : '未知系统';
  const mobile = /Mobi|Android|iPhone|iPad/.test(ua);
  const host = typeof location === 'undefined' ? '' : location.hostname;
  const local = !host || host === 'localhost' || host === '127.0.0.1' || host === '::1';
  return { ua, browser, os, mobile, host, local };
}

const KIND_LABEL: Record<string, string> = {
  maccms: 'CMS', hongguo: '红果', drpy: 'JS', py: 'PY',
};

function Overview({ boot, onGo, onGoSources }: {
  boot: Bootstrap | null; onGo: () => void; onGoSources: () => void;
}) {
  if (boot && boot.sources_total === 0) {
    return (
      <>
        <div className="page-head split">
          <div>
            <p className="eyebrow">FNMEDIA · 管理台</p>
            <h1>运行概览</h1>
            <p className="page-desc">尚未配置任何资源站，扩展当前处于纯透传状态</p>
          </div>
          <div className="page-meta">v{boot.version || '0.0.2.25'} · 零源</div>
        </div>
        <Capability boot={boot} />
        <div className="empty">
          <div className="empty-icon"><Icon name="subscriptions" /></div>
          <h2>先添加你的第一个源</h2>
          <p>
            本扩展不内置、不推荐、不分发任何资源站或订阅地址。请粘贴你自己持有的聚合源订阅，
            或手动填写一个苹果 CMS 采集接口。未配置时，官方影视的所有功能保持原样。
          </p>
          <button className="btn primary" onClick={onGo}>前往订阅配置</button>
        </div>
        <div className="card mt">
          <div className="card-title">当前状态</div>
          <div className="pill-row mt">
            <span className="badge ok">官方服务纯透传</span>
            <span className="badge">启用源 0</span>
            <span className="badge">零后台任务</span>
            <span className="badge">零外连</span>
          </div>
        </div>
      </>
    );
  }

  const cfg = boot?.config;
  const client = clientInfo();
  const chartCount = Object.values(boot?.vlib?.charts?.counts || {})
    .reduce((sum, n) => sum + (Number(n) || 0), 0);
  const uptime = boot?.uptime ?? 0;

  const stats = [
    {
      label: '已启用源',
      n: String(boot?.sources_enabled ?? 0),
      on: (boot?.sources_enabled ?? 0) > 0,
      meta: `共 ${boot?.sources_total ?? 0} 个 · 停用 ${Math.max(0, (boot?.sources_total ?? 0) - (boot?.sources_enabled ?? 0))} 个`,
    },
    {
      label: '在线条目',
      n: String(boot?.titles_cached ?? 0),
      on: false,
      meta: '本地在线内容索引',
    },
    {
      label: '榜单条目',
      n: String(chartCount),
      on: chartCount > 0,
      meta: boot?.vlib?.enabled ? `绑定 ${boot.vlib.bindings} 个虚拟库` : '虚拟媒体库未启用',
    },
    {
      label: '运行时长',
      n: uptime >= 86400 ? `${Math.floor(uptime / 86400)} 天` : `${Math.floor(uptime / 3600)} 小时`,
      on: false,
      meta: '自最近一次扩展启动',
    },
  ];

  const chain = [
    { name: '搜索', note: `${cfg?.search_timeout ?? 2.5}s 预算` },
    { name: '选源', note: `并发 ${cfg?.search_concurrency ?? 6}` },
    { name: '竞速', note: `${cfg?.play_timeout ?? 3}s 起播` },
    { name: '换线', note: cfg?.auto_best_source === false ? '固定线路' : '自动' },
    { name: '播放', note: 'HLS 转发' },
  ];

  const rows = [
    { k: '搜索结果', v: cfg?.merge_sources === false ? '仅在线' : '在线 + 官方合并' },
    { k: '起播优选', v: cfg?.auto_best_source === false ? '固定线路' : '并发优选最快' },
    { k: '防抖窗口', v: `${cfg?.search_debounce_ms ?? 250} ms` },
    { k: '官方刮削', v: cfg?.borrow_official === false ? '不借用' : '只读借用' },
  ];

  return (
    <>
      <div className="page-head split">
        <div>
          <p className="eyebrow">FNMEDIA · 管理台</p>
          <h1>运行概览</h1>
          <p className="page-desc">
            在线片源、虚拟媒体库与播放策略一览；本页只读取服务端状态，不发起任何探测。
          </p>
        </div>
        <div className="page-meta">
          本地数据 · 运行 {fmtUptime(uptime)}
        </div>
      </div>

      <Capability boot={boot} />

      <div className="overview-grid">
        <section className="card diagnostic">
          <div className="card-head">
            <div>
              <div className="card-title">
                播放链路
                <span className="live-label"><span className="pulse" />固定预算</span>
              </div>
              <p className="card-sub">
                搜索与起播都有硬上限，源数量增加不会改变超时；清单失败自动换线。
              </p>
            </div>
            <div className="card-actions">
              <span className={`badge ${boot?.online_enabled ? 'ok' : 'warn'}`}>
                {boot?.online_enabled ? '在线功能已启用' : '在线功能未启用'}
              </span>
            </div>
          </div>

          <div className="chain">
            {chain.map((step) => (
              <div className="chain-step" key={step.name}>
                <span className="chain-dot" />
                {step.name}
                <em>{step.note}</em>
              </div>
            ))}
          </div>

          <dl className="detail-list">
            {rows.map((row) => (
              <div className="detail-row" key={row.k}>
                <dt>{row.k}</dt>
                <dd>{row.v}</dd>
              </div>
            ))}
          </dl>

          <div className="src-mini">
            <div className="src-mini-head">
              <span>源状态</span>
              <button className="link-btn" onClick={onGoSources}>管理 →</button>
            </div>
            {(boot?.sources || []).slice(0, 4).map((src) => (
              <div className="src-mini-row" key={src.id}>
                <span className={`src-dot ${src.enabled ? 'on' : ''}`} />
                <span className="src-mini-name">{src.name}</span>
                <span className="src-mini-kind" data-kind={src.kind || 'maccms'}>
                  {KIND_LABEL[src.kind || 'maccms'] || 'CMS'}
                </span>
                <span className={`src-mini-state ${src.enabled ? 'on' : ''}`}>
                  {src.enabled ? '启用' : '停用'}
                </span>
              </div>
            ))}
            {(boot?.sources || []).length > 4 && (
              <div className="src-mini-more">
                另有 {(boot?.sources || []).length - 4} 个源未列出
              </div>
            )}
          </div>

          <div className="diagnostic-foot">
            <span>最近一次订阅更新 <strong>{fmtTime(boot?.last_update)}</strong></span>
            <span>版本 <strong>v{boot?.version || '0.0.2.25'}</strong></span>
          </div>
        </section>

        <div className="side-stack">
          <section className="card">
            <div className="card-title">本设备</div>
            <p className="card-sub">用于确认当前管理端的兼容模型</p>
            <div className="device-hero">
              <div className="device-icon">
                {client.mobile ? (
                  <svg viewBox="0 0 24 24"><rect x="7" y="2.5" width="10" height="19" rx="2.4" /><path d="M11 18.6h2" /></svg>
                ) : (
                  <svg viewBox="0 0 24 24"><rect x="3" y="4" width="18" height="14" rx="2" /><path d="M8 22h8M12 18v4" /></svg>
                )}
              </div>
              <div>
                <div className="device-name">{client.browser} · {client.os}</div>
                <div className="device-type">
                  {client.local ? '本机访问' : `局域网 · ${client.host}`}
                  {typeof window !== 'undefined' && ` · ${window.innerWidth}×${window.innerHeight}`}
                </div>
              </div>
            </div>
            <dl className="detail-list">
              <div className="detail-row"><dt>账号识别</dt>
                <dd>{boot?.acl?.enabled
                  ? (boot.acl.known ? (boot.acl.name || boot.acl.uid) : '未识别')
                  : '未启用'}</dd>
              </div>
              <div className="detail-row"><dt>可见片源</dt>
                <dd>{boot?.acl?.enabled ? `${boot.acl.sources} / ${boot.acl.sources_total}` : '全部'}</dd>
              </div>
              <div className="detail-row"><dt>虚拟库</dt>
                <dd>{boot?.vlib?.enabled ? `${boot.vlib.bindings} 个绑定` : '未启用'}</dd>
              </div>
            </dl>
            <div className="ua-detail">{client.ua}</div>
          </section>

          <section className="card legend-card">
            <div className="card-title">请求来源</div>
            <p className="card-sub">快速区分插件与官方后端流量</p>
            <div className="origin-list">
              <div className="origin-row">
                <span className="origin-mark" />
                <div>
                  <div className="origin-name">插件构造 <span className="tag-muted">local</span></div>
                  <div className="origin-desc">由本地扩展生成响应</div>
                </div>
              </div>
              <div className="origin-row">
                <span className="origin-mark hollow" />
                <div>
                  <div className="origin-name">合并官方 <span className="tag-muted">mixed</span></div>
                  <div className="origin-desc">本地内容与官方数据合并</div>
                </div>
              </div>
              <div className="origin-row">
                <span className="origin-mark neutral" />
                <div>
                  <div className="origin-name">透传官方 <span className="tag-muted">upstream</span></div>
                  <div className="origin-desc">请求直接交由官方后端</div>
                </div>
              </div>
            </div>
            <p className="legend-note">未配置源时全部走透传，官方行为不受影响。</p>
          </section>
        </div>
      </div>

      <div className="stat-grid">
        {stats.map((s) => (
          <div className="stat" key={s.label}>
            <div className="stat-label">{s.label}</div>
            <div className={`n ${s.on ? 'on' : ''}`}>{s.n}</div>
            <div className="stat-meta">{s.meta}</div>
          </div>
        ))}
      </div>
    </>
  );
}
