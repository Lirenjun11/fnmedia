import { useCallback, useEffect, useRef, useState } from 'react';
import { api, type AdPreview, type Bootstrap, type Config, type UpdateInfo, type VlibClass } from './api';
import type { Notify } from './App';
interface Props {
  boot: Bootstrap;
  refresh: () => Promise<void>;
  notify: Notify;
}

export function PlaybackPage({ boot, refresh, notify }: Props) {
  const [form, setForm] = useState<Config>({ ...boot.config });
  const [saving, setSaving] = useState(false);
  const [blockHosts, setBlockHosts] = useState(
    (boot.config.seg_redirect_block_hosts || []).join('\n'),
  );

  const set = (key: keyof Config, value: number | boolean) =>
    setForm((current) => ({ ...current, [key]: value }));

  async function save() {
    setSaving(true);
    try {
      await api.patchConfig({
        enabled_limit: Number(form.enabled_limit),
        search_timeout: Number(form.search_timeout),
        search_concurrency: Number(form.search_concurrency),
        search_debounce_ms: Number(form.search_debounce_ms),
        search_cache_ttl: Number(form.search_cache_ttl),
        play_timeout: Number(form.play_timeout),
        online_first: Boolean(form.online_first),
        merge_sources: Boolean(form.merge_sources),
        auto_best_source: Boolean(form.auto_best_source),
        seg_redirect: Boolean(form.seg_redirect),
        seg_redirect_block_hosts: blockHosts
          .split(/[\n,]/)
          .map((host) => host.trim().toLowerCase())
          .filter(Boolean)
          .slice(0, 32),
      });
      await refresh();
      notify('设置已保存并即时生效', 'ok');
    } catch (err) {
      notify(err instanceof Error ? err.message : '保存失败', 'err');
    } finally {
      setSaving(false);
    }
  }

  return (
    <>
      <div className="page-head">
        <h1>搜索与播放</h1>
        <p className="page-desc">固定预算策略：源数量增加不会延长等待时间</p>
      </div>
      <section className="card">
        <div className="card-title">搜索</div>
        <p className="card-sub">
          所有启用的源并行搜索，到点即返回已有结果；未返回的慢源转后台继续，结果会缓存供下次搜索命中。
          输入防抖在扩展侧按会话合并连续搜索：录入过程中的中间词只返回官方本地结果，
          仅最后一次查询在线源，飞牛客户端的请求时机与官方结果不受影响。
        </p>
        <div className="grid">
          <div>
            <label className="field" htmlFor="set-search-timeout">总预算（秒，0.5 – 30）</label>
            <input id="set-search-timeout" type="number" step="0.1" min="0.5" max="30" value={form.search_timeout}
                   onChange={(e) => set('search_timeout', Number(e.target.value))} />
          </div>
          <div>
            <label className="field" htmlFor="set-search-concurrency">并发上限（1 – 16）</label>
            <input id="set-search-concurrency" type="number" min="1" max="16" value={form.search_concurrency}
                   onChange={(e) => set('search_concurrency', Number(e.target.value))} />
          </div>
          <div>
            <label className="field" htmlFor="set-enabled-limit">参与搜索源上限（1 – 200）</label>
            <input id="set-enabled-limit" type="number" min="1" max="200" value={form.enabled_limit}
                   onChange={(e) => set('enabled_limit', Number(e.target.value))} />
          </div>
          <div>
            <label className="field" htmlFor="set-search-debounce">输入防抖（毫秒，0 关闭，最多 1000）</label>
            <input id="set-search-debounce" type="number" min="0" max="1000" step="50"
                   value={form.search_debounce_ms}
                   onChange={(e) => set('search_debounce_ms', Number(e.target.value))} />
          </div>
          <div>
            <label className="field" htmlFor="set-search-cache-ttl">搜索缓存（秒，0 关闭）</label>
            <input id="set-search-cache-ttl" type="number" min="0" max="86400" step="60"
                   value={form.search_cache_ttl}
                   onChange={(e) => set('search_cache_ttl', Number(e.target.value))} />
          </div>
          <div>
            <label className="field" htmlFor="set-play-timeout">播放清单超时（秒）</label>
            <input id="set-play-timeout" type="number" step="0.5" min="2" max="30" value={form.play_timeout}
                   onChange={(e) => set('play_timeout', Number(e.target.value))} />
          </div>
        </div>
        <div className="divider" />
        <label className="row" style={{ cursor: 'pointer' }}>
          <input
            className="check" type="checkbox" checked={!!form.merge_sources}
            onChange={(e) => set('merge_sources', e.target.checked)}
          />
          <span>
            跨源聚合搜索：同名影片合并为一张卡，换线菜单显示“源名称：线路名”
          </span>
        </label>
        <label className="row mt" style={{ cursor: 'pointer' }}>
          <input
            className="check" type="checkbox" checked={!!form.online_first}
            onChange={(e) => set('online_first', e.target.checked)}
          />
          <span>在线结果排在搜索结果前面</span>
        </label>
        <label className="row mt" style={{ cursor: 'pointer' }}>
          <input
            className="check" type="checkbox" checked={!!form.auto_best_source}
            onChange={(e) => set('auto_best_source', e.target.checked)}
          />
          <span>起播时自动优选最快线路（并发探测 1.5 秒预算）</span>
        </label>
        <div className="divider" />
        <label className="row" style={{ cursor: 'pointer' }}>
          <input
            className="check" type="checkbox" checked={!!form.seg_redirect}
            onChange={(e) => set('seg_redirect', e.target.checked)}
          />
          <span>分片能直连就直连（302），不能直连自动回退代理</span>
        </label>
        <p className="card-sub">
          只对非加密分片、公网目标生效，先做一次不带 Referer 的探测；源站防盗链或
          目标不可达时仍按原来的代理方式返回。清单始终由本模块改写，广告过滤不受影响。
          账号权限开启时自动禁用直连。
        </p>
        <label className="field" htmlFor="set-block-hosts">强制走代理的域名（每行一个，也可用逗号分隔）</label>
        <textarea id="set-block-hosts" rows={2} value={blockHosts}
                  placeholder={'例如：cdn.example.com'}
                  onChange={(e) => setBlockHosts(e.target.value)} />
        <div className="row end mt">
          <button className="btn primary" disabled={saving} onClick={() => void save()}>
            {saving ? '保存中…' : '保存设置'}
          </button>
        </div>
      </section>
      <section className="card">
        <div className="card-title">不做的事</div>
        <div className="pill-row mt">
          <span className="pill">无全站测速</span>
          <span className="pill">无常驻预热</span>
          <span className="pill">无占位轮询</span>
          <span className="pill">无后台自愈</span>
          <span className="pill">无健康画像</span>
          <span className="pill">无磁盘缓存</span>
        </div>
      </section>
    </>
  );
}

