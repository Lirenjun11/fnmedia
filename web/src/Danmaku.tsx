import { useCallback, useEffect, useState } from 'react';
import { api, type Bootstrap, type Config, type DanmakuStatus } from './api';
import type { Notify } from './App';

interface Props {
  boot: Bootstrap;
  refresh: () => Promise<void>;
  notify: Notify;
}

type ProbeItem = { time: number; mode: number; color: number; text: string };

/** 弹幕组件（自托管 danmu_api）：开关、参数、安装/起停、试取一条。 */
export function DanmakuPage({ boot, refresh, notify }: Props) {
  const [form, setForm] = useState<Config>({ ...boot.config });
  const [base, setBase] = useState(boot.config.danmaku_api_base || '');
  const [status, setStatus] = useState<DanmakuStatus | null>(null);
  const [saving, setSaving] = useState(false);
  const [busy, setBusy] = useState('');
  const [probeTitle, setProbeTitle] = useState('');
  const [probeSeason, setProbeSeason] = useState(1);
  const [probeEpisode, setProbeEpisode] = useState(1);
  const [probeMsg, setProbeMsg] = useState('');
  const [probeItems, setProbeItems] = useState<ProbeItem[]>([]);

  const set = (key: keyof Config, value: number | boolean) =>
    setForm((current) => ({ ...current, [key]: value }));

  const loadStatus = useCallback(async () => {
    try {
      setStatus(await api.danmakuStatus());
    } catch {
      // 状态读不到不影响播放，页面上显示「未知」即可，不弹错。
    }
  }, []);

  useEffect(() => {
    setForm({ ...boot.config });
    setBase(boot.config.danmaku_api_base || '');
  }, [boot]);

  useEffect(() => { void loadStatus(); }, [loadStatus]);

  // 安装要跑几分钟，装的过程中每 2.5s 刷一次进度（phase 从下载→依赖→裁剪）。
  const installing = !!status?.progress?.running;
  useEffect(() => {
    if (!installing) return;
    const timer = setInterval(() => { void loadStatus(); }, 2500);
    return () => clearInterval(timer);
  }, [installing, loadStatus]);

  async function save() {
    setSaving(true);
    try {
      await api.patchConfig({
        danmaku_enabled: Boolean(form.danmaku_enabled),
        danmaku_autostart: Boolean(form.danmaku_autostart),
        danmaku_native_sub: Boolean(form.danmaku_native_sub),
        danmaku_api_base: base.trim(),
        danmaku_port: Number(form.danmaku_port),
        danmaku_font_size: Number(form.danmaku_font_size),
        danmaku_sub_offset: Number(form.danmaku_sub_offset),
      });
      await refresh();
      await loadStatus();
      notify('弹幕设置已保存并即时生效', 'ok');
    } catch (err) {
      notify(err instanceof Error ? err.message : '保存失败', 'err');
    } finally {
      setSaving(false);
    }
  }

  async function install() {
    setBusy('install');
    try {
      await api.danmakuInstall();
      await loadStatus();
      notify('已开始下载安装，进度见下方状态', 'ok');
    } catch (err) {
      notify(err instanceof Error ? err.message : '安装失败', 'err');
    } finally {
      setBusy('');
    }
  }

  async function startOrStop(action: 'start' | 'stop') {
    setBusy(action);
    try {
      setStatus(action === 'start' ? await api.danmakuStart() : await api.danmakuStop());
      notify(action === 'start' ? '弹幕服务已启动' : '弹幕服务已停止', 'ok');
    } catch (err) {
      notify(err instanceof Error ? err.message : '操作失败', 'err');
    } finally {
      setBusy('');
    }
  }

  async function probe() {
    const title = probeTitle.trim();
    if (!title) {
      setProbeMsg('先填片名');
      return;
    }
    setBusy('probe');
    setProbeMsg('查询中…');
    setProbeItems([]);
    try {
      const r = await api.danmakuProbe({
        title, season: probeSeason, episode: probeEpisode,
      });
      if (!r.count) {
        setProbeMsg(r.matched
          ? `匹配到第 ${r.episode_id} 集，但这集没有弹幕`
          : `没匹配到：${r.reason || 'no_match'}`);
      } else {
        setProbeMsg(`匹配成功 · 共 ${r.count} 条（下面是最早的 10 条）`);
        setProbeItems([...r.items].sort((a, b) => a.time - b.time).slice(0, 10));
      }
    } catch (err) {
      setProbeMsg(err instanceof Error ? err.message : '查询失败');
    } finally {
      setBusy('');
    }
  }

  const badge = !status
    ? { cls: 'badge', text: '状态未知' }
    : status.external
      ? { cls: 'badge brand', text: '外部实例' }
      : status.running
        ? { cls: 'badge ok', text: '运行中' }
        : status.installed
          ? { cls: 'badge warn', text: '已安装 · 未运行' }
          : { cls: 'badge warn', text: '未安装' };

  return (
    <>
      <div className="page-head">
        <h1>弹幕</h1>
        <p className="page-desc">自托管 danmu_api · 网页浮层 + 官方 App 字幕轨</p>
      </div>

      <section className="card">
        <div className="card-title">
          组件状态
          <span className={badge.cls}>{badge.text}</span>
        </div>
        <p className="card-sub">
          网页端在官方播放页注入 canvas 浮层（自带开关和字号）；电视 / 手机 App
          端把弹幕写成 ASS 外挂字幕，字幕菜单里多一条「弹幕」。两者互不影响官方字幕，
          服务不可用时静默跳过。
        </p>
        <div className="pill-row">
          <span className="pill">端口 {status?.port ?? form.danmaku_port}</span>
          <span className="pill">地址 {status?.base || '—'}</span>
          <span className="pill">node {status?.node || '未检测到'}</span>
        </div>
        {installing && (
          <p className="small mt">
            正在安装：{status?.progress?.phase || '…'}（可离开本页，装完自动启动）
          </p>
        )}
        {status?.progress?.error && (
          <p className="small mt" style={{ color: 'var(--err)' }}>
            上次安装失败：{status.progress.error}
          </p>
        )}
        <div className="row mt">
          <button className="btn primary sm" disabled={!!busy || installing}
                  onClick={() => void install()}>
            {busy === 'install' ? '提交中…' : status?.installed ? '重装 / 更新组件' : '下载安装组件'}
          </button>
          <button className="btn sm" disabled={!!busy || !status?.installed || status.running}
                  onClick={() => void startOrStop('start')}>
            启动
          </button>
          <button className="btn sm" disabled={!!busy || !status?.running}
                  onClick={() => void startOrStop('stop')}>
            停止
          </button>
          <button className="btn ghost sm" onClick={() => void loadStatus()}>
            刷新状态
          </button>
        </div>
        {status?.log && (
          <div className="mt">
            <label className="field">最近日志</label>
            <pre className="log-box">{status.log}</pre>
          </div>
        )}
      </section>

      <section className="card">
        <div className="card-title">开关</div>
        <div className="row">
          <label className="switch">
            <input type="checkbox" checked={!!form.danmaku_enabled}
                   onChange={(e) => set('danmaku_enabled', e.target.checked)} />
            <span className="slider" />
          </label>
          <span>
            <b>启用弹幕</b>
            <span className="small" style={{ display: 'block' }}>
              总开关：关掉后播放页不注入浮层，App 也不再下发弹幕字幕轨（服务进程可以留着）
            </span>
          </span>
        </div>
        <div className="divider" />
        <div className="row">
          <label className="switch">
            <input type="checkbox" checked={!!form.danmaku_autostart}
                   onChange={(e) => set('danmaku_autostart', e.target.checked)} />
            <span className="slider" />
          </label>
          <span>
            <b>随服务自动启动</b>
            <span className="small" style={{ display: 'block' }}>
              NAS 开机 / 扩展重启时自动拉起 danmu_api 子进程，不用每次手动点启动
            </span>
          </span>
        </div>
        <div className="divider" />
        <div className="row">
          <label className="switch">
            <input type="checkbox" checked={!!form.danmaku_native_sub}
                   onChange={(e) => set('danmaku_native_sub', e.target.checked)} />
            <span className="slider" />
          </label>
          <span>
            <b>官方 App 内显示（ASS 字幕轨）</b>
            <span className="small" style={{ display: 'block' }}>
              电视 / 手机端多一条「弹幕」字幕；官方已有字幕时不抢，保留你的原选择
            </span>
          </span>
        </div>
      </section>

      <section className="card">
        <div className="card-title">参数</div>
        <div className="grid">
          <div>
            <label className="field">外部实例地址（可选）</label>
            <input type="text" value={base} autoComplete="off"
                   placeholder="留空 = 用本机自装组件"
                   onChange={(e) => setBase(e.target.value)} />
          </div>
          <div>
            <label className="field">本机端口（1024 – 65535）</label>
            <input type="number" min="1024" max="65535" value={form.danmaku_port}
                   onChange={(e) => set('danmaku_port', Number(e.target.value))} />
          </div>
          <div>
            <label className="field">App 弹幕字号（16 – 72）</label>
            <input type="number" min="16" max="72" value={form.danmaku_font_size}
                   onChange={(e) => set('danmaku_font_size', Number(e.target.value))} />
          </div>
          <div>
            <label className="field">字幕轨时间偏移（秒，可负）</label>
            <input type="number" step="0.5" min="-600" max="600"
                   value={form.danmaku_sub_offset}
                   onChange={(e) => set('danmaku_sub_offset', Number(e.target.value))} />
          </div>
        </div>
        <p className="hint">
          网页浮层的字号、透明度、屏蔽词在播放页浮层里单独调，这里只影响 App 字幕轨。
          偏移是「弹幕比画面早/晚」时用的：填负数让弹幕更早出现。
        </p>
        <div className="row end mt">
          <button className="btn primary" disabled={saving} onClick={() => void save()}>
            {saving ? '保存中…' : '保存设置'}
          </button>
        </div>
      </section>

      <section className="card">
        <div className="card-title">试取一条</div>
        <p className="card-sub">
          按片名 + 季集直接查一次弹幕，用来确认「片名 → 弹幕库」这条链通不通，
          不用真去播一遍。
        </p>
        <div className="grid">
          <div>
            <label className="field">片名</label>
            <input type="text" value={probeTitle} autoComplete="off"
                   placeholder="例如：甄嬛传"
                   onChange={(e) => setProbeTitle(e.target.value)} />
          </div>
          <div>
            <label className="field">季</label>
            <input type="number" min="0" max="99" value={probeSeason}
                   onChange={(e) => setProbeSeason(Number(e.target.value))} />
          </div>
          <div>
            <label className="field">集</label>
            <input type="number" min="0" max="9999" value={probeEpisode}
                   onChange={(e) => setProbeEpisode(Number(e.target.value))} />
          </div>
        </div>
        <div className="row mt">
          <button className="btn sm" disabled={busy === 'probe'} onClick={() => void probe()}>
            {busy === 'probe' ? '查询中…' : '查一次'}
          </button>
          {probeMsg && <span className="small">{probeMsg}</span>}
        </div>
        {probeItems.length > 0 && (
          <div className="mt">
            <pre className="log-box">
              {probeItems
                .map((item) => `${item.time.toFixed(2)}s  ${item.text}`)
                .join('\n')}
            </pre>
          </div>
        )}
      </section>
    </>
  );
}
