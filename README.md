# Underwater · PERSONA3 RELOAD 同人概念站

将《女神异闻录3 Reload》水下开场氛围重构为**零依赖纯静态网页**的非官方同人概念项目：先错峰预加载高清入场动画，再通过纯白水幕柔和转场，播完后节拍对齐、无缝切换至可灵 AI 生成的水下待机循环。

> 非官方、非商业的同人概念演示，与 ATLUS / SEGA 无关联，也未获其认可或背书。游戏名称、角色与美术素材版权归原权利人所有。

- **源码仓库**：https://github.com/ShenGE0v0/wolf（克隆后执行 `npm run dev` 即可本地预览）

## 效果演示

[![Underwater · PERSONA3 RELOAD 同人概念站效果演示](exports/site-demo.webp)](exports/site-demo.mp4)

> 上图为内联自动播放的动图预览（960×540，WebP）；点击画面或查看 [`exports/site-demo.mp4`](exports/site-demo.mp4) 可观看 720p 24fps 高清完整录屏（涵盖水波预加载、纯白幕布转场、6 秒入场动画、可灵待机循环与整页浏览）。

## 核心特性

- **错峰预加载，拒绝边下边播卡顿**：首屏优先全力下载 `assets/dive.mp4` 至内存（避免与待机视频争抢带宽）；入场就绪后立即在等待期与 6 秒入场播放窗口内后台静默预载 `assets/standby.mp4`。首次加载页至少展示约 6 秒，命中缓存或极速就绪（≤ 0.8 秒）时在水波动画结束后即转入开场（约 3.9 秒）；加载失败提供支持点击与键盘（Tab / Enter / Space）的重试入口。
- **干净的水幕开场**：预加载就绪后，先在纯白底上淡出引言与进度条，再解除滚动锁定并等待视频解码起播，最后将纯白幕布柔和溶入水沫画面，避免文字双重曝光、首帧卡顿与滚动条跳动。
- **节拍对齐的自然循环**：入场片为 2× 超分高清成片，保留原节奏与音频；待机片由可灵 AI 首尾帧生成，整理为 **144 帧 = 48 组 × 3 帧（8Hz 节拍）= 6.000 秒**。入场结束后不靠首尾淡化，直接从待机 `f003 (0.125s)` 切入以承接动作节拍，不再叠加程序水面或焦散。
- **完整的交互与降级细节**：
  - `Replay opening` 复用内存中的视频直接重播，不重复下载；`PLAY TRAILER` 弹窗播放时自动暂停背景视频，关闭后从原处恢复。
  - 视口滚出首屏或切换后台标签页时自动暂停，返回后继续。
  - 通过页内锚点（如 `#character`、`#dlc`）直达或按 `Esc` 跳过开场时，跳过/中止入场视频下载（仅在重播或看预告时按需加载），优先加载并切入待机循环。
  - 系统开启 `prefers-reduced-motion: reduce` 时显示静态尾帧，零视频下载；仅在待机视频不可用或极慢网尚未就绪时，回退到「静态尾帧 + Canvas 水面」（慢网就绪后自动热切回可灵视频）。

## 快速开始

站点与本地工具**无需安装任何 npm 依赖，也没有构建步骤**，仅需 **Node.js 18+**：

```powershell
npm run dev      # 启动本地静态预览：http://127.0.0.1:4173/
npm run check    # 运行静态体检（文件、引用、语法、#dive / #standby 预加载约束）
```

> 页面依赖 `fetch` + Blob 预加载视频，请通过 `npm run dev` 启动 HTTP 服务访问，不要直接双击打开 `index.html`。

需要更换端口或开放局域网访问（将 `HOST` 改为 `0.0.0.0`）：

```powershell
$env:PORT=4174; $env:HOST='127.0.0.1'; npm run dev
```

每次推送至 `main` 或发起 PR 时，GitHub Actions（[`.github/workflows/check.yml`](.github/workflows/check.yml)）会自动执行 `npm run check` 并校验 Node / Python 工具语法。

## 两段核心视频

| 文件 | 用途 | 实测规格 | 大小 / SHA-256 |
|---|---|---|---|
| `assets/dive.mp4` | 入场动画 | 3776×2144、24fps、145 帧、6.041667s；H.264 High / yuv420p、BT.709；AAC 立体声 | 11.30 MiB · `3c2c09b7…d33185` |
| `assets/standby.mp4` | 待机循环成片 | 1920×1090、24fps、144 帧、6.000000s；H.264 High / yuv420p、BT.709；无音轨、faststart | 2.52 MiB · `3db67b45…3a17ed` |

- `assets/standby.mp4` 生成所用的首尾帧与历代提示词保留在 [`kling-input/`](kling-input/)；由于原始样片与历史超分流水线不随仓库分发，且 AI 生成具有随机性，不保证仅凭 `kling-input/` 位级复现当前成片。
- 144 帧 / 6.000s 为当前已发布成片的实测规格；使用 `--cadence-loop` 处理新输入时，最终帧数取决于新素材检测到的保持节拍，请以脚本验收报告为准。

## 自定义与素材替换