export function AdFilterPage({ boot, refresh, notify }: Props) {
  const [form, setForm] = useState<Config>({ ...boot.config });
  const [keywords, setKeywords] = useState(
    (boot.config.adfilter_keywords || []).join('\n'),
  );
  const [saving, setSaving] = useState(false);
  const [previews, setPreviews] = useState<AdPreview[]>([]);
  const [loadingPreview, setLoadingPreview] = useState(false);

  const set = (key: keyof Config, value: number | boolean) =>
    setForm((current) => ({ ...current, [key]: value }));

  const loadPreview = useCallback(async () => {
    setLoadingPreview(true);
    try {
      const data = await api.adfilterPreview();
      setPreviews(data.previews);
    } catch (err) {
      notify(err instanceof Error ? err.message : '读取诊断失败', 'err');
    } finally {
      setLoadingPreview(false);
    }
  }, [notify]);

  useEffect(() => { void loadPreview(); }, [loadPreview]);

  async function save() {
    setSaving(true);
    try {
      await api.patchConfig({
        adfilter_enabled: Boolean(form.adfilter_enabled),
        adfilter_markers: Boolean(form.adfilter_markers),
        adfilter_head_skip: Number(form.adfilter_head_skip),
        adfilter_head_guard: Boolean(form.adfilter_head_guard),
        adfilter_breaks: Boolean(form.adfilter_breaks),
        adfilter_strong: Boolean(form.adfilter_strong),
        adfilter_preroll: Boolean(form.adfilter_preroll),
        adfilter_splices: Boolean(form.adfilter_splices),
        adfilter_keywords: keywords
          .split(/[\n,]/)
          .map((word) => word.trim())
          .filter(Boolean)
          .slice(0, 32),
      });
      await refresh();
      notify('广告过滤设置已保存并即时生效', 'ok');
    } catch (err) {
      notify(err instanceof Error ? err.message : '保存失败', 'err');
    } finally {
      setSaving(false);
    }
  }

  return (
    <>
      <div className="page-head">
        <h1>广告切片过滤</h1>
        <p className="page-desc">按播放清单里的文本特征跳过广告分片，默认关闭</p>
      </div>
      <section className="card">
        <div className="card-title">总开关</div>
        <label className="row" style={{ cursor: 'pointer' }}>
          <input
            className="check" type="checkbox" checked={!!form.adfilter_enabled}
            onChange={(e) => set('adfilter_enabled', e.target.checked)}
          />
          <span>启用广告分片过滤</span>
        </label>
        <p className="card-sub mt">
          只读取 m3u8 文本（时长、分片地址、广告标记），不下载分片内容、不增加起播等待。
          规则改动即时生效，无需清理缓存。误判时关掉本开关即可原样恢复。
        </p>
        <div className="divider" />
        <label className="row" style={{ cursor: 'pointer' }}>
          <input
            className="check" type="checkbox" checked={!!form.adfilter_markers}
            onChange={(e) => set('adfilter_markers', e.target.checked)}
          />
          <span>识别显式广告标记（CUE-OUT / CUE-IN、广告 DATERANGE）</span>
        </label>
        <label className="row mt" style={{ cursor: 'pointer' }}>
          <input
            className="check" type="checkbox" checked={!!form.adfilter_head_guard}
            onChange={(e) => set('adfilter_head_guard', e.target.checked)}
          />
          <span>片头跳过时保护疑似正片分片（推荐开启）</span>
        </label>
        <label className="row mt" style={{ cursor: 'pointer' }}>
          <input
            className="check" type="checkbox" checked={!!form.adfilter_breaks}
            onChange={(e) => set('adfilter_breaks', e.target.checked)}
          />
          <span>识别 DISCONTINUITY 分隔的短广告段（主流播放器做法）</span>
        </label>
        <label className="row mt" style={{ cursor: 'pointer' }}>
          <input
            className="check" type="checkbox" checked={!!form.adfilter_strong}
            onChange={(e) => set('adfilter_strong', e.target.checked)}
          />
          <span>强证据识别：重复分片 / 极短追踪分片 / 少数派域名</span>
        </label>
        <label className="row mt" style={{ cursor: 'pointer' }}>
          <input
            className="check" type="checkbox" checked={!!form.adfilter_preroll}
            onChange={(e) => set('adfilter_preroll', e.target.checked)}
          />
          <span>识别片头贴片（正片开头 1–6 片、90 秒内的拼接小段）</span>
        </label>
        <label className="row mt" style={{ cursor: 'pointer' }}>
          <input
            className="check" type="checkbox" checked={!!form.adfilter_splices}
            onChange={(e) => set('adfilter_splices', e.target.checked)}
          />
          <span>识别中插拼接贴片（补齐片收尾 / 反复出现的外部流目录）</span>
        </label>
        <p className="hint mt">
          分段识别按 DISCONTINUITY 把清单切组，仅当某组 3–15 片、3–120 秒、
          且不足最长组 5% 时才判为广告；单组或分组过密的清单不处理。
          片头贴片单独判定：清单最前面 1–6 片、合计 90 秒内，满足任一依据即整段删除——
          片头有 DISCONTINUITY 且时长形态突变；整条清单只有「片头/正文」两个分组且正文
          切片长度统一（广告与正片同名同时长时只有这条能识别）；或片头来自正文没出现过的
          域名/目录。正片剩余不足 90 秒或贴片占比超过 20% 时不动。
          中插拼接贴片按同一思路但不限位置：源站把正片切成整 2 秒一片时，只有拼接进来
          的贴片最后一刀切不满（如整组末尾出现 0.48 秒），命中即删整组；块长上限 90 秒、
          占比上限 5%，片尾收片补齐不算。若贴片切得整齐没有补齐片，只要整组来自正文
          没出现过的外部流目录、且同一目录在清单里反复出现，也会整组删除（片尾同样
          适用）；只切换一次的外部目录不动。
          强证据为无条件自动推断，误判风险同源，故与分段识别分开独立开关；
          若某源会循环复用正片分片，单独关掉它即可。
          删除广告段后清理其出口处残留的 DISCONTINUITY 标签，正片内部合法切换保留。
          一次删除超过 20%（分段规则）或半数时长、或会删空清单时，整次过滤自动回退；
          片数上限随清单长度放宽（至少 40 片、最多 20%），长清单里重复多次的贴片不会
          再因为片数超限把片头广告一起还原。
        </p>
        <div className="grid mt">
          <div>
            <label className="field">片头跳过（秒，0 关闭，最多 120）</label>
            <input type="number" min="0" max="120" step="1"
                   value={form.adfilter_head_skip}
                   onChange={(e) => set('adfilter_head_skip', Number(e.target.value))} />
          </div>
        </div>
        <div className="mt">
          <label className="field">分片地址关键字（每行一个，最多 32 个，不区分大小写）</label>
          <textarea rows={4} value={keywords}
                    placeholder={'例如：/ad/\n例如：advert'}
                    onChange={(e) => setKeywords(e.target.value)} />
        </div>
        <p className="hint mt">
          关键字只匹配分片 URL；不同源用不同域名时可分别填写。建议先在「日志诊断」页观察
          adfilter 命中记录，再逐步收紧规则。不要用「分片时长短」当判据，正片常见 6 秒切片。
        </p>
        <div className="row end mt">
          <button className="btn primary" disabled={saving} onClick={() => void save()}>
            {saving ? '保存中…' : '保存设置'}
          </button>
        </div>
      </section>
      <section className="card">
        <div className="card-title">最近清单诊断</div>
        <p className="card-sub">
          进程内保留最近 5 次经过过滤的 HLS 清单，不落盘。不管有没有删掉分片都会记录，
          这里能看到片头每片的时长、分组与目录，以及没删掉时卡在哪一步。
        </p>
        <div className="row mb">
          <button className="btn sm" disabled={loadingPreview}
                  onClick={() => void loadPreview()}>
            {loadingPreview ? '读取中…' : '刷新记录'}
          </button>
          <span className="small">播放一个订阅源条目后刷新</span>
        </div>
        {previews.length === 0 ? (
          <p className="hint">
            暂无记录：说明播放请求没有经过 HLS 清单改写。常见原因是该条目走了直链 MP4
            （不经代理）、是官方库/本地文件，或广告过滤总开关没打开。
          </p>
        ) : (
          <div className="stack">
            {previews.slice().reverse().map((item, i) => (
              <div className="card" key={`${item.ts}-${i}`}>
                <div className="row">
                  <span className="small">
                    {new Date(item.ts * 1000).toLocaleTimeString()}
                  </span>
                  <span className="badge">
                    删除 {item.removed} 片 / {item.removed_duration}s
                  </span>
                  <span className="badge ok">
                    保留 {item.kept_duration}s / 共 {item.total_duration}s
                  </span>
                  {item.guard && <span className="badge warn">保护：{item.guard}</span>}
                </div>
                <div className="row mt">
                  <span className="small">
                    命中：标记 {item.by_marker} / 关键字 {item.by_keyword} / 片头 {item.by_head} /
                    分段 {item.by_break} / 贴片 {item.by_preroll} / 拼接 {item.by_pad} /
                    外部流 {item.by_foreign} /
                    重复 {item.by_duplicate} /
                    极短 {item.by_tiny} / 少数域名 {item.by_minority} / 清理标记 {item.disc_cleaned}
                  </span>
                </div>
                {(item.head || []).length > 0 && (
                  <p className="hint">
                    片头探针：{item.head.map((h) => `${h.d}s`).join(' / ')}
                    {' '}（分组 {item.head.map((h) => `#${h.g}`).join('/')}，
                    目录 {item.head.map((h) => (h.s === 'same' ? '同' : '异')).join('/')}，
                    正文中位 {item.body_median}s）
                  </p>
                )}
                {item.preroll && (
                  <p className="hint">
                    片头贴片依据：{item.preroll === 'discontinuity' ? '片头分组边界 + 时长突变'
                      : item.preroll === 'splice' ? '片头/正文拼接边界（正文切片长度统一）'
                      : item.preroll === 'tail' ? '片头拼接块尾部补齐片'
                      : item.preroll === 'stream' ? '域名/目录整体切换' : '时长突变'}
                  </p>
                )}
                {!item.preroll && item.removed === 0 && item.preroll_miss && (
                  <p className="hint">
                    片头未处理：{PREROLL_MISS[item.preroll_miss] || item.preroll_miss}
                  </p>
                )}
                {(item.pad_blocks || []).length > 0 && (
                  <p className="hint">
                    中插拼接块：{item.pad_blocks
                      .map((b) => `#${b.group} ${b.duration}s/${b.count}片`).join('，')}
                  </p>
                )}
                {(item.foreign_blocks || []).length > 0 && (
                  <p className="hint">
                    外部流拼接块：{item.foreign_blocks
                      .map((b) => `#${b.group} ${b.duration}s/${b.count}片`).join('，')}
                  </p>
                )}
                {(item.groups || []).length > 1 && (
                  <p className="hint">
                    分组：
                    {item.groups.map((g) => `#${g.group} ${g.count}片/${g.duration}s`).join('，')}
                  </p>
                )}
                {item.guard_kept > 0 && (
                  <p className="hint mt">
                    疑似正片分片 {item.guard_kept} 个已被保护，未删除。
                  </p>
                )}
                {item.dropped.length > 0 && (
                  <div className="log-box mt">
                    {item.dropped.map((seg, j) => (
                      <div key={j}>[{seg.reason}] {seg.duration}s {seg.url}</div>
                    ))}
                  </div>
                )}
                <details className="mt">
                  <summary className="small">查看清单改写前后片段</summary>
                  <div className="log-box mt">原始{'\n'}{item.raw_head}</div>
                  <div className="log-box mt">过滤后{'\n'}{item.kept_head}</div>
                </details>
              </div>
            ))}
          </div>
        )}
      </section>
      <section className="card">
        <div className="card-title">边界说明</div>
        <p className="small">
          仅作用于订阅源的 HLS 媒体清单，官方本地影片完全不受影响。加密清单会保留每个分片的
          原始序号，避免解密错位；片头跳过会同步修正展示时长。此功能可能改变源站既有的
          广告呈现，请自行确认使用合法性。
        </p>
      </section>
    </>
  );
}

