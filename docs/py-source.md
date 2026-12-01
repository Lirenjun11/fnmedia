# Python 源（TVBox `class Spider`）

「片源配置 → 添加 Python 源」可以直接粘贴 TVBox 生态里的单文件 Python 源：
一个 `.py`，里面一个 `class Spider`，方法按 TVBox 约定返回 **JSON 字符串**
（例如 `详情` 用的 `电影先生.py`）。

## 录入与校验

| 步骤 | 行为 |
|---|---|
| 粘贴 / 上传 | 单文件上限 400 KB，`.py` / `.txt` 均可 |
| 静态校验 | 源码里必须出现 `class Spider` |
| 动态校验 | 在子进程里跑一次 `homeContent(True)`，能拿到分类（或首页列表非空）才允许录入 |
| 落库 | 源码整段存进 `state/config.json` 的 `sources[].code`，`kind = py`；同一份源码永远得到同一个 id（`py_` + md5 前 10 位），重复录入会被拒绝 |

录入后与苹果 CMS 源、drpy JS 源、红果服务完全同权：参与搜索、分类翻页、
详情、播放、账号授权与虚拟库「按源 × 分类」建库。

## 执行方式

不在 uvicorn 进程里 `exec`。每次调用起一个一次性子进程
（`proxy/pysrc_worker.py`），用 stdin 送 `{code, method, args}`，读 stdout 上
`@@FNMEDIA@@{...}` 标记行取结果；超时直接 kill。

| 项 | 值 |
|---|---|
| 分类 / 列表 / 播放解析 | 15 秒 |
| 搜索 | 12 秒（受多源搜索总预算 `SEARCH_HARD_LIMIT` 约束） |
| 详情 | 20 秒 |
| 并发子进程 | 4 个 |

这样做的原因很直白：源是第三方代码，死循环或 `sys.exit` 不能把整个插件带走；
代价是每次调用多 80~200ms 进程启动开销。

源自己 `print` 的调试信息不会污染结果（只认最后一行标记）；`from base.spider
import Spider` 缺失时执行器会注入一个空基类兜底；没有 `requests` 时源自己
退回 `urllib`（打包环境不装 `requests`）。

## 方法映射

| Spider 方法 | 本项目用途 |
|---|---|
| `homeContent(filter)` | 分类列表（`class`）；首页无分类时用 `homeVideoContent` 判活 |
| `categoryContent(tid, pg, filter, extend)` | 分类翻页；`pagecount` / `total` 有就用作总数，没有按首屏条数估 |
| `searchContent(key, quick, pg)` | 搜索 |
| `detailContent(ids)` | 详情 + `vod_play_from` / `vod_play_url` 解析成线路表（复用苹果 CMS 的 `$$$` / `#` / `$` 规则） |
| `playerContent(flag, id)` | 起播前把播放页换成直链；`parse=0` 直接用返回的 `url` |

不被调用：`localProxy`（官方客户端专用）、`manualVideoCheck`、`isVideoFormat`。

## 已知边界

1. **`parse=1`（需要客户端 VIP 解析器）**：服务端没有解析器。若返回的 `url`
   本身就是 `m3u8/mp4` 直链照样能用；只是分享页时返回空，起播会报明确错误，
   而不是把 HTML 当清单去解析。
2. **播放页的 `header`（UA / Referer）不参与分片请求**：分片代理按目标域名
   推导 Referer。若某个源必须带特殊 Referer 才给流，该源能浏览但播不了。
3. **源自己缓存/限速**：每次调用都是新进程，源里的 `self.sess`、模块级缓存
   不跨调用保留；对普通采集接口无影响，对需要登录态或强会话的源要留意。
4. 磁力 / `ed2k` 链接会被 `parse_play` 丢弃（播放器放不了）。

## 排障

日志里搜 `pysrc`：`pysrc added: ...`（录入成功）、`pysrc <method> failed: ...`
（子进程报错或超时）、`pysrc detail: ...`（补线成功）、`pysrc play: ...`
（起播换到直链）、`pysrc play: 源要求客户端解析（parse=1），无法直出`。