| 目标 | 对应位置 |
|---|---|
| 调整页面文案、样式、交互与预加载策略 | [`index.html`](index.html)、[`site.css`](site.css)、[`site.js`](site.js) |
| 替换入场视频 | 替换 `assets/dive.mp4`，并同步将 `assets/168.jpg` 更新为新末帧（1888×1072，供兜底使用） |
| 替换待机循环视频 | 用下方脚本处理新的 1080p 可灵成片，生成并替换 `assets/standby.mp4` |
| 调优 AI 提示词与分析水纹 | [`kling-input/`](kling-input/)、[`exports/`](exports/)、[`docs/intro-water-frame-analysis.md`](docs/intro-water-frame-analysis.md) |

### 重新生成待机循环片（可选）

仅在需要重新制作 `assets/standby.mp4` 时才需要 Python 环境：**Python 3.10+**、`av`（PyAV）、`numpy`、`opencv-python`、`imageio-ffmpeg` 及含 `libx264` 的 FFmpeg（可通过 `--ffmpeg` 或 `FFMPEG_BINARY` 指定）。输入需为 24fps、3 帧保持节拍的 1080p 视频：

```powershell
python tools/make_kling_standby.py `
  --input "<可灵成片.mp4>" `
  --reference kling-input/first.png `
  --clean-white-spots `
  --cadence-loop `
  --output assets/standby.mp4 `
  --work-dir .upscale-work/kling/standby-build
```

- 脚本会执行全量解码、白底残影清理、节拍循环整理、1920×1090 无音轨 H.264 编码，并自动校验帧数、帧率、faststart 与接缝。
- 调试时建议用 `--preview-out <路径>` 输出预览而不覆盖正式素材；直接写入 `assets/standby.mp4` 前会自动把旧成片备份至 `<work-dir>/backup/`，失败或异常退出时自动清理临时文件。

## 目录结构

```text
wolf/
├─ index.html                 主站页面
├─ site.css / site.js         样式、转场、错峰预加载与待机切换逻辑
├─ assets/                    站点运行所需的视频、图片与图标
├─ tools/
│  ├─ serve.mjs               零依赖本地静态服务器（支持 Range 与安全路径校验）
│  ├─ check.mjs               静态体检脚本
│  └─ make_kling_standby.py   可灵待机成片处理与验收脚本（离线可选）
├─ kling-input/               可灵首尾帧参考图与历代提示词
├─ exports/                   站点演示视频/动图、过程证据图与入场水纹逐帧分析图
├─ docs/                      协作规范、许可声明与逐帧分析文档
├─ .github/                   Issue / PR 模板、CODEOWNERS 与 CI 工作流
├─ package.json               npm 脚本入口
├─ README.md                  项目总览
└─ LICENSE                    MIT 许可证（仅覆盖原创代码与文档）
```

> 本地调试或生成待机片时产生的临时工作目录（如 `.upscale-work/`）已被 [`.gitignore`](.gitignore) 忽略，不影响网页运行，请勿强制提交。

## 部署

本项目为纯静态站点，服务器无需安装 Node.js 或 Python。只需将以下文件放到任意 HTTPS 静态服务器（如 Caddy、Nginx、GitHub Pages、Cloudflare Pages 等）的同一目录即可：

- `index.html`、`site.css`、`site.js`、`assets/`

建议为静态文件开启 HTTP Range 支持与协商缓存（或对带版本号的视频资源配置强缓存）；如需更快的公网首屏速度，建议为 `assets/` 配置对象存储或 CDN。

## 文档导航

| 文档 | 内容 |
|---|---|
| [docs/README.md](docs/README.md) | 文档中心索引与阅读路线 |
| [HANDOFF.md](docs/HANDOFF.md) | 项目交接文档：当前架构、常用命令、近期变更、已知问题与待办 |
| [CONTRIBUTING.md](docs/CONTRIBUTING.md) | 贡献指南、手工验收矩阵、提交与 PR 规范 |
| [SUPPORT.md](docs/SUPPORT.md) | 常见问题、排错步骤与提报模板 |
| [CHANGELOG.md](docs/CHANGELOG.md) | 版本变更记录 |
| [NOTICE.md](docs/NOTICE.md) | 代码、提示词、第三方游戏素材与 AI 输出的逐目录许可边界 |
| [SECURITY.md](docs/SECURITY.md) | 安全策略与私密漏洞报告渠道 |
| [CODE_OF_CONDUCT.md](docs/CODE_OF_CONDUCT.md) | 社区行为准则与处理分级 |
| [intro-water-frame-analysis.md](docs/intro-water-frame-analysis.md) | 入场视频 145 帧水面与气泡逐帧分析记录 |

## 许可

- 项目作者编写的源代码、项目文档及 `kling-input/prompt*.txt` 提示词文本采用 [MIT License](LICENSE)。
- `assets/`、`exports/`、`kling-input/` 中涉及《女神异闻录3 Reload》（PERSONA3 RELOAD）及 ATLUS / SEGA 的名称、角色、商标、画面与衍生 AI 输出**不包含在 MIT 许可范围内**；公开仓库不等于授予第三方素材的再分发或商用许可。详细边界请阅读 [NOTICE.md](docs/NOTICE.md)。