export function CachePage({ boot, refresh, notify }: Props) {
  const [busy, setBusy] = useState(false);
  async function clear() {
    setBusy(true);
    try {
      const result = await api.clearCache();
      await refresh();
      notify(`已清理 ${result.cleared} 条搜索缓存`, 'ok');
    } catch (err) {
      notify(err instanceof Error ? err.message : '清理失败', 'err');
    } finally {
      setBusy(false);
    }
  }
  return (
    <>
      <div className="page-head">
        <h1>缓存与记录</h1>
        <p className="page-desc">只有内存缓存，重启即清空，不写磁盘</p>
      </div>
      <div className="grid mb">
        <div className="stat"><div className="value">{boot.titles_cached}</div><div className="label">内存标题条目</div></div>
        <div className="stat"><div className="value">2</div><div className="label">缓存层数</div></div>
        <div className="stat"><div className="value">1</div><div className="label">磁盘配置文件</div></div>
      </div>
      <section className="card">
        <div className="card-title">搜索结果缓存</div>
        <p className="card-sub">
          仅内存、TTL 120 秒、带单飞；播放清单只在单次请求内使用，不落盘。
          播放记录与续播沿用官方影视自身能力，本扩展不额外持久化。
        </p>
        <button className="btn" disabled={busy} onClick={() => void clear()}>
          {busy ? '清理中…' : '清理搜索缓存'}
        </button>
      </section>
    </>
  );
}

