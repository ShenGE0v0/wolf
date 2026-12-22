# 交接文档 · Underwater 同人概念站

> 最后更新：2026-12-23  
> 仓库：https://github.com/ShenGE0v0/wolf  
> 基线：`main` @ `dc6e583`（与 `origin/main` 同步，工作区干净）  
> 版本：`package.json` 为 1.0.0，尚无 Git tag；变更统一记录在 [CHANGELOG.md](CHANGELOG.md) 的 `[Unreleased]` 下。

## 1. 项目是什么

把《女神异闻录3 Reload》的水下开场氛围做成一个**零依赖、无构建步骤的纯静态同人站点**：

- 打开页面先完整下载入场视频到内存，加载页至少展示约 6 秒；
- 纯白水幕淡出后播放 2× 超分入场动画 `assets/dive.mp4`（3776×2144、24fps、145 帧、约 6.04 秒、含 AAC 原音频）；
- 入场结束后不做淡入淡出，直接从可灵 AI 待机成片 `assets/standby.mp4` 的 **f003（0.125s）** 切入；
- 待机成片为 1920×1090、24fps、144 帧 = 48 组 × 3 帧（8Hz 节拍）= 6.000 秒，无音轨、faststart，由 `<video loop>` 循环；
- 支持错峰预加载、`Replay opening` 内存重播、`PLAY TRAILER` 弹窗播放、锚点直达、`Esc` 跳过、页面不可见/滚出视口/弹窗打开时暂停、`prefers-reduced-motion` 静态回退，以及待机视频不可用时的「静态尾帧 + Canvas 水面」兜底。

非官方、非商业同人演示，与 ATLUS / SEGA 无关联。**许可边界见第 9 节**。

## 2. 速查命令

| 场景 | 命令 / 要求 |
|---|---|
| 本地预览（默认 http://127.0.0.1:4173/） | `npm run dev` 或 `npm start`，只需 Node.js 18+，无需 `npm install` |
| 静态体检（唯一自动检查） | `npm run check`（`npm test` 为别名）；当前基线 **7/7 通过** |
| 换端口 / 局域网访问（PowerShell） | `$env:PORT=4174; $env:HOST='0.0.0.0'; npm run dev` |
| 重新生成待机成片（可选） | Python 3.10+：`av`、`numpy`、`opencv-python`、`imageio-ffmpeg`、含 `libx264` 的 FFmpeg（见第 6 节） |
| Node 工具语法检查 | `node --check tools/serve.mjs && node --check tools/check.mjs` |
| Python 成片工具语法检查 | `python3 -m py_compile tools/make_kling_standby.py` |
| 在线体验 | 仅作为静态站点部署；仓库不包含服务器配置、域名或凭据 |

页面依赖 `fetch` + Blob 预加载视频，必须通过 HTTP 服务访问（`npm run dev`），不要直接双击 `index.html`。

## 3. 当前架构

```text
浏览器（无框架 / 无打包）
  index.html + site.css + site.js
    ├─ assets/dive.mp4      入场动画（fetch → Blob URL → <video>）
    ├─ assets/standby.mp4   待机循环（muted / loop）
    └─ assets/168.jpg       静态尾帧 / Canvas 兜底，另有三张角色图
  └─ 部署：任意 HTTPS 静态服务器，只需 index.html、site.css、site.js、assets/

开发与离线工具（不参与线上运行）
  ├─ tools/serve.mjs            零依赖本地静态服务器
  ├─ tools/check.mjs            仓库静态体检
  └─ tools/make_kling_standby.py 可灵待机成片：去白底残影 + 节拍循环 + 编码 + 验收

CI：GitHub Actions（.github/workflows/check.yml）
  npm run check → node --check ×2 → python3 -m py_compile tools/make_kling_standby.py
```

### 3.1 前端运行时状态机（site.js）

```text
boot ──(预加载完成 + 6 秒/快速路径等待)──► playing ──(ended)──► handoff ──► standby
  │                                           │                     │
  ├─(Esc / #hash 锚点 / 播放失败)────────────┼─────────────────────┴──► standby（必要时先 Canvas）
  └─(reduced-motion)──► static ◄──(视频错误 / 播放被拒)
```

