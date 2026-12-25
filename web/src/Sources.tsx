import { useEffect, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import {
  api,
  type Bootstrap,
  type NasEntry,
  type NasFileContent,
  type NasListing,
  type ProbeResult,
  type Source,
} from './api';
import type { Notify } from './App';

interface Props {
  boot: Bootstrap;
  refresh: () => Promise<void>;
  notify: Notify;
}

type Action = 'enable' | 'disable' | 'delete';

function fileSize(bytes: number) {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${Math.max(1, Math.round(bytes / 1024))} KB`;
  return `${(bytes / 1024 / 1024).toFixed(1)} MB`;
}

function FolderIcon() {
  return (
    <svg viewBox="0 0 24 24" width="17" height="17" aria-hidden="true">
      <path d="M3.5 7.5a2 2 0 0 1 2-2h4l1.7 2h7.3a2 2 0 0 1 2 2v7a2 2 0 0 1-2 2h-13a2 2 0 0 1-2-2z" />
    </svg>
  );
}

function FileIcon() {
  return (
    <svg viewBox="0 0 24 24" width="17" height="17" aria-hidden="true">
      <path d="M6.5 3.5h7l4 4v13h-11z" />
      <path d="M13.5 3.5v4h4" />
    </svg>
  );
}

function rootLabel(root: string, index: number, total: number): string {
  if (/^\/(vol|volume)\d+$/.test(root)) {
    return index === 0 ? '我的文件' : `存储卷 ${index + 1}`;
  }
  if (root === '/mnt' || root === '/media') return '外接存储';
  if (root === '/home') return '主目录';
  return total === 1 ? '我的文件' : root;
}

function NasFilePicker({
  kind,
  onClose,
  onPick,
}: {
  kind: 'js' | 'py';
  onClose: () => void;
  onPick: (file: NasFileContent) => void | Promise<void>;
}) {
  const [listing, setListing] = useState<NasListing | null>(null);
  const [pathInput, setPathInput] = useState('');
  const [loading, setLoading] = useState(true);
  const [picking, setPicking] = useState('');
  const [selected, setSelected] = useState('');
  const [error, setError] = useState('');

  async function open(path: string) {
    setLoading(true);
    setError('');
    setSelected('');
    try {
      const data = await api.nasList(path, kind);
      setListing(data);
      setPathInput(data.path);
    } catch (err) {
      setError(err instanceof Error ? err.message : '读取 NAS 目录失败');
    } finally {
      setLoading(false);
    }
  }

  useEffect(() => {
    void open('');
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [kind]);

  async function choose(entry: NasEntry) {
    if (entry.is_dir) {
      await open(entry.path);
      return;
    }
    setPicking(entry.path);
    setError('');
    try {
      const file = await api.nasRead(entry.path);
      await onPick(file);
      onClose();
    } catch (err) {
      setError(err instanceof Error ? err.message : '读取 NAS 文件失败');
    } finally {
      setPicking('');
    }
  }

  const activeEntry = listing?.entries.find((e) => e.path === selected);
  function confirm() {
    if (activeEntry) void choose(activeEntry);
  }

  const suffix = kind === 'js' ? '.js / .mjs / .txt' : '.py / .txt';
  const roots = listing?.roots || [];
  // 挂到 body：卡片有 backdrop-filter，会成为 fixed 后代的包含块，导致弹窗跟着页面滚动。
  return createPortal(
    <div className="modal-overlay" onClick={onClose}>
      <div
        className="modal nas-modal" role="dialog" aria-modal="true"
        aria-label={`从 NAS 选择 ${kind === 'js' ? '.js' : '.py'} 文件`}
        onClick={(e) => e.stopPropagation()}
      >
        <div className="nas-dialog-head">
          <span>请选择 {kind === 'js' ? '.js' : '.py'} 文件</span>
          <button type="button" className="nas-close" aria-label="关闭" onClick={onClose}>
            <svg viewBox="0 0 24 24" width="16" height="16" aria-hidden="true">
              <path d="M6 6l12 12M18 6L6 18" fill="none" stroke="currentColor"
                    strokeWidth="1.8" strokeLinecap="round" />
            </svg>
          </button>
        </div>
        <div className="nas-dialog-body">
          <aside className="nas-side" aria-label="存储位置">
            {roots.map((root, i) => {
              const active = listing?.path === root
                || !!listing?.path?.startsWith(`${root}/`);
              return (
                <button
                  key={root} type="button"
                  className={`nas-side-item ${active ? 'active' : ''}`}
                  aria-current={active ? 'true' : undefined}
                  title={root}
                  onClick={() => void open(root)}
                >
                  {rootLabel(root, i, roots.length)}
                </button>
              );
            })}
          </aside>
          <div className="nas-main">
            <div className="nas-toolbar">
              <button
                className="btn sm ghost" type="button"
                disabled={!listing || listing.path === '' || listing.path === listing.parent}
                onClick={() => void open(listing?.parent || '')}
              >
                上一级
              </button>
              <input
                className="nas-path-input" type="text" value={pathInput}
                placeholder="输入 NAS 路径，例如 /vol1/1000/..."
                aria-label="NAS 路径"
                onChange={(e) => setPathInput(e.target.value)}
                onKeyDown={(e) => {
                  if (e.key === 'Enter') {
                    e.preventDefault();
                    void open(pathInput.trim());
                  }
                }}
              />
              <button className="btn sm ghost" type="button"
                      onClick={() => void open(pathInput.trim())}>
                前往
              </button>
            </div>
            {error && <div className="nas-error" role="alert">{error}</div>}
            <div className="nas-list" aria-busy={loading}>
              {loading ? (
                <div className="nas-empty">正在读取目录…</div>
              ) : !listing || listing.entries.length === 0 ? (
                <div className="nas-empty">
                  {listing?.path ? '这个目录里没有可用的文件或子目录' : '没有可浏览的 NAS 存储卷'}
                </div>
              ) : (
                listing.entries.map((entry) => (
                  <button
                    key={entry.path} type="button"
                    className={`nas-row ${selected === entry.path ? 'selected' : ''}`}
                    disabled={picking === entry.path}
                    aria-pressed={selected === entry.path}
                    onClick={() => setSelected(entry.path)}
                    onDoubleClick={() => void choose(entry)}
                  >
                    <span className="nas-arrow">{entry.is_dir ? '›' : ''}</span>
                    <span className={`nas-ico ${entry.is_dir ? 'folder' : ''}`}>
                      {entry.is_dir ? <FolderIcon /> : <FileIcon />}
                    </span>
                    <span className="nas-name" title={entry.name}>{entry.name}</span>
                    <span className="nas-meta">
                      {entry.is_dir ? '' : picking === entry.path
                        ? '读取中…' : fileSize(entry.size)}
                    </span>
                  </button>
                ))
              )}
            </div>
            {listing?.truncated && (
              <p className="hint">目录项过多，仅显示前 2000 项，可直接输入路径前往。</p>
            )}
          </div>
        </div>
        <div className="nas-dialog-foot">
          <span className="nas-current mono" title={listing?.path || ''}>
            {listing?.path || 'NAS 存储卷'} · 支持 {suffix}
          </span>
          <div className="nas-foot-btns">
            <button className="btn" type="button" onClick={onClose}>取消</button>
            <button className="btn primary" type="button"
                    disabled={!activeEntry || picking === activeEntry.path}
                    onClick={confirm}>
              {picking ? '读取中…' : '选择'}
            </button>
          </div>
        </div>
      </div>
    </div>,
    document.body,
  );
}

export default function SourcesPage({ boot, refresh, notify }: Props) {
  const [selected, setSelected] = useState<Set<string>>(new Set());
  const [probe, setProbe] = useState<Record<string, ProbeResult>>({});
  const [showAdd, setShowAdd] = useState(false);
  const [showHg, setShowHg] = useState(false);
  const [showJs, setShowJs] = useState(false);
  const [showPy, setShowPy] = useState(false);
  const [showProbe, setShowProbe] = useState(false);
  const [nasPicker, setNasPicker] = useState<'js' | 'py' | null>(null);
  const [keyword, setKeyword] = useState('');
  const [busy, setBusy] = useState('');
  const [form, setForm] = useState({ name: '', key: '', api: '', detail: '' });
  const [hgForm, setHgForm] = useState({ name: '', api: '', token: '', remote: '' });
  const [hgRemotes, setHgRemotes] = useState<{ id: string; name: string; active: boolean; error: string }[]>([]);
  const [jsForm, setJsForm] = useState({ name: '', rule: '' });
  const [pyForm, setPyForm] = useState({ name: '', code: '' });
  const jsFileRef = useRef<HTMLInputElement | null>(null);
  const pyFileRef = useRef<HTMLInputElement | null>(null);
  const [editLoading, setEditLoading] = useState(false);
  const [editing, setEditing] = useState<{
    id: string; name: string; key: string; api: string; detail: string;
    kind: string; rule: string; code: string;
  } | null>(null);

  useEffect(() => {
    const valid = new Set(boot.sources.map((s) => s.id));
    setSelected((prev) => new Set([...prev].filter((id) => valid.has(id))));
  }, [boot]);

  async function run(key: string, task: () => Promise<void>) {
    setBusy(key);
    try {
      await task();
    } catch (err) {
      notify(err instanceof Error ? err.message : '操作失败', 'err');
    } finally {
      setBusy('');
    }
  }

  function toggleSelect(id: string) {
    setSelected((prev) => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  }

  function toggleAll() {
    setSelected((prev) =>
      prev.size === boot.sources.length
        ? new Set()
        : new Set(boot.sources.map((s) => s.id)),
    );
  }

  async function batch(action: Action) {
    if (!selected.size) {
      notify('请先选择视频源', 'err');
      return;
    }
    if (action === 'delete'
      && !window.confirm(`确定删除选中的 ${selected.size} 个视频源？`)) return;
    await run(`batch-${action}`, async () => {
      const result = await api.batchSources([...selected], action);
      notify(`已${action === 'delete' ? '删除' : action === 'enable' ? '启用' : '禁用'} ${result.changed} 个视频源`, 'ok');
      setSelected(new Set());
      await refresh();
    });
  }

  async function doProbe() {
    const word = keyword.trim();
    if (!word) {
      notify('请输入检测关键词', 'err');
      return;
    }
    await run('probe', async () => {
      const ids = selected.size ? [...selected] : [];
      const result = await api.probeSources(ids, word);
      setProbe((prev) => {
        const next = { ...prev };
        result.results.forEach((r) => { next[r.id] = r; });
        return next;
      });
      const ok = result.results.filter((r) => r.ok).length;
      const tail = result.timed_out ? `，${result.timed_out} 个超时未检测` : '';
      notify(`检测完成：${ok}/${result.done} 个可用${tail}（${result.elapsed_ms} ms）`, 'ok');
      setShowProbe(false);
    });
  }

  async function toggleOne(id: string, enabled: boolean) {
    await run(`toggle-${id}`, async () => {
      await api.updateSource(id, { enabled });
      await refresh();
    });
  }

  async function removeOne(id: string, name: string) {
    if (!window.confirm(`确定删除「${name}」？`)) return;
    await run(`del-${id}`, async () => {
      await api.deleteSource(id);
      notify('已删除', 'ok');
      await refresh();
    });
  }

  async function doAdd() {
    await run('add', async () => {
      if (!form.api.trim()) throw new Error('请填写 API 地址');
      await api.addSource({
        name: form.name.trim(), key: form.key.trim(),
        api: form.api.trim(), detail: form.detail.trim(),
      });
      setForm({ name: '', key: '', api: '', detail: '' });
      setShowAdd(false);
      notify('视频源已添加，默认未启用', 'ok');
      await refresh();
    });
  }

  async function loadHgRemotes() {
    await run('hg-remotes', async () => {
      const endpoint = hgForm.api.trim();
      if (!endpoint) throw new Error('请先填写红果服务地址');
      const result = await api.hongguoRemoteSources(endpoint, hgForm.token.trim());
      setHgRemotes(result.sources);
      const act = result.sources.find((s) => s.active);
      if (act && !hgForm.name.trim()) {
        setHgForm((f) => ({ ...f, name: act.name }));
      }
      notify(`已获取 ${result.sources.length} 个数据源（当前启用：${result.health.active || '默认'}）`, 'ok');
    });
  }

  async function doAddHg() {
    await run('add-hg', async () => {
      const endpoint = hgForm.api.trim();
      if (!endpoint) throw new Error('请填写红果服务地址');
      const result = await api.addHongguoSource({
        name: hgForm.name.trim(), api: endpoint, token: hgForm.token.trim(),
        remote: hgForm.remote.trim() || undefined,
      });
      setHgForm({ name: '', api: '', token: '', remote: '' });
      setHgRemotes([]);
      setShowHg(false);
      notify(`红果服务已录入（v${result.probe.version || '?'}，当前源 ${result.probe.active || '默认'}），已启用`, 'ok');
      await refresh();
    });
  }

  async function loadJsFile(file: File) {
    if (file.size > 400_000) {
      notify(`脚本文件过大（${Math.ceil(file.size / 1024)} KB，上限 400 KB）`, 'err');
      return;
    }
    let text = '';
    try {
      text = await file.text();
    } catch {
      notify(`读取 ${file.name} 失败`, 'err');
      return;
    }
    if (!text.trim()) {
      notify(`${file.name} 内容为空`, 'err');
      return;
    }
    setJsForm((f) => ({
      name: f.name.trim() ? f.name : file.name.replace(/\.(js|txt)$/i, ''),
      rule: text,
    }));
    notify(`已载入 ${file.name}（${Math.max(1, Math.round(text.length / 1024))} KB）`, 'ok');
  }

  async function doAddJs() {
    await run('add-js', async () => {
      const rule = jsForm.rule.trim();
      if (!rule) throw new Error('请粘贴或上传 .js 源内容');
      const result = await api.addDrpySource({
        name: jsForm.name.trim(), rule,
      });
      setJsForm({ name: '', rule: '' });
      setShowJs(false);
      notify(`JS 源已录入（${result.probe.title || result.source.name}，`
        + `${result.probe.classes} 个分类），已启用`, 'ok');
      await refresh();
    });
  }

  async function loadPyFile(file: File) {
    if (file.size > 400_000) {
      notify(`源文件过大（${Math.ceil(file.size / 1024)} KB，上限 400 KB）`, 'err');
      return;
    }
    let text = '';
    try {
      text = await file.text();
    } catch {
      notify(`读取 ${file.name} 失败`, 'err');
      return;
    }
    if (!text.trim()) {
      notify(`${file.name} 内容为空`, 'err');
      return;
    }
    setPyForm((f) => ({
      name: f.name.trim() ? f.name : file.name.replace(/\.(py|txt)$/i, ''),
      code: text,
    }));
    notify(`已载入 ${file.name}（${Math.max(1, Math.round(text.length / 1024))} KB）`, 'ok');
  }

  async function doAddPy() {
    await run('add-py', async () => {
      const code = pyForm.code.trim();
      if (!code) throw new Error('请粘贴或上传 .py 源内容');
      const result = await api.addPySource({
        name: pyForm.name.trim(), code,
      });
      setPyForm({ name: '', code: '' });
      setShowPy(false);
      notify(`Python 源已录入（${result.probe.title || result.source.name}，`
        + `${result.probe.classes} 个分类），已启用`, 'ok');
      await refresh();
    });
  }

  function loadFromNas(kind: 'js' | 'py', file: NasFileContent) {
    if (kind === 'js') {
      setJsForm((f) => ({
        name: f.name.trim() ? f.name : file.name.replace(/\.(js|mjs|txt)$/i, ''),
        rule: file.text,
      }));
    } else {
      setPyForm((f) => ({
        name: f.name.trim() ? f.name : file.name.replace(/\.(py|txt)$/i, ''),
        code: file.text,
      }));
    }
    notify(`已从 NAS 载入 ${file.name}（${Math.max(1, Math.round(file.size / 1024))} KB）`, 'ok');
  }

  function openEdit(s: Source) {
    const kind = s.kind || 'maccms';
    setEditing({
      id: s.id, name: s.name, key: s.key || '',
      api: s.api, detail: s.detail || '', kind, rule: '', code: '',
    });
    if (kind !== 'drpy' && kind !== 'py') return;
    // 列表接口不再带正文，编辑时单独取一次。
    setEditLoading(true);
    void api.sourceContent(s.id)
      .then((res) => setEditing((cur) => (cur && cur.id === s.id
        ? { ...cur, rule: res.kind === 'drpy' ? res.text : cur.rule,
            code: res.kind === 'py' ? res.text : cur.code }
        : cur)))
      .catch((err) => notify(err instanceof Error ? err.message : '读取源内容失败', 'err'))
      .finally(() => setEditLoading(false));
  }

  async function doSaveEdit() {
    if (!editing) return;
    await run('save-edit', async () => {
      // 不同来源类型改的东西不一样：JS 改规则、PY 改源码，host 由后端重新推导。
      const payload = editing.kind === 'drpy'
        ? { name: editing.name.trim(), rule: editing.rule }
        : editing.kind === 'py'
          ? { name: editing.name.trim(), code: editing.code }
          : editing.kind === 'hongguo'
            ? { name: editing.name.trim(), api: editing.api.trim() }
            : {
              name: editing.name.trim(), key: editing.key.trim(),
              api: editing.api.trim(), detail: editing.detail.trim(),
            };
      await api.updateSource(editing.id, payload);
      setEditing(null);
      notify('视频源已更新', 'ok');
      await refresh();
    });
  }

  const field = (key: keyof typeof form, label: string, placeholder: string) => (
    <div className="grow">
      <label className="field" htmlFor={`add-${String(key)}`}>{label}</label>
      <input
        id={`add-${String(key)}`}
        type="text" value={form[key]} placeholder={placeholder}
        onChange={(e) => setForm((f) => ({ ...f, [key]: e.target.value }))}
      />
    </div>
  );

  return (
    <>
      <div className="page-head">
        <h1>片源配置</h1>
        <p className="page-desc">
          管理已导入或手工添加的视频源；有效性检测只在点击时触发，不会自动探活。
        </p>
      </div>

      <section className="card">
        <div className="src-toolbar">
          <div className="src-toolbar-left">
            <h4 className="card-title" style={{ margin: 0 }}>视频源列表</h4>
            {boot.sources.length > 0 && (
              <label className="src-select-all">
                <input
                  className="check" type="checkbox"
                  checked={selected.size === boot.sources.length && selected.size > 0}
                  onChange={toggleAll}
                />
                全选
              </label>
            )}
            <span className="small">
              {selected.size ? `已选择 ${selected.size} / ${boot.sources.length}` : `共 ${boot.sources.length} 个`}
            </span>
          </div>
        </div>
        <div className="toolbar-actions">
          {selected.size > 0 && (
            <>
              <button className="btn sm success" disabled={busy === 'batch-enable'}
                      onClick={() => void batch('enable')}>批量启用</button>
              <button className="btn sm warning" disabled={busy === 'batch-disable'}
                      onClick={() => void batch('disable')}>批量禁用</button>
              <button className="btn sm danger" disabled={busy === 'batch-delete'}
                      onClick={() => void batch('delete')}>批量删除</button>
            </>
          )}
          <button className="btn sm info"
                  onClick={() => { setKeyword(''); setShowProbe(true); }}>
            有效性检测
          </button>
          <button className="btn sm primary" onClick={() => setShowAdd(true)}>
            添加视频源
          </button>
          <button className="btn sm info" onClick={() => setShowHg(true)}>
            添加红果服务
          </button>
          <button className="btn sm info" onClick={() => setShowJs(true)}>
            添加 JS 源
          </button>
          <button className="btn sm info" onClick={() => setShowPy(true)}>
            添加 Python 源
          </button>
          {selected.size === 0 && (
            <span className="small">勾选视频源后可进行批量操作</span>
          )}
        </div>

        {showProbe && createPortal(
          <div className="modal-overlay" onClick={() => setShowProbe(false)}>
            <div className="modal" onClick={(e) => e.stopPropagation()}>
              <div className="modal-title">视频源有效性检测</div>
              <p className="card-sub">请输入检测用的搜索关键词</p>
              <input
                type="text" value={keyword} placeholder="请输入搜索关键词"
                autoFocus onChange={(e) => setKeyword(e.target.value)}
                onKeyDown={(e) => { if (e.key === 'Enter') void doProbe(); }}
              />
              <div className="modal-actions">
                <span className="small">
                  {selected.size
                    ? `将检测选中的 ${selected.size} 个（最长 12 秒）`
                    : `将检测全部 ${boot.sources.length} 个（最长 12 秒）`}
                </span>
                <button className="btn ghost" onClick={() => setShowProbe(false)}>取消</button>
                <button className="btn primary" disabled={!keyword.trim() || busy === 'probe'}
                        onClick={() => void doProbe()}>
                  {busy === 'probe' ? '检测中…' : '开始检测'}
                </button>
              </div>
            </div>
          </div>,
          document.body,
        )}

        {showAdd && createPortal(
          <div className="modal-overlay" onClick={() => setShowAdd(false)}>
            <div className="modal" role="dialog" aria-modal="true"
                 aria-label="添加视频源" onClick={(e) => e.stopPropagation()}>
              <div className="modal-title">添加视频源</div>
              <p className="card-sub">填写苹果 CMS 采集接口信息，添加后默认未启用。</p>
              <div className="stack">
                <div className="row">
                  {field('name', '名称', '例如：示例资源')}
                  {field('key', 'KEY', '例如：example.com')}
                </div>
                <div className="row">
                  {field('api', 'API 地址', '苹果 CMS 采集接口')}
                  {field('detail', 'DETAIL 地址', '站点主页（可选）')}
                </div>
              </div>
              <div className="modal-actions">
                <span className="small" />
                <button className="btn ghost" type="button"
                        onClick={() => setShowAdd(false)}>取消</button>
                <button className="btn primary" type="button" disabled={busy === 'add'}
                        onClick={() => void doAdd()}>
                  {busy === 'add' ? '添加中…' : '添加'}
                </button>
              </div>
            </div>
          </div>,
          document.body,
        )}

        {showHg && createPortal(
          <div className="modal-overlay" onClick={() => setShowHg(false)}>
            <div className="modal" role="dialog" aria-modal="true"
                 aria-label="添加红果服务" onClick={(e) => e.stopPropagation()}>
              <div className="modal-title">添加红果服务</div>
              <p className="card-sub">
                填入自托管 hongguo-web 的地址（容器默认端口 8787）。
                录入后会先校验 <code>/health</code>，确认是红果服务才保存；
                保存后与普通片源一样参与搜索、详情、播放、账号授权，
                也能在「虚拟媒体库 → 片源映射」里按源 × 分类建库。
              </p>
              <div className="stack">
                <div className="row">
                  <div className="grow">
                    <label className="field" htmlFor="hg-api">服务地址</label>
                    <input id="hg-api" type="text" value={hgForm.api}
                           placeholder="http://192.168.1.10:8787"
                           onChange={(e) => setHgForm((f) => ({ ...f, api: e.target.value }))} />
                  </div>
                  <div className="grow">
                    <label className="field" htmlFor="hg-token">访问口令（TOKEN，可选）</label>
                    <input id="hg-token" type="text" value={hgForm.token}
                           placeholder="容器环境变量 TOKEN 的值"
                           onChange={(e) => setHgForm((f) => ({ ...f, token: e.target.value }))} />
                  </div>
                </div>
                <div className="row">
                  <div className="grow">
                    <label className="field" htmlFor="hg-name">名称（可选）</label>
                    <input id="hg-name" type="text" value={hgForm.name} placeholder="例如：红果短剧"
                           onChange={(e) => setHgForm((f) => ({ ...f, name: e.target.value }))} />
                  </div>
                </div>
                {hgRemotes.length > 0 && (
                  <div className="row">
                    <div className="grow">
                      <label className="field" htmlFor="hg-remote">数据源（可选，默认用服务的当前启用源）</label>
                      <select id="hg-remote" value={hgForm.remote}
                              onChange={(e) => setHgForm((f) => ({ ...f, remote: e.target.value }))}>
                        <option value="">跟随当前启用源</option>
                        {hgRemotes.map((s) => (
                          <option key={s.id} value={s.id}>
                            {s.name}{s.active ? '（当前启用）' : ''}{s.error ? '（异常）' : ''}
                          </option>
                        ))}
                      </select>
                    </div>
                  </div>
                )}
              </div>
              <div className="modal-actions">
                <span className="small" />
                <button className="btn ghost" type="button"
                        onClick={() => setShowHg(false)}>取消</button>
                <button className="btn" type="button" disabled={busy === 'hg-remotes'}
                        onClick={() => void loadHgRemotes()}>
                  {busy === 'hg-remotes' ? '获取中…' : '获取数据源'}
                </button>
                <button className="btn primary" type="button" disabled={busy === 'add-hg'}
                        onClick={() => void doAddHg()}>
                  {busy === 'add-hg' ? '校验中…' : '录入'}
                </button>
              </div>
            </div>
          </div>,
          document.body,
        )}

        {showJs && createPortal(
          <div className="modal-overlay" onClick={() => setShowJs(false)}>
            <div className="modal wide" role="dialog" aria-modal="true"
                 aria-label="添加 JS 源" onClick={(e) => e.stopPropagation()}>
              <div className="modal-title">添加 JS 源</div>
              <p className="card-sub">
                粘贴或上传 drpy2 单文件源（<code>var rule = {'{...}'}</code> 的 .js）全文。
                只解析规则对象并用 HTML 选择器抓取，不引入 Node、不执行 <code>lazy</code> 里的 JS；
                播放地址走内置的通用播放页解析。磁力源的链接是 <code>magnet:</code>，
                录入后能浏览但播不了，会明确提示。
              </p>
              <div className="stack">
                <div className="row">
                  <div className="grow">
                    <label className="field" htmlFor="js-name">名称（可选，默认取规则标题）</label>
                    <input id="js-name" type="text" value={jsForm.name} placeholder="例如：独播库"
                           onChange={(e) => setJsForm((f) => ({ ...f, name: e.target.value }))} />
                  </div>
                </div>
                <div>
                  <div className="row" style={{ justifyContent: 'space-between', alignItems: 'center' }}>
                    <label className="field" htmlFor="js-rule">规则内容</label>
                    <div className="row" style={{ gap: 8 }}>
                      <input
                        ref={jsFileRef} type="file" style={{ display: 'none' }}
                        accept=".js,.txt,text/javascript,application/javascript"
                        onChange={(e) => {
                          const file = e.target.files?.[0];
                          e.target.value = '';
                          if (file) void loadJsFile(file);
                        }}
                      />
                      <button className="btn sm ghost" type="button"
                              onClick={() => jsFileRef.current?.click()}>
                        选择 .js 文件
                      </button>
                      <button className="btn sm ghost" type="button"
                              onClick={() => setNasPicker('js')}>
                        从 NAS 选择
                      </button>
                      {jsForm.rule.trim() ? (
                        <button className="btn sm ghost" type="button"
                                onClick={() => setJsForm((f) => ({ ...f, rule: '' }))}>
                          清空
                        </button>
                      ) : null}
                    </div>
                  </div>
                  <textarea
                    id="js-rule" rows={10} value={jsForm.rule} spellCheck={false}
                    placeholder="var rule = { title: '...', host: 'https://...', ... }（也可以把 .js 文件直接拖进来）"
                    style={{ width: '100%', fontFamily: 'monospace', fontSize: 12 }}
                    onChange={(e) => setJsForm((f) => ({ ...f, rule: e.target.value }))}
                    onDragOver={(e) => e.preventDefault()}
                    onDrop={(e) => {
                      e.preventDefault();
                      const file = e.dataTransfer.files?.[0];
                      if (file) void loadJsFile(file);
                    }}
                  />
                  <p className="small">
                    {jsForm.rule.trim()
                      ? `已载入 ${jsForm.rule.length.toLocaleString()} 字符，可直接录入`
                      : '支持 .js / .txt，单文件上限 400 KB'}
                  </p>
                </div>
              </div>
              <div className="modal-actions">
                <span className="small" />
                <button className="btn ghost" type="button"
                        onClick={() => setShowJs(false)}>取消</button>
                <button className="btn primary" type="button" disabled={busy === 'add-js'}
                        onClick={() => void doAddJs()}>
                  {busy === 'add-js' ? '校验中…' : '录入'}
                </button>
              </div>
            </div>
          </div>,
          document.body,
        )}

        {showPy && createPortal(
          <div className="modal-overlay" onClick={() => setShowPy(false)}>
            <div className="modal wide" role="dialog" aria-modal="true"
                 aria-label="添加 Python 源" onClick={(e) => e.stopPropagation()}>
              <div className="modal-title">添加 Python 源</div>
              <p className="card-sub">
                粘贴或上传 Python 源全文：TVBox 的 <code>class Spider</code>，
                或简写的 <code>home(ctx)</code> / <code>category(...)</code> / <code>detail(...)</code> 风格，
                方法返回 JSON 字符串即可。源码存进本机配置，调用时在独立子进程
                里执行（超时直接终止），不会跑在服务进程内；分类 / 搜索 / 详情 /
                播放与其它片源一致，也参与账号授权和虚拟库映射。
              </p>
              <div className="stack">
                <div className="row">
                  <div className="grow">
                    <label className="field" htmlFor="py-name">名称（可选）</label>
                    <input id="py-name" type="text" value={pyForm.name} placeholder="例如：电影先生"
                           onChange={(e) => setPyForm((f) => ({ ...f, name: e.target.value }))} />
                  </div>
                </div>
                <div>
                  <div className="row" style={{ justifyContent: 'space-between', alignItems: 'center' }}>
                    <label className="field" htmlFor="py-code">源文件内容</label>
                    <div className="row" style={{ gap: 8 }}>
                      <input
                        ref={pyFileRef} type="file" style={{ display: 'none' }}
                        accept=".py,.txt,text/x-python"
                        onChange={(e) => {
                          const file = e.target.files?.[0];
                          e.target.value = '';
                          if (file) void loadPyFile(file);
                        }}
                      />
                      <button className="btn sm ghost" type="button"
                              onClick={() => pyFileRef.current?.click()}>
                        选择 .py 文件
                      </button>
                      <button className="btn sm ghost" type="button"
                              onClick={() => setNasPicker('py')}>
                        从 NAS 选择
                      </button>
                      {pyForm.code.trim() ? (
                        <button className="btn sm ghost" type="button"
                                onClick={() => setPyForm((f) => ({ ...f, code: '' }))}>
                          清空
                        </button>
                      ) : null}
                    </div>
                  </div>
                  <textarea
                    id="py-code" rows={10} value={pyForm.code} spellCheck={false}
                    placeholder="class Spider(object): ...（也可以把 .py 文件直接拖进来）"
                    style={{ width: '100%', fontFamily: 'monospace', fontSize: 12 }}
                    onChange={(e) => setPyForm((f) => ({ ...f, code: e.target.value }))}
                    onDragOver={(e) => e.preventDefault()}
                    onDrop={(e) => {
                      e.preventDefault();
                      const file = e.dataTransfer.files?.[0];
                      if (file) void loadPyFile(file);
                    }}
                  />
                  <p className="small">
                    {pyForm.code.trim()
                      ? `已载入 ${pyForm.code.length.toLocaleString()} 字符，可直接录入`
                      : '支持 .py / .txt，单文件上限 400 KB'}
                  </p>
                </div>
              </div>
              <div className="modal-actions">
                <span className="small" />
                <button className="btn ghost" type="button"
                        onClick={() => setShowPy(false)}>取消</button>
                <button className="btn primary" type="button" disabled={busy === 'add-py'}
                        onClick={() => void doAddPy()}>
                  {busy === 'add-py' ? '校验中…' : '录入'}
                </button>
              </div>
            </div>
          </div>,
          document.body,
        )}

        {editing && createPortal(
          <div className="modal-overlay" onClick={() => setEditing(null)}>
            <div className={`modal ${editing.kind === 'drpy' || editing.kind === 'py' ? 'wide' : ''}`}
                 onClick={(e) => e.stopPropagation()}>
              <div className="modal-title">
                编辑{editing.kind === 'drpy' ? ' JS 源'
                  : editing.kind === 'py' ? ' Python 源'
                    : editing.kind === 'hongguo' ? '红果服务' : '视频源'}
              </div>
              <p className="card-sub">
                {editing.kind === 'drpy'
                  ? '保存后按新规则重新解析站点地址并立即生效；该源的 ID 不变，已授权的账号与虚拟库映射不受影响。'
                  : editing.kind === 'py'
                    ? '保存后按新源码重新推导站点地址并立即生效；该源的 ID 不变，已授权的账号与虚拟库映射不受影响。'
                    : editing.kind === 'hongguo'
                      ? '改完保存即时生效；该源的 ID 不会随之变化。'
                      : '改完保存即时生效。仅改名称/KEY/DETAIL 时不影响已授权关系；API 地址可改，但该源的 ID 不会随之变化。'}
              </p>
              <div className="stack">
                <div>
                  <label className="field" htmlFor="edit-name">名称</label>
                  <input id="edit-name" type="text" value={editing.name}
                         onChange={(e) => setEditing({ ...editing, name: e.target.value })} />
                </div>

                {editing.kind === 'drpy' && (
                  <div>
                    <label className="field" htmlFor="edit-rule">规则内容（var rule = &#123;...&#125;）</label>
                    <textarea
                      id="edit-rule"
                      className="code-editor" rows={14} spellCheck={false}
                      value={editing.rule} disabled={editLoading}
                      placeholder={editLoading ? '正在读取规则…' : "var rule = { title: '', host: 'https://...', ... }"}
                      onChange={(e) => setEditing({ ...editing, rule: e.target.value })}
                    />
                    <p className="hint">
                      {editing.rule.trim()
                        ? `${editing.rule.length.toLocaleString()} 字符 · 单文件上限 400 KB`
                        : '规则不能为空'}
                    </p>
                  </div>
                )}

                {editing.kind === 'py' && (
                  <div>
                    <label className="field" htmlFor="edit-code">源码内容（class Spider）</label>
                    <textarea
                      id="edit-code"
                      className="code-editor" rows={14} spellCheck={false}
                      value={editing.code} disabled={editLoading}
                      placeholder={editLoading ? '正在读取源码…' : "class Spider(object): ... 或 home(ctx) / category(...) 简写风格"}
                      onChange={(e) => setEditing({ ...editing, code: e.target.value })}
                    />
                    <p className="hint">
                      {editing.code.trim()
                        ? `${editing.code.length.toLocaleString()} 字符 · 单文件上限 400 KB`
                        : '源码不能为空'}
                    </p>
                  </div>
                )}

                {editing.kind === 'hongguo' && (
                  <div>
                    <label className="field" htmlFor="edit-hg-api">服务地址</label>
                    <input id="edit-hg-api" type="text" value={editing.api}
                           onChange={(e) => setEditing({ ...editing, api: e.target.value })} />
                    <p className="hint">hongguo-web 的部署地址，例如 http://192.168.1.9:8787</p>
                  </div>
                )}

                {(editing.kind === 'maccms' || !editing.kind) && (
                  <>
                    <div>
                      <label className="field" htmlFor="edit-key">KEY</label>
                      <input id="edit-key" type="text" value={editing.key}
                             onChange={(e) => setEditing({ ...editing, key: e.target.value })} />
                    </div>
                    <div>
                      <label className="field" htmlFor="edit-api">API 地址</label>
                      <input id="edit-api" type="text" value={editing.api}
                             onChange={(e) => setEditing({ ...editing, api: e.target.value })} />
                    </div>
                    <div>
                      <label className="field" htmlFor="edit-detail">DETAIL 地址（可选）</label>
                      <input id="edit-detail" type="text" value={editing.detail}
                             onChange={(e) => setEditing({ ...editing, detail: e.target.value })} />
                    </div>
                  </>
                )}
              </div>
              <div className="modal-actions">
                <span className="small mono">{editing.id}</span>
                <button className="btn ghost" onClick={() => setEditing(null)}>取消</button>
                <button className="btn primary"
                        disabled={busy === 'save-edit' || editLoading || (
                          editing.kind === 'drpy' ? !editing.rule.trim()
                            : editing.kind === 'py' ? !editing.code.trim()
                              : !editing.api.trim())}
                        onClick={() => void doSaveEdit()}>
                  {busy === 'save-edit' ? '保存中…' : '保存'}
                </button>
              </div>
            </div>
          </div>,
          document.body,
        )}

        {nasPicker && (
          <NasFilePicker
            kind={nasPicker}
            onClose={() => setNasPicker(null)}
            onPick={(file) => loadFromNas(nasPicker, file)}
          />
        )}

        {boot.sources.length === 0 ? (
          <div className="empty mt">
            <div className="empty-icon">▦</div>
            <h2>暂无视频源</h2>
            <p>前往「订阅配置」拉取一份配置，或点击上方「添加视频源」手动添加。</p>
          </div>
        ) : (
          <div className="src-grid mt">
            {boot.sources.map((s) => {
              const result = probe[s.id];
              const kind = s.kind === 'hongguo' ? '红果'
                : s.kind === 'drpy' ? 'JS'
                  : s.kind === 'py' ? 'PY' : 'CMS';
              const kindTip = s.kind === 'hongguo'
                ? (s.version ? `hongguo-web v${s.version}` : '自托管红果服务')
                : s.kind === 'drpy' ? 'drpy2 单文件 JS 源'
                  : s.kind === 'py' ? 'TVBox Python 源（class Spider）' : '苹果 CMS 采集接口';
              const picked = selected.has(s.id);
              return (
                <article
                  key={s.id}
                  className="src-card"
                  data-off={s.enabled ? 'false' : 'true'}
                  data-selected={picked ? 'true' : 'false'}
                >
                  <header className="src-card-head">
                    <input
                      className="check" type="checkbox" checked={picked}
                      aria-label={`选择 ${s.name}`}
                      onChange={() => toggleSelect(s.id)}
                    />
                    <div className="src-card-title">
                      <span className="src-card-name" title={s.name}>{s.name}</span>
                      <span className="src-kind" data-kind={s.kind || 'maccms'}
                            title={kindTip}>{kind}</span>
                    </div>
                    <span className={`badge ${s.enabled ? 'ok' : 'warn'}`}>
                      {s.enabled ? '启用中' : '已禁用'}
                    </span>
                  </header>

                  <div className="src-card-body">
                    <div className="src-line">
                      <span className="src-line-k">API</span>
                      <code title={s.api}>{s.api}</code>
                    </div>
                    {s.detail && (
                      <div className="src-line">
                        <span className="src-line-k">DETAIL</span>
                        <code title={s.detail}>{s.detail}</code>
                      </div>
                    )}
                    {s.key && (
                      <div className="src-line">
                        <span className="src-line-k">KEY</span>
                        <code>{s.key}</code>
                      </div>
                    )}
                  </div>

                  <footer className="src-card-foot">
                    <span className="src-valid">
                      {!result ? <span className="small">有效性未检测</span>
                        : result.ok
                          ? <span className="badge ok">{result.count} 条 · {result.elapsed_ms ?? 0}ms</span>
                          : <span className="badge danger">不可用</span>}
                    </span>
                    <div className="src-actions">
                      <button className="btn sm ghost"
                              onClick={() => openEdit(s)}>编辑</button>
                      <button className="btn sm" disabled={busy === `toggle-${s.id}`}
                              onClick={() => void toggleOne(s.id, !s.enabled)}>
                        {s.enabled ? '禁用' : '启用'}
                      </button>
                      <button className="btn sm danger"
                              onClick={() => void removeOne(s.id, s.name)}>删除</button>
                    </div>
                  </footer>
                </article>
              );
            })}
          </div>
        )}
      </section>

      <section className="card">
        <div className="card-title">统计</div>
        <div className="pill-row mt">
          <span className="badge">共 {boot.sources_total} 个视频源</span>
          <span className="badge ok">启用 {boot.sources_enabled} 个</span>
          {boot.sources.some((s) => s.adult) && (
            <span className="pill">特殊标记 {boot.sources.filter((s) => s.adult).length} 个（默认禁用）</span>
          )}
          <span className="pill">来源：订阅 / 手动</span>
          <span className="pill">参与搜索上限 {boot.config.enabled_limit}</span>
        </div>
        <p className="hint">
          订阅配置页的全量拉取会替换订阅来源的源，手工添加的源始终保留。
          搜索使用固定并发与总预算，源较多时可在「搜索播放」页调整。
        </p>
      </section>
    </>
  );
}