export function LogsPage({ notify }: { notify: Notify }) {
  const [lines, setLines] = useState<{ ts: number; msg: string }[]>([]);
  const [busy, setBusy] = useState(false);
  const [paused, setPaused] = useState(false);
  const [loaded, setLoaded] = useState(false);
  const boxRef = useRef<HTMLDivElement>(null);
  const followRef = useRef(true);

  const load = useCallback(async (reportError = false) => {
    try {
      const data = await api.logs();
      setLines(data.logs);
      setLoaded(true);
    } catch (err) {
      if (reportError) {
        notify(err instanceof Error ? err.message : '读取失败', 'err');
      }
    }
  }, [notify]);

  useEffect(() => {
    void load();
    const timer = window.setInterval(() => {
      if (!paused && document.visibilityState === 'visible') void load();
    }, 2000);
    return () => window.clearInterval(timer);
  }, [load, paused]);

  useEffect(() => {
    const box = boxRef.current;
    if (box && followRef.current) box.scrollTop = box.scrollHeight;
  }, [lines]);

  function onScroll() {
    const box = boxRef.current;
    if (box) {
      followRef.current = box.scrollHeight - box.scrollTop - box.clientHeight < 40;
    }
  }

  async function manual() {
    setBusy(true);
    await load(true);
    setBusy(false);
  }

  return (
    <>
      <div className="page-head">
        <h1>日志与诊断</h1>
        <p className="page-desc">打开页面自动加载并实时刷新，离开页面即停止</p>
      </div>
      <section className="card">
        <div className="row mb">
          <button className="btn primary sm" disabled={busy} onClick={() => void manual()}>
            立即刷新
          </button>
          <button className="btn sm" onClick={() => setPaused(!paused)}>
            {paused ? '继续自动刷新' : '暂停自动刷新'}
          </button>
          <span className="small">
            {paused ? '已暂停' : '每 2 秒刷新（页面隐藏时暂停）'}；
            进程内环形缓冲，最多 200 条，不落盘
          </span>
        </div>
        {!loaded ? (
          <p className="hint">正在加载日志…</p>
        ) : lines.length === 0 ? (
          <p className="hint">暂无日志记录。</p>
        ) : (
          <div className="log-box" ref={boxRef} onScroll={onScroll}>
            {lines.map((line, i) => (
              <div key={`${line.ts}-${i}`}>
                [{new Date(line.ts * 1000).toLocaleTimeString()}] {line.msg}
              </div>
            ))}
          </div>
        )}
      </section>
    </>
  );
}

const PREROLL_MISS: Record<string, string> = {
  short: '清单太短，未做贴片判定',
  shape: '片头有分组边界，但时长形态不像贴片',
  duration: '没有分组边界，开头时长也不够极端',
  'duration-gate': '片头时长超出 1–90 秒闸门',
  ratio: '片头占比超过 20%',
  tail: '删掉片头后正片不足 90 秒',
};

const VLIB_CATS = [
  { key: 'movie', label: '电影' },
  { key: 'tv', label: '剧集' },
  { key: 'anime', label: '动漫' },
  { key: 'variety', label: '综艺' },
];

function timeText(ts: number): string {
  return ts ? new Date(ts * 1000).toLocaleString() : '尚未刷新';
}