| 机制 | 说明 |
|---|---|
| 阶段与 CSS 契约 | `#top[data-phase]`（`boot` / `playing` / `handoff` / `standby` / `static`）、`#top[data-standby]`（`video` / `canvas`）、`body` 的 `boot` / `playing` / `logo` / `copy` / `nav` / `expanded` 类共同驱动样式；改状态名必须同步 `site.css`、`site.js`、`check.mjs` |
| 错峰预加载 | `startInitial()` 首屏只下载入场视频；`startPreload()` 完成后后台 `startStandbyPreload()`；`launch()` / `playIntro()` 等待后播放 |
| 关键常量 | `MIN_PRELOAD_MS=6000`、`REPLAY_HOLD_MS=3600`、`FAST_PRELOAD_THRESHOLD_MS=800`、`STANDBY_PRELOAD_TIMEOUT=30000`、`PRELOAD_IDLE_TIMEOUT=30000`、`WATCHDOG_MS=60000`、`STANDBY_START_FRAME=3`（时间 3/24=0.125s） |
| 代际与清理 | 每次开始/重播递增 `run`，异步回调用 `id === run` 判定；`arm()`、`enterStandbyNow()`、`enterStatic()`、`beginHandoff()` 负责清理 launch/handoff/watch 定时器与 rAF |
| 统一可见性入口 | `syncVisibility()` 汇总 `IntersectionObserver`（首屏滚出/滚回）、`visibilitychange`、`dialog` 开关、`prefers-reduced-motion` 变化；暂停/恢复主视频与待机视频 |
| 入场 → 待机 | `v.onended → beginHandoff()`；待机视频预载就绪则 `prepareStandbyVideo()+startStandbyPlayback()` 直接切 video；否则 `data-standby="canvas"` + `paintStill()` 显示静态尾帧 + Canvas 水面，并在 `upgradeStandbyWhenReady()` 中等待晚到的待机视频热切 |
| 重播 / 预告片 | `#replay` 调 `begin()`，复用已解析的 Blob；`#pv` 打开 `<dialog>` 内临时 `<video>`，未就绪时先显示准备文案并 `await startPreload()`；弹窗期间暂停背景视频 |
| 键盘 / 锚点 | `keydown Esc`：优先关闭弹窗/移动菜单，否则 `skipIntro()`；带 `location.hash` 首次加载直接 `enterStandbyNow(id,'hash')` 并保留滚动位置 |
| 降级 | `prefers-reduced-motion` 初始走 `enterStatic()`；待机加载失败、`play()` 被拒或 `standbyEl error` 走 `fallbackCanvas()`；入场错误/播放失败走 `enterStandbyNow()` 或静态回退 |

