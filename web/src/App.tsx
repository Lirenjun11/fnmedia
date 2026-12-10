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
        notes: '', assets: [], published_at: '', error: 'unavailable',
        cached: false,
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

  const hasUpdate = !!updateInfo?.has_update;  const version = boot?.version || '0.0.2.25';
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
        <nav className="nav">
          <div className="nav-label">管理</div>
          {NAV.map((item) => (
            <button
              key={item.key}
              className={`nav-item ${page === item.key ? 'active' : ''}`}
              onClick={() => setPage(item.key)}
            >
              <span className="ico"><Icon name={item.key} /></span>
              <span>{item.label}</span>
              {item.key === 'about' && hasUpdate && <span className="nav-dot" />}
            </button>
          ))}
        </nav>
        <div className="sidebar-foot">
          <div>v{version} · 零内置源</div>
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
          </div>
          <div className="topbar-actions">
            {hasUpdate && (
              <button className="update-chip" onClick={() => setPage('about')}>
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
                <Overview boot={boot} onGo={() => setPage('subscriptions')} />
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

      {toast && <div className={`toast ${toast.kind}`}>{toast.message}</div>}
    </div>
  );
}

/** 概览页顶部的产品能力带：不触发任何请求，纯静态说明 */
function Capability() {
  return (
    <section className="capability">
      <div>
        <p className="eyebrow">零侵入 · 订阅驱动</p>
        <h2>配置之后才出现在线能力</h2>
        <p>
          停用或卸载，官方影视立即原样恢复；包内不含任何资源站地址，
          零源是合法的默认状态。
        </p>
      </div>
      <div className="capability-list">
        <div className="capability-item"><strong>2.5s</strong><span>搜索总预算</span></div>
        <div className="capability-item"><strong>3s</strong><span>起播竞速换线</span></div>
        <div className="capability-item"><strong>0</strong><span>常驻轮询任务</span></div>
        <div className="capability-item"><strong>可清理</strong><span>虚拟库缓存</span></div>
      </div>
    </section>
  );
}

function Overview({ boot, onGo }: { boot: Bootstrap | null; onGo: () => void }) {
  if (boot && boot.sources_total === 0) {
    return (
      <>
        <div className="page-head">
          <p className="eyebrow">FNMEDIA · 管理台</p>
          <h1>总览</h1>
          <p className="page-desc">尚未配置任何资源站，扩展当前处于纯透传状态</p>
        </div>
        <Capability />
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

  const stats = [
    { label: '已启用源', value: String(boot?.sources_enabled ?? 0), on: (boot?.sources_enabled ?? 0) > 0 },
    { label: '源总数', value: String(boot?.sources_total ?? 0), on: false },
    { label: '在线功能', value: boot?.online_enabled ? '已启用' : '未启用', on: !!boot?.online_enabled },
    { label: '内存标题', value: String(boot?.titles_cached ?? 0), on: false },
  ];
  return (
    <>
      <div className="page-head">
        <p className="eyebrow">FNMEDIA · 管理台</p>
        <h1>总览</h1>
        <p className="page-desc">服务状态一览；本页不会触发任何探测或刷新</p>
      </div>
      <Capability />
      <div className="grid mb">
        {stats.map((s) => (
          <div className="stat" key={s.label}>
            <div className={`value ${s.on ? 'on' : ''}`}>{s.value}</div>
            <div className="label">{s.label}</div>
          </div>
        ))}
      </div>
      <div className="card">
        <div className="card-title">运行信息</div>
        <div className="pill-row mt">
          <span className="badge brand">v{boot?.version || '0.0.2.25'}</span>
          <span className="badge">运行 {Math.round((boot?.uptime ?? 0) / 60)} 分钟</span>
          <span className="badge ok">上游接管正常</span>
          {boot?.acl?.enabled ? (
            <span className={`badge ${boot.acl.known ? 'ok' : 'warn'}`}>
              账号权限 {boot.acl.known
                ? `已识别 ${boot.acl.name || boot.acl.uid}`
                : '已开启 · 当前设备未识别'}
            </span>
          ) : (
            <span className="badge">账号权限 未启用</span>
          )}
        </div>
        <p className="hint">
          搜索使用固定并发与总预算，源数量增加不会改变超时；起播默认并发优选最快线路，
          清单失败自动换线；无常驻预热与后台自愈。
        </p>
      </div>
    </>
  );
}