export function VirtualLibPage({ boot, refresh, notify }: Props) {
  const [form, setForm] = useState({
    vlib_enabled: !!boot.config.vlib_enabled,
    vlib_charts: !!boot.config.vlib_charts,
    vlib_catalog: !!boot.config.vlib_catalog,
    vlib_refresh_hours: Number(boot.config.vlib_refresh_hours ?? 6),
    vlib_sources: [...(boot.config.vlib_sources || [])],
    vlib_categories: [...(boot.config.vlib_categories || [])],
    vlib_class_ids: { ...(boot.config.vlib_class_ids || {}) } as Record<string, string[]>,
    vlib_split: boot.config.vlib_split || 'source_category',
  });
  const [status, setStatus] = useState(boot.vlib);
  const [busy, setBusy] = useState('');
  const [classOptions, setClassOptions] = useState<Record<string, VlibClass[]>>({});
  const sourceKey = form.vlib_sources.join(',');

  useEffect(() => {
    const sids = sourceKey ? sourceKey.split(',') : [];
    if (!sids.length) { setClassOptions({}); return; }
    let alive = true;
    void api.vlibClasses(sids).then((res) => {
      if (alive) setClassOptions(res.classes || {});
    }).catch(() => {});
    return () => { alive = false; };
  }, [sourceKey]);

  async function reloadClasses() {
    if (!form.vlib_sources.length) return;
    setBusy('classes');
    try {
      const res = await api.vlibClasses(form.vlib_sources, true);
      setClassOptions(res.classes || {});
      notify('已重新读取片源分类', 'ok');
    } catch (err) {
      notify(err instanceof Error ? err.message : '读取失败', 'err');
    } finally {
      setBusy('');
    }
  }

  const set = (key: keyof typeof form,
               value: number | boolean | string | string[] | Record<string, string[]>) =>
    setForm((current) => ({ ...current, [key]: value }));

  function toggleId(key: 'vlib_sources' | 'vlib_categories', id: string) {
    setForm((current) => {
      const cur = current[key];
      return { ...current, [key]: cur.includes(id)
        ? cur.filter((x) => x !== id) : [...cur, id] };
    });
  }

  function selectedClasses(sid: string): string[] {
    const saved = form.vlib_class_ids[sid];
    return saved !== undefined ? saved
      : (classOptions[sid] || []).filter((c) => !c.junk).map((c) => c.id);
  }

  function toggleClass(sid: string, cid: string) {
    setForm((current) => {
      const opts = classOptions[sid] || [];
      const saved = current.vlib_class_ids[sid];
      const cur = saved !== undefined ? saved
        : opts.filter((c) => !c.junk).map((c) => c.id);
      const next = cur.includes(cid) ? cur.filter((x) => x !== cid) : [...cur, cid];
      return { ...current,
        vlib_class_ids: { ...current.vlib_class_ids, [sid]: next } };
    });
  }

  /** 「全选」的作用范围：优先只取未过滤的分类；整源都是脏类时才退回全部。 */
  function allClassIds(sid: string): string[] {
    const opts = classOptions[sid] || [];
    const clean = opts.filter((c) => !c.junk).map((c) => c.id);
    return clean.length ? clean : opts.map((c) => c.id);
  }

  function toggleAllClasses(sid: string) {
    setForm((current) => {
      const all = allClassIds(sid);
      const saved = current.vlib_class_ids[sid];
      const cur = saved !== undefined ? saved
        : (classOptions[sid] || []).filter((c) => !c.junk).map((c) => c.id);
      // 只作用于当前这一个源：其它源的勾选保持原样。
      const next = all.length && all.every((id) => cur.includes(id)) ? [] : all;
      return { ...current,
        vlib_class_ids: { ...current.vlib_class_ids, [sid]: next } };
    });
  }

  async function save() {
    if (form.vlib_split === 'source_category') {
      const empty = form.vlib_sources.find((sid) =>
        selectedClasses(sid).length === 0 && (classOptions[sid] || []).length > 0);
      if (empty) {
        notify('每个勾选的片源至少要选一个分类，或取消勾选该片源', 'err');
        return;
      }
    }
    setBusy('save');
    try {
      await api.patchConfig({
        vlib_enabled: form.vlib_enabled,
        vlib_charts: form.vlib_charts,
        vlib_catalog: form.vlib_catalog,
        vlib_refresh_hours: Number(form.vlib_refresh_hours),
        vlib_sources: form.vlib_sources,
        vlib_categories: form.vlib_categories,
        vlib_class_ids: form.vlib_class_ids,
        vlib_split: form.vlib_split,
      });
      await refresh();
      setStatus(await api.vlibStatus());
      notify('虚拟媒体库设置已保存并即时生效', 'ok');
    } catch (err) {
      notify(err instanceof Error ? err.message : '保存失败', 'err');
    } finally {
      setBusy('');
    }
  }

  async function run(kind: 'refresh' | 'clear') {
    setBusy(kind);
    try {
      const data = kind === 'refresh'
        ? await api.vlibRefresh('all')
        : await api.vlibClear();
      setStatus(data);
      notify(kind === 'refresh' ? '已触发刷新，稍后重新进入影视即可看到' : '缓存已清空',
             'ok');
    } catch (err) {
      notify(err instanceof Error ? err.message : '操作失败', 'err');
    } finally {
      setBusy('');
    }
  }

  const chartCounts = status?.charts?.counts || {};
  const routes = status?.catalog?.routes || {};
  const bySource = status?.catalog?.by_source || {};

  return (
    <>
      <div className="page-head">
        <h1>虚拟媒体库</h1>
        <p className="page-desc">在飞牛影视媒体库首页注入在线榜单与海量分类库</p>
      </div>
      <section className="card">
        <div className="card-title">总开关</div>
        <label className="row" style={{ cursor: 'pointer' }}>
          <input className="check" type="checkbox" checked={form.vlib_enabled}
                 onChange={(e) => set('vlib_enabled', e.target.checked)} />
          <span>注入虚拟媒体库（关掉后媒体库首页立即恢复官方原样）</span>
        </label>
        <div className="divider" />
        <label className="row" style={{ cursor: 'pointer' }}>
          <input className="check" type="checkbox" checked={form.vlib_charts}
                 onChange={(e) => set('vlib_charts', e.target.checked)} />
          <span>榜单四库：热门电影 / 热门剧集 / 动漫新番 / 热门综艺</span>
        </label>
        <p className="card-sub">
          展示层来自豆瓣公开榜单（片名、海报、评分），点进详情时才用片名聚合搜索
          你的资源站；命中后复用既有详情、选集、线路与续播能力，未命中显示「暂无在线片源」。
        </p>
        <label className="row" style={{ cursor: 'pointer' }}>
          <input className="check" type="checkbox" checked={form.vlib_catalog}
                 onChange={(e) => set('vlib_catalog', e.target.checked)} />
          <span>海量四库：海量电影 / 海量剧集 / 海量动漫 / 海量综艺</span>
        </label>
        <p className="card-sub">
          从资源站 Apple CMS 分类表里按「最近更新」深翻，每页直连详情接口，
          点开即可播放，无需再搜索。按源 × 分类拆分时可逐类勾选源站原始分类，
          解说 / 预告 / 福利等脏类默认不勾。
        </p>
        <div className="grid mt">
          <div>
            <label className="field">刷新间隔（小时，1 – 24，榜单与分类库共用）</label>
            <input type="number" min="1" max="24" value={form.vlib_refresh_hours}
                   onChange={(e) => set('vlib_refresh_hours', Number(e.target.value))} />
          </div>
        </div>

        <div className="divider" />
        <div className="card-title">片源映射</div>
        <p className="card-sub">
          不勾选任何片源 = 沿用全部启用源（旧的「榜单四库 + 海量四库」）。勾选后
          只有选中的源会进入虚拟库；账号只看到自己被授权的源对应的库。
        </p>
        <label className="field">映射到虚拟库的片源（不选 = 全部）</label>
        <div className="grid">
          {boot.sources.filter((s) => s.enabled).map((s) => (
            <label key={s.id} className="row" style={{ cursor: 'pointer', gap: 6 }}>
              <input className="check" type="checkbox"
                     checked={form.vlib_sources.includes(s.id)}
                     onChange={() => toggleId('vlib_sources', s.id)} />
              <span>{s.name || s.id}</span>
            </label>
          ))}
        </div>
        {boot.sources.filter((s) => s.enabled).length === 0 && (
          <p className="hint">当前没有启用的片源，请先在「片源配置」启用。</p>
        )}
        {form.vlib_split === 'source_category' ? (
          <>
            <div className="row" style={{ justifyContent: 'space-between' }}>
              <label className="field" style={{ margin: 0 }}>
                该片源的全部分类（从 ac=list 读取，勾选后逐类生成库卡片）
              </label>
              <button className="btn sm ghost" disabled={!!busy || !form.vlib_sources.length}
                      onClick={() => void reloadClasses()}>
                {busy === 'classes' ? '读取中…' : '重新读取分类'}
              </button>
            </div>
            {form.vlib_sources.length === 0 && (
              <p className="hint">先在上方勾选片源，这里会列出该片源的所有分类。</p>
            )}
            <div className="stack mt">
              {form.vlib_sources.map((sid) => {
                const source = boot.sources.find((x) => x.id === sid);
                const opts = classOptions[sid] || [];
                const picked = selectedClasses(sid);
                const bulk = allClassIds(sid);
                const allPicked = bulk.length > 0
                  && bulk.every((id) => picked.includes(id));
                return (
                  <div key={sid} className="stack">
                    <div className="row" style={{ justifyContent: 'space-between' }}>
                      <div className="row" style={{ gap: 6 }}>
                        <span className="badge ok">{source?.name || sid}</span>
                        <span className="small">
                          {opts.length
                            ? `${opts.length} 个分类，已选 ${picked.length} 个`
                            : '分类读取中或该源不支持分类表…'}
                        </span>
                      </div>
                      <button className="btn sm ghost" disabled={!opts.length}
                              onClick={() => toggleAllClasses(sid)}>
                        {allPicked ? '全不选' : '全选'}
                      </button>
                    </div>
                    <div className="grid">
                      {opts.map((c) => (
                        <label key={c.id} className="row" style={{ cursor: 'pointer', gap: 6 }}>
                          <input className="check" type="checkbox"
                                 checked={picked.includes(c.id)}
                                 onChange={() => toggleClass(sid, c.id)} />
                          <span>{c.name}{c.junk ? '（已过滤）' : ''}</span>
                          <span className="small">{c.id}</span>
                        </label>
                      ))}
                    </div>
                  </div>
                );
              })}
            </div>
            <p className="hint">
              「全选」只勾选未过滤的分类，解说 / 预告 / 福利等脏类需要时再单独勾。
              卡片数量 = 各片源已选分类数之和，一个片源最多取 60 个分类。
            </p>
          </>
        ) : (
          <>
            <label className="field mt">显示归类（不选 = 四类全开）</label>
            <div className="row">
              {VLIB_CATS.map((cat) => (
                <label key={cat.key} className="row" style={{ cursor: 'pointer', gap: 6 }}>
                  <input className="check" type="checkbox"
                         checked={form.vlib_categories.includes(cat.key)}
                         onChange={() => toggleId('vlib_categories', cat.key)} />
                  <span>{cat.label}</span>
                </label>
              ))}
            </div>
            <p className="hint">此模式沿用归并后的四大类，不读取源站原始分类。</p>
          </>
        )}
        <label className="field mt">库卡片形态</label>
        <div className="stack">
          <label className="row" style={{ cursor: 'pointer' }}>
            <input className="check" type="radio" name="vlib_split"
                   checked={form.vlib_split === 'source_category'}
                   onChange={() => set('vlib_split', 'source_category')} />
            <span>按源 × 原始分类拆分：每个源按它的分类表逐类生成一张卡片（如「源名 · 动作片」）</span>
          </label>
          <label className="row" style={{ cursor: 'pointer' }}>
            <input className="check" type="radio" name="vlib_split"
                   checked={form.vlib_split === 'category'}
                   onChange={() => set('vlib_split', 'category')} />
            <span>只保留 4 张分类库：内容限选中源，卡片数量不变</span>
          </label>
        </div>
        <p className="hint">
          保存后会在后台立即重建分类路由，稍等片刻重新进入飞牛影视即可看到。
          卡片数量 = 各片源已选分类数之和，建议不超过 6 个源、每源 60 个分类。
        </p>

        <div className="row end mt">
          <button className="btn primary" disabled={!!busy} onClick={() => void save()}>
            {busy === 'save' ? '保存中…' : '保存设置'}
          </button>
        </div>
      </section>

      <section className="card">
        <div className="card-title">运行状态</div>
        <div className="grid">
          <div className="stat">
            <div className="value">{status?.charts?.provider_ok ?? 0}</div>
            <div className="label">榜单数据源成功 / {status?.charts?.provider_total ?? 0}</div>
          </div>
          <div className="stat">
            <div className="value">{status?.bindings ?? 0}</div>
            <div className="label">已绑定可播放条目</div>
          </div>
          <div className="stat">
            <div className="value">{Object.values(routes).filter((r) => r.total > 0).length}</div>
            <div className="label">海量库可用分类</div>
          </div>
        </div>
        <p className="hint mt">
          榜单刷新：{timeText(status?.charts?.updated_at)}；
          分类路由：{timeText(status?.catalog?.updated_at)}
          {status?.charts?.refreshing || status?.catalog?.refreshing ? '（刷新中…）' : ''}
        </p>
        {status?.charts?.last_error && (
          <p className="hint">榜单错误：{status.charts.last_error}</p>
        )}
        <div className="stack mt">
          {Object.keys(bySource).length > 0 ? (
            <>
              <div className="row">
                <span className="badge ok">榜单四库</span>
                {VLIB_CATS.map((cat) => (
                  <span className="badge" key={cat.key}>
                    {cat.label} {chartCounts[cat.key] ?? 0}
                  </span>
                ))}
              </div>
              {Object.entries(bySource).map(([sid, classes]) => {
                const name = status?.mapping?.sources.find((s) => s.id === sid)?.name || sid;
                const rows = Object.values(classes);
                return (
                  <div className="row" key={sid}>
                    <span className="badge ok">{name}</span>
                    {rows.slice(0, 10).map((r, i) => (
                      <span className="badge" key={`${sid}-${i}`}>
                        {r.name || '未命名'} {r.total}
                      </span>
                    ))}
                    {rows.length > 10 && (
                      <span className="small">等 {rows.length} 个分类</span>
                    )}
                  </div>
                );
              })}
            </>
          ) : VLIB_CATS.map((cat) => {
            const route = routes[cat.key];
            return (
              <div className="row" key={cat.key}>
                <span className="badge ok">榜单·{cat.label} {chartCounts[cat.key] ?? 0}</span>
                <span className="badge">
                  海量·{cat.label} {route?.total ?? 0}
                  {route?.source ? ` · ${route.source}` : ''}
                </span>
                {route?.name && <span className="small">{route.name}</span>}
              </div>
            );
          })}
        </div>
        <div className="row mt">
          <button className="btn sm" disabled={!!busy} onClick={() => void run('refresh')}>
            {busy === 'refresh' ? '刷新中…' : '立即刷新榜单与分类'}
          </button>
          <button className="btn sm" disabled={!!busy} onClick={() => void run('clear')}>
            清空虚拟库缓存
          </button>
          <span className="small">刷新失败会保留旧缓存；清空后需重新刷新才恢复内容</span>
        </div>
      </section>

      <section className="card">
        <div className="card-title">说明</div>
        <p className="small">
          虚拟库只在本扩展内伪造媒体库条目，不改官方数据库、不写官方影视数据。
          榜单条目本身不是片源，点开时才按片名搜索你配置的资源站；海量库条目来自
          资源站公开分类接口。停用扩展或关闭总开关后，媒体库首页立即恢复官方原样。
        </p>
        <p className="small">
          资源站新增影片后，点进库里翻页会立刻看到（页数据只缓存 10 分钟）；
          但库卡片上的「数量 / 封面」是上次扫描的快照，要等刷新间隔到点或点
          「立即刷新榜单与分类」才会重新统计。
        </p>
      </section>
    </>
  );
}