> 详细逐帧验收矩阵在 [CONTRIBUTING.md](CONTRIBUTING.md#提交前的手工验收)。

### 3.2 核心资产（不要随意重编码）

| 文件 | 用途 | 规格 | 大小 / SHA-256（前/后缀） |
|---|---|---|---|
| `assets/dive.mp4` | 入场动画 | 3776×2144、24fps、145 帧、6.041667s、H.264 High/yuv420p、BT.709、AAC 立体声 | 11.30 MiB · `3c2c09b7…d33185` |
| `assets/standby.mp4` | 待机循环 | 1920×1090、24fps、144 帧、6.000000s、H.264 High/yuv420p、BT.709、无音轨、faststart | 2.52 MiB · `3db67b45…3a17ed` |
| `assets/168.jpg` | 静态尾帧 / Canvas 底图 | 1888×1072 | 278,629 字节 |
| `exports/site-demo.mp4` / `.webp` | README 效果演示录屏 / 动图预览 | 720p 24fps / 960×540 WebP | 4.25 MiB / 4.32 MiB |

- 替换入场视频时同步更新 `assets/168.jpg` 为新末帧（1888×1072，供兜底使用）。
- 替换待机循环视频时需保持 1920×1090、144 帧、6.000s、faststart、无音轨；或重新运行成片脚本生成。
- README 中引用的完整 SHA-256 与规格表在 `README.md#两段核心视频`。

### 3.3 离线成片工具 `tools/make_kling_standby.py`

| 项目 | 说明 |
|---|---|
| 输入要求 | 24fps、3 帧保持节拍的 1080p 可灵成片；`--reference` 默认 `kling-input/first.png`（参考首帧） |
| 处理流程 | 全量解码 → 可选 `--clean-white-spots` 去白底残影 → 可选 `--cadence-loop`（按 `--cadence-period` 默认 3 帧整理节拍循环）/ 默认接缝混合 → libx264 编码 1920×1090 无音轨 → 临时文件校验 → 备份旧成片后原子替换 |
| 常用参数 | `--input`、`--output`、`--preview-out`、`--work-dir`、`--reference`、`--clean-white-spots`、`--cadence-loop`、`--cadence-period`、`--crf`、`--preset`、`--keyint`、`--ffmpeg` |
| 产物与日志 | 成片写入 `--output`；预览写入 `--preview-out`；日志 `render.log`；验收 `report.json`；旧成片备份在 `<work-dir>/backup/` |
| 注意 | 调试优先用 `--preview-out`；`<work-dir>/ffmpeg.stderr.log` 仅在编码失败时保留（README 当前表述略有出入，见第 7 节）；`.upscale-work/` 已被忽略 |

**已移除的工具（不要在文档或脚本里再引用）**：

- `tools/upscale_video.py`（Real-ESRGAN 超分流水线）及其测试 — 提交 `1356a6f` 移除；成片已包含超分结果，后续待机成片直接接收 1080p 输入。
- `tools/make_standby.py`（旧 v6 程序水面方案）— 提交 `cd7aa1e` 移除。

### 3.4 静态服务器与体检

- `tools/serve.mjs`：Node 内置模块实现；只允许 GET/HEAD；路径解码后限制在仓库根内，拒绝 `..`、反斜杠、点文件、符号链接逃逸；支持单段 Range / 416 / 405 / 301；响应 `Cache-Control: no-cache`、`X-Content-Type-Options: nosniff`；SIGINT/SIGTERM 优雅退出。
- `tools/check.mjs`：7 项检查——10 个关键文件存在且非空、`index.html` 本地引用、`site.css` 本地 `url()`、HTML 重复 id、`site.js` 及内联脚本语法、`#dive`/`#standby` 的 `preload="none"` + `data-src` 架构约束、`site.js` 中 `MIN_PRELOAD_MS=6000` / `fetch` / `Blob` 标记。
- **它不是完整测试**：不验证浏览器播放、无障碍、外链可达、媒体编码/哈希；改动页面或时序后按 CONTRIBUTING 的手工验收表在浏览器里验证。

### 3.5 CI 与部署

- `.github/workflows/check.yml`：push/PR 到 `main` 时在 ubuntu-latest + Node 18 运行 `npm run check`，再执行两个 Node 工具 `node --check` 与 `python3 -m py_compile tools/make_kling_standby.py`。
- 部署：纯静态；把 `index.html`、`site.css`、`site.js`、`assets/` 放到同一目录即可。建议静态服务器支持 Range 与协商缓存（或带版本号的强缓存），视频可放对象存储/CDN。
- 仓库不保存服务器地址、域名、部署凭据或私人信息。

## 4. 目录与职责

| 路径 | 职责 |
|---|---|
| `index.html`、`site.css`、`site.js` | 页面骨架、样式与全部交互状态机（无框架、无模块打包） |
| `assets/` | 运行时所需的视频、图片、favicon |
| `tools/serve.mjs`、`tools/check.mjs` | 本地预览与静态体检 |
| `tools/make_kling_standby.py` | 可灵待机成片处理与验收（离线可选） |
| `kling-input/` | 可灵首尾帧参考图（first/last png/jpg）与历代提示词（prompt*.txt，16 个） |
| `exports/` | 站点演示录屏/动图、历史过程证据图、入场水纹逐帧分析图、`dive-2x.mp4` 等 |
| `docs/` | 协作规范、许可声明、变更日志、逐帧分析、本文档 |
| `.github/` | Issue 表单、PR 模板、CODEOWNERS、CI 工作流 |
| `package.json` | 仅提供 `dev`/`start`/`check`/`test` 脚本；`engines.node >= 18`；无依赖、无 lockfile |
| `README.md`、`LICENSE`、`NOTICE.md` | 项目总览、MIT 正文、逐目录许可边界 |

本地生成/调试产物（如 `.upscale-work/`、`__pycache__/`、`*.log`）已在 `.gitignore` 中，不要强制提交。

## 5. 最近提交时间线

| 提交 | 内容 | 对交接的影响 |
|---|---|---|
| `dc6e583` | README 增加 `exports/site-demo.mp4` 与 `site-demo.webp` 演示 | README 首页有动图/录屏，仓库约 +8.6 MiB |
| `7fd7391` | 从文档移除服务器细节与对话式备注 | **不要再把服务器地址/凭据写回文档** |
| `81a91d1` | 重写 README 为精简结构并同步当前行为 | 以当前 README 为准 |
| `cd7aa1e` | 移除旧脚本 `tools/make_standby.py` 及过期引用 | 只剩 `make_kling_standby.py` 一个成片脚本 |
| `1356a6f` | 移除超分工具 `tools/upscale_video.py` 及测试/文档引用 | 超分不再由本仓库提供；待机成片输入须为 1080p |
| `c0018bc` | 错峰预加载：先下载入场，再在等待/播放窗口后台预载待机；锚点/Esc 跳过时按需加载入场 | 当前 `site.js` 的行为基线 |
| `989922f` | 曾为超分工具加缓存目录归属保护（工具随后在 `1356a6f` 被移除） | 仅历史记录，无需维护 |
| `6a7cabd` | Initial commit | — |

最近一次已核对的 CI：`dc6e583` 对应的 `Check` 工作流 `success`（[run 51200125748](https://github.com/ShenGE0v0/wolf/actions/runs/51200125748)）。

## 6. 常见任务

### 6.1 改页面/交互/预加载

1. 改 `index.html` / `site.css` / `site.js`；不要引入 npm 依赖或打包器。
2. 若改状态名/结构，同步 `site.css` 选择器与 `tools/check.mjs` 中的架构检查，保留 `#dive`/`#standby` 的 `preload="none"` + `data-src`（不要给它们写 `src`，包括空 `src`）。
3. `npm run check` 通过后，按 [CONTRIBUTING.md](CONTRIBUTING.md#提交前的手工验收) 在真实浏览器验证：正常加载→入场→待机两轮循环、`Replay opening`、`PLAY TRAILER`、锚点直达、Esc、滚出视口/切后台、reduced-motion、阻断 `dive.mp4` / `standby.mp4` 的失败路径、窄屏导航。

### 6.2 替换待机循环片

```powershell
python tools/make_kling_standby.py `
  --input "<可灵成片.mp4>" `
  --reference kling-input/first.png `
  --clean-white-spots `
  --cadence-loop `
  --preview-out .upscale-work/kling/standby-preview.mp4 `
  --work-dir .upscale-work/kling/standby-build
```

确认预览与 `report.json` 无误后再把 `--preview-out` 换成 `--output assets/standby.mp4`；脚本会先备份旧成片到 `<work-dir>/backup/`。输入需为 24fps、3 帧保持节拍的 1080p 成片；仓库不再提供超分步骤。

### 6.3 替换入场视频

替换 `assets/dive.mp4`，并把 `assets/168.jpg` 更新为新末帧（1888×1072）；核对 README 的规格表/SHA-256 与 `site.js` 中 24fps 相关假设。

### 6.4 提交与 PR

- 提交信息用英文祈使句 + Conventional Commits 前缀（`feat:` / `fix:` / `docs:` / `chore:`）；一次提交聚焦一个主题。
- 用户可见行为变更同步更新 `README.md` 与 `docs/CHANGELOG.md` 的 `[Unreleased]`；新增标准文档同步更新 `docs/README.md` 与本文件/README 导航。
- 已验证的本地改动才提交；不要 force-add 被忽略的大文件；不要写入真实服务器地址、密钥、Cookie 等。

## 7. 已知问题 / 待办（建议按顺序处理）

> 来源：2026-12-20 全仓库代码审查 + 后续复核。行号可能随提交变化，请按函数名定位；未修复项不应被当作“已完成”。

| 优先级 | 问题 | 位置 / 触发 | 建议 |
|---|---|---|---|
| 中 | 预加载失败后用 `PLAY TRAILER` 重试成功，关闭弹窗会卡在 `boot` / `OPENING READY`（`#pv` 处理器只 `await startPreload()`，未重新挂回 `launch()`/`pendingLaunch`；白幕一直盖着） | `site.js` `$('#pv').onclick`、`startPreload()`、`syncVisibility()` | 重试成功后若处于 boot 需调用 `launch(run, 0)` 或在关闭弹窗时补启动；增加失败→预告片重试回归用例 |
| 中 | 待机预加载 30s 超时（或交接时 `readyState<2`）会把 `standbyFailed=true` 定格；`upgradeStandbyWhenReady()` 只在 `!standbyFailed` 时尝试一次，视频晚到/已可播仍停在 Canvas 兜底，直到 Replay | `site.js` `STANDBY_PRELOAD_TIMEOUT`、`startStandbyPreload()`、`upgradeStandbyWhenReady()`、`beginHandoff()` | 区分临时超时与永久错误；监听 `canplay/loadeddata/seeked` 并统一升级入口（不受 `standbyFailed` 永久阻挡） |
| 中 | `make_kling_standby.py` 未校验输入/输出同一路径（`--preview-out` 等于 `--input` 会无备份覆盖输入；`--output` 等于输入会先备份再覆盖）；Ctrl+C / 非 `BrokenPipeError` 未在 `finally` 终止 ffmpeg，Windows 下可能残留临时文件 | `tools/make_kling_standby.py` `encode()`、`main()` 路径处理 | 解码前对 `input/final/preview` 做 `resolve+samefile` 拒绝；编码循环 `try/finally` 关闭 stdin、terminate/wait/kill 子进程后再删临时文件 |
| 中 | `make_kling_standby.py` 校验覆盖不足：未检查 `profile=High`、BT.709/tv 色彩标签、CFR/PTS；`--no-seam-blend` 下 1–2 帧可跳过接缝检查并发布；报告字段在 cadence 模式下语义不准；静态帧 `psnr` 可能写出 JSON `Infinity`；`--anchor-frames 0` 时极短输入无最小帧限制 | `verify()`、`cadence_loop()`、`psnr()`、报告写入 | 补 `profile`/色彩/PTS/最小帧数断言；报告字段按实际输出；非有限值转 `null` 或用 `allow_nan=False`；补齐参数范围校验 |
| 中 | `check.mjs` 可靠性：空/空白 `src` 属性可通过（“未设置 src”仍报告通过）；`stripJsComments` 不识别正则字面量与模板 `${}`，可误报/漏报预加载标记；HTML/CSS 扫描不处理 RCDATA、实体、字符串内 `url()`、带参数 script type 等；Windows 大小写与 `serve.mjs` 路径模型不一致 | `tools/check.mjs` 各检查函数 | 空 `src` 按属性存在即报错；用词法扫描/解析器替换简易剥离；补 fixture 单测；在 CI 加 Ubuntu（已具备）之外可加 Windows 或统一路径模型 |
| 低 | `serve.mjs` 忽略 `If-Range` / `If-Modified-Since`（无 ETag/304）；Range `end` 溢出为 `Infinity` 时回 416 而非夹到文件尾；realpath 校验与 `createReadStream` 之间有 TOCTOU；`/assets/.` 重定向到 `/assets/./`；`clientError` 在不可写 socket 上未 `destroy()` | `tools/serve.mjs` `serveFile()` / `parseRange()` / `resolveRequestPath()` | 按 RFC 实现条件请求与 Range 夹取；用已打开句柄做 fstat；规范化 `.` 段；补 `socket.destroy()` |
| 低 | 可访问性：桌面端 `h1` / `#scroll` 白字在亮色静态尾帧上对比度约 2:1；浅色区域焦点环 `#04efff` 对比度约 1.3:1；预加载进度/失败重试缺 `aria-live`/`aria-busy` 且重试开始时会丢焦点；移动端菜单无 `inert`/焦点约束/滚动锁，resize 后 `expanded` 残留；禁用 JS 时 `body.boot` + `#load` 永久盖住页面；`#dive` 缺 `aria-hidden` | `site.css`、`site.js`、`index.html` | 桌面改用深色标题/加暗色遮罩；重试框改持久 `<button>` + `role=status`；菜单焦点管理；`<noscript>` 回退；补可访问名称 |
| 低 | 恢复播放只在 `readyState>=2` 时 `play()` 且拒绝被吞；watchdog 按墙钟累计可观察时间，暂停/缓冲时间也可能计入 60s；boot→playing 的 rAF/120ms 窗口未复核可见性/弹窗（极端时序） | `site.js` `syncVisibility()`、`startWatch()`、`playIntro()` | 注册一次性 `canplay` 再播放；区分 `AbortError`；watchdog 按播放进度累计；激活前复核 gate |
| 低 | README 称编码日志写入 `<work-dir>/ffmpeg.stderr.log`，但脚本成功后会删除该文件，仅失败时保留；常态长期文件是 `render.log` / `report.json` | `README.md`、`tools/make_kling_standby.py` `encode()` | 改文档为“编码失败时写 `ffmpeg.stderr.log`，常规日志见 `render.log`、报告见 `report.json`” |
| 低 | 文档/CI 细节：仓库只有一个初始提交但 CONTRIBUTING 称“沿用仓库已有的 Conventional Commits 前缀”；CI 未固定 `actions/setup-python` 版本；`tools/make_kling_standby.py` 的 Python 3.10 兼容性仅由 py_compile 在 runner 自带 Python 上间接覆盖；无浏览器/媒体自动化测试 | `.github/workflows/check.yml`、`docs/CONTRIBUTING.md` | 修措辞；加 Python 3.10 `setup-python`；有时间可引入无头浏览器冒烟（预加载失败重试、弹窗、reduced-motion） |
| 建议 | 无 JS 降级、首屏 11.3 MiB 全量进内存、Canvas 水面 40ms 重绘在低端设备的帧耗时未量化、`fetch` 默认缓存策略在资源更新后的陈旧缓存风险（`cache: 'force-cache'`） | `site.js` `preload()`、`water()`、`index.html` | 按需考虑版本化资源 URL / 默认缓存策略、低端设备降频；新增 `noscript` 样式 |

### 已核实正常但值得保持的基线

- `npm run check` 7/7 通过；`node tools/check.mjs` 退出码 0；当前 `dc6e583` 的 GitHub Actions `Check` 通过。
- `serve.mjs` 路径穿越主防线有效：`..`、编码 `..` / 反斜杠、点文件、`%00` 等在该版本实测返回 403/400；Range 单段 206、越界 416、多段/非法回退 200、HEAD 无 body。
- 入场→待机主路径、锚点直达、`prefers-reduced-motion` 零下载静态帧、Esc 跳过、Replay 复用 Blob 在无头 Chrome 中通过验收；待机循环按 f003 对齐 8Hz 节拍。
- 媒体规格与 README 表一致（SHA-256 前缀见 README）。

## 8. 交付前检查清单

- [ ] `git status --short --branch` 干净，分支与 `origin/main` 同步（或有明确未推送说明）。
- [ ] `npm run check` 7/7；`node --check tools/serve.mjs tools/check.mjs` 通过；改了 Python 工具则 `python3 -m py_compile tools/make_kling_standby.py`。
- [ ] 页面/时序改动已按 CONTRIBUTING 手工验收表在真实浏览器验证（含失败降级与移动端）。
- [ ] 替换视频后核对 `assets/dive.mp4`、`assets/standby.mp4`、`assets/168.jpg` 规格与 README 哈希；`kling-input/`、`exports/` 历史证据未被误删/改写。
- [ ] 没有提交 `.upscale-work/`、`__pycache__/`、`*.log`、大体积临时文件或真实服务器/账号/密钥信息。
- [ ] 文档导航（README / docs/README / 本文件）已同步；CHANGELOG `[Unreleased]` 已补充用户可见变化。
- [ ] 变更提交使用清晰英文祈使句 + 约定前缀，并按需推送到 `origin main` 后确认 GitHub Actions 绿灯。

## 9. 许可与合规边界

- 项目作者编写的代码、文档与 `kling-input/prompt*.txt` 文本采用 [MIT License](../LICENSE)。
- `assets/`、`exports/`、`kling-input/` 中涉及 PERSONA3 RELOAD / ATLUS / SEGA 的名称、角色、商标、画面、美术素材及可灵 AI 生成输出**不包含在 MIT 许可中**；公开仓库不等于授予再分发或商用许可。详见 [NOTICE.md](NOTICE.md)。
- 本仓库是非官方、非商业同人概念演示，与 ATLUS / SEGA 无关联。
- 不要把服务端 IP/域名/账号、访问凭据、个人路径写进仓库文档或 Issue 模板（历史提交 `7fd7391` 已清理过一次，请保持）。
- 新增 AI 生成媒体请在 `kling-input/` 或 `exports/` 保留提示词、首尾帧、工具/模型版本、日期与来源说明。