export function AboutPage({ boot, update, checking, onCheck, notify }: Props & {
  update: UpdateInfo | null;
  checking: boolean;
  onCheck: () => void;
}) {
  const [applying, setApplying] = useState(false);
  const [stage, setStage] = useState('');
  const busyRef = useRef(false);
  const pollingRef = useRef(false);
  const mountedRef = useRef(true);

  useEffect(() => {
    mountedRef.current = true;
    return () => { mountedRef.current = false; };
  }, []);

  async function waitForVersion(target: string, seconds = 45): Promise<boolean> {
    const deadline = Date.now() + seconds * 1000;
    while (Date.now() < deadline) {
      try {
        const data = await api.bootstrap();
        if (data.version === target) return true;
      } catch { /* 服务重启期间连接失败，继续等 */ }
      await new Promise((resolve) => setTimeout(resolve, 800));
    }
    return false;
  }

  function fail(message: string) {
    if (mountedRef.current) {
      setStage('');
      setApplying(false);
    }
    notify(message, 'err');
  }

  async function pollUpdate(target: string) {
    if (pollingRef.current) return;
    pollingRef.current = true;
    try {
      const deadline = Date.now() + 15 * 60 * 1000;
      while (Date.now() < deadline) {
        let st: Awaited<ReturnType<typeof api.updateStatus>> | null = null;
        try {
          st = await api.updateStatus();
        } catch { /* 停服/重启期间请求失败，继续轮询 */ }
        if (st) {
          if (st.status === 'error') throw new Error(st.last_error || '更新失败');
          if (st.status === 'done') {
            const ver = st.updated_version || target;
            if (mountedRef.current) setStage(`已更新到 v${ver}，正在刷新页面…`);
            notify(`已更新到 v${ver}`, 'ok');
            await waitForVersion(ver, 45);
            location.reload();
            return;
          }
          if (st.status === 'downloading' || st.status === 'installing') {
            if (mountedRef.current) setStage(st.progress || '正在更新…');
          } else if (st.status === 'idle') {
            // 完成后状态可能已过期回落到 idle，用当前运行版本兜底确认。
            try {
              const data = await api.bootstrap();
              if (data.version === target) {
                if (mountedRef.current) setStage(`已更新到 v${target}，正在刷新页面…`);
                notify(`已更新到 v${target}`, 'ok');
                location.reload();
                return;
              }
            } catch { /* 继续等 */ }
          }
        }
        await new Promise((resolve) => setTimeout(resolve, 1500));
      }
      throw new Error('更新超时，请稍后刷新页面确认版本');
    } finally {
      pollingRef.current = false;
    }
  }

  // 重新打开 / 刷新页面时接上仍在后台进行的更新任务，恢复进度显示。
  useEffect(() => {
    let cancelled = false;
    void (async () => {
      try {
        const st = await api.updateStatus();
        if (cancelled) return;
        if (st.status === 'downloading' || st.status === 'installing') {
          busyRef.current = true;
          setApplying(true);
          setStage(st.progress || '正在更新…');
          void pollUpdate(st.version || update?.latest || '')
            .catch((err) => fail(err instanceof Error ? err.message : '热更新失败'))
            .finally(() => { busyRef.current = false; });
        } else if (st.status === 'done' && st.updated_version
                   && st.updated_version !== boot.version) {
          // 离开页面期间更新已完成，但当前页面还是旧版本：刷新接上新版本。
          setStage(`已更新到 v${st.updated_version}，正在刷新页面…`);
          notify(`已更新到 v${st.updated_version}`, 'ok');
          void waitForVersion(st.updated_version, 45).then(() => location.reload());
        }
      } catch { /* 服务重启中，忽略 */ }
    })();
    return () => { cancelled = true; };
  }, [update?.latest, boot.version]);

  async function doHotUpdate() {
    if (!update?.has_update || applying || busyRef.current) return;
    busyRef.current = true;
    setApplying(true);
    setStage('正在启动更新…');
    try {
      // 已有任务在跑时直接接上进度，而不是报「已有更新任务在进行中」。
      const st = await api.updateStatus().catch(() => null);
      if (st && (st.status === 'downloading' || st.status === 'installing')) {
        setStage(st.progress || '正在更新…');
        await pollUpdate(st.version || update.latest);
        return;
      }
      const res = await api.applyUpdate();
      if (!res.started) throw new Error(res.last_error || '更新启动失败');
      await pollUpdate(res.version || update.latest);
    } catch (err) {
      const msg = err instanceof Error ? err.message : '热更新失败';
      if (msg.includes('已有更新任务')) {
        // 竞态：另一请求刚启动了任务，改为接入进度。
        try {
          await pollUpdate(update.latest);
        } catch (err2) {
          fail(err2 instanceof Error ? err2.message : '热更新失败');
        }
        return;
      }
      fail(msg);
    } finally {
      busyRef.current = false;
    }
  }

  const pctMatch = stage.match(/(\d+)\s*%/);
  const pct = pctMatch ? Math.min(100, Math.max(0, Number(pctMatch[1]))) : null;

  const pkg = update?.pkg;
  return (
    <>
      <div className="page-head">
        <h1>关于</h1>
        <p className="page-desc">版本信息与免责声明</p>
      </div>
      <section className="card">
        <div className="card-title">fnmedia</div>
        <div className="pill-row mt">
          <span className="badge brand">v{boot.version}</span>
          <span className="badge">零内置源</span>
          <span className="badge ok">可逆接管</span>
          {update?.has_update && <span className="badge danger">NEW</span>}
        </div>
        <p className="hint mt">
          零侵入、订阅驱动、带完整 Web 配置页的飞牛影视扩展。停用或卸载后，
          官方影视立即原样恢复。
        </p>
      </section>
      <section className="card">
        <div className="card-title">检查更新</div>
        <div className="row">
          <button className="btn sm primary" disabled={checking || applying}
                  onClick={onCheck}>
            {checking ? '检查中…' : '检查更新'}
          </button>
          <span className="small">当前版本 v{boot.version}</span>
        </div>
        {update && (
          <div className="stack mt">
            {update.error ? (
              <span className="small">暂时无法获取更新信息</span>
            ) : (
              <>
                <div className="row">
                  {update.has_update ? (
                    <span className="badge warn">发现新版本 v{update.latest}</span>
                  ) : (
                    <span className="badge ok">
                      已是最新版本（v{update.latest || update.current}）
                    </span>
                  )}
                  {update.published_at && (
                    <span className="small">
                      发布于 {update.published_at.slice(0, 10)}
                    </span>
                  )}
                  <span className="small">
                    {update.cached ? '（缓存结果）' : '（刚刚检查）'}
                  </span>
                </div>
                {update.notes && (
                  <>
                    <span className="small">更新说明（最新正式版 v{update.latest}）</span>
                    <div className="log-box">{update.notes}</div>
                  </>
                )}
                {update.has_update ? (
                  pkg ? (
                    <div className="stack">
                      <div className="row">
                        <button className="btn primary" disabled={applying}
                                onClick={() => void doHotUpdate()}>
                          {applying ? '正在更新…' : `下载并更新到 v${update.latest}`}
                        </button>
                        {update.html_url && (
                          <a className="btn sm" href={update.html_url}
                             target="_blank" rel="noreferrer">查看发布页</a>
                        )}
                        {!!pkg.size && (
                          <span className="small">
                            安装包 {(pkg.size / 1048576).toFixed(1)} MB
                          </span>
                        )}
                      </div>
                      {(applying || stage) && (
                        <div className="update-progress" role="status" aria-live="polite">
                          <div className="bar" data-indeterminate={pct === null ? '1' : '0'}>
                            <i style={pct === null ? undefined : { width: `${pct}%` }} />
                          </div>
                          <span className="small">{stage || '正在更新…'}</span>
                        </div>
                      )}
                    </div>
                  ) : (
                    <div className="stack">
                      <span className="small">
                        该版本未提供安装包，请前往发布页下载。
                      </span>
                      {update.html_url && (
                        <div className="row">
                          <a className="btn primary sm" href={update.html_url}
                             target="_blank" rel="noreferrer">前往下载</a>
                        </div>
                      )}
                    </div>
                  )
                ) : (
                  update.html_url && (
                    <div className="row">
                      <a className="btn sm" href={update.html_url}
                         target="_blank" rel="noreferrer">查看发布页</a>
                    </div>
                  )
                )}
              </>
            )}
          </div>
        )}
      </section>
      <section className="card">
        <div className="card-title">免责声明</div>
        <p className="small">
          本项目是开源免费的技术研究 / 个人媒体库工具，仅在你自己的 NAS 上运行。
          它本身不提供、不存储、不分发任何影视内容、图片、播放地址，也不内置任何资源站或订阅地址。
          本项目不提供、不推荐、不解答任何资源站点的名称、地址或获取方法；
          接口由使用者自行配置并自行核实合法性。仅供学习交流与个人合法播放自有或已获授权内容使用，
          请勿商用或传播侵权内容，由此产生的法律责任由使用者自行承担。
        </p>
      </section>
    </>
  );
}
