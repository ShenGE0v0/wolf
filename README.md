# Underwater · PERSONA3 RELOAD 同人概念站

一个把《女神异闻录3 Reload》的水下开场氛围做成 **纯静态网页** 的非官方同人项目：先完整预加载，再播放高清入场动画，结束后无缝切换到自己用可灵生成的水下待机循环。

> 非官方、非商业的同人概念演示，与 ATLUS / SEGA 无关联，也未获其认可或背书。游戏名称、角色与美术素材版权归原权利人所有。

## 文档导航

| 文档 | 内容 |
|---|---|
| [docs/README.md](docs/README.md) | 专门文档目录的索引与阅读路线 |
| [CONTRIBUTING.md](docs/CONTRIBUTING.md) | 开发环境、提交前验收、分支/提交规范、PR 与素材许可 |
| [CODE_OF_CONDUCT.md](docs/CODE_OF_CONDUCT.md) | 社区行为准则与举报处理方式 |
| [SECURITY.md](docs/SECURITY.md) | 支持范围、漏洞私密报告渠道与安全研究约定 |
| [SUPPORT.md](docs/SUPPORT.md) | 常见问题、排错步骤与提交 Issue 所需信息 |
| [CHANGELOG.md](docs/CHANGELOG.md) | 版本变更记录 |
| [NOTICE.md](docs/NOTICE.md) | 第三方素材、AI 输出与 MIT 许可覆盖范围的逐目录说明 |
| [intro-water-frame-analysis.md](docs/intro-water-frame-analysis.md) | 入场视频 145 帧水面与气泡分析记录 |
| [LICENSE](LICENSE) | MIT 许可（仅覆盖项目作者编写的代码与文档） |

## 在线体验

| 页面 | 地址 | 说明 |
|---|---|---|
| 主站 | **https://1.92.82.218/dive-v2/** | 完整预加载 → 入场动画 → 可灵待机循环 |
| 原版对照站 | https://1.92.82.218/dive/ | 作为对照保留，不在本仓库内 |
| GitHub 仓库 | https://github.com/ShenGE0v0/wolf | 源码、素材与生成工具 |

在线演示由作者自托管，地址和可用性可能变化；源码以 GitHub 仓库为准。

## 页面有什么

1. **错峰预加载，不用边下边播**
   打开主站先看到「PRELOADING OPENING · xx%」进度条，首屏优先全力下载入场视频，不与待机视频抢带宽；待入场视频完整下载到内存后再开播，并在等待与 6 秒入场播放窗口内后台静默预载待机视频（若极慢网下入场结束时待机尚未就绪，先平滑进入 Canvas 兜底并在待机就绪后自动热切）。首次下载加载页至少展示约 6 秒，命中缓存或极速就绪（≤ 0.8 秒）时在水波动画结束后即衔接开播（约 3.9 秒）；下载慢时会等到真正就绪。加载失败会显示支持点击与键盘操作（Tab / Enter / Space）的重试入口，不假装进度 100%。

2. **干净的水幕开场**
   预加载就绪后，先在纯白底上平滑淡出文字与进度条，再在纯白遮罩下解除页面滚动锁定并等待入场视频解码起播，最后将纯白幕布柔和溶入流动的水沫开场；既不会出现旧版文字半透明叠着人物的双重曝光，也避免生硬硬切、首帧卡顿和滚动条宽度跳动。

3. **高清入场动画**
   入场片由原版素材做 2× Real-ESRGAN 超分，保留原动画节奏和原音频。播完最后一帧不做淡入淡出，直接切到待机视频。

4. **可灵生成的待机动态**
   待机画面来自可灵 AI（Kling 4.5 Preview）的「首尾帧图生视频」：提供从入场末帧整理出的首帧、只做了轻微放大的尾帧，以及提示词，让 AI 生成约 6 秒的水下微动。正常播放时看到的人物、水纹、发丝都来自这条可灵视频，**不再叠加程序水面或焦散**。

5. **自然循环，不靠首尾淡化**
   可灵原片是 24fps，但每 3 帧才明显换一次姿态（相当于 8Hz 的动作节拍）。成片整理为 **144 帧 = 48 组 × 3 帧 = 6.000 秒**，回绕发生在正常的节拍步进点。页面在入场结束后从待机视频的 **f003（0.125s）** 开始播，让切换点正好接上入场的动作节拍，不额外停顿、不抖一下。

6. **一个页面里的细节**
   - `Replay opening` 直接使用内存里的视频重播，不再重新下载。
   - `PLAY TRAILER` 播放预告片时，待机和入场会暂停；关闭弹窗后从原处继续。
   - 页面滚出视野的待机区域或浏览器标签页不可见时自动暂停，回来再继续。
   - 通过页内锚点（如 `#character`、`#dlc`）直达或按 `Esc` 跳过开场时，保留锚点位置，停止/跳过入场视频下载（仅在点击 `Replay opening` 或 `PLAY TRAILER` 时按需加载），并全力预加载待机视频，就绪后无缝切换为可灵待机循环。
   - 系统开启「减少动态效果」时直接显示静态尾帧，且不再自动下载入场视频（点击 `PLAY TRAILER` 时才按需加载）；关闭该设置后自动切回待机视频。
   - 仅在待机视频不可用或加载失败时，才退回「静态尾帧 + Canvas 水面动画」的兜底方案。

## 两段核心视频

| 文件 | 用途 | 规格 | 大小 / 校验 |
|---|---|---|---|
| `assets/dive.mp4` | 入场动画 | 3776×2144、24fps、145 帧、6.041667s；H.264 High / yuv420p、BT.709；AAC 立体声原音频 | 11.30 MiB；SHA-256 `3c2c09b7…d33185` |
| `assets/standby.mp4` | 待机循环成片（由页面 `<video loop>` 循环播放） | 1920×1090、24fps、144 帧、6.000000s；H.264 High / yuv420p、BT.709；无音轨；faststart | 2.52 MiB；SHA-256 `3db67b45…3a17ed` |

待机视频的 480p 原始样片没有放进仓库；它先经 Real-ESRGAN 2× 超分到 1696×960，再重采样到 1920×1090、清除白底鬼影并做节拍循环整理。生成用的首尾帧和提示词保存在 [`kling-input/`](kling-input/) 里，可以继续复现或继续调提示词。

> 144 帧 / 6.000s / 48 组×3 帧是**当前已发布成片**的实测规格。`--cadence-loop` 会根据新输入视频的帧数与检测到的保持节拍生成结果，替换素材后请以脚本的验收报告为准。

> 可灵 4.5 Preview、480p 样片与 Real-ESRGAN 超分过程是作者生成时的记录；原始样片不在仓库中，AI 生成具有随机性且模型/平台条款可能变化，不能保证仅凭 `kling-input/` 位级复现当前成片。

## 本地运行

| 用途 | 环境要求 |
|---|---|
| 运行站点与静态检查 | Node.js 18 或更高版本；**不用安装任何 npm 依赖，也没有打包步骤** |
| 重新生成待机视频（可选） | Python 3.10+，以及 `av`、`numpy`、`opencv-python`、`imageio-ffmpeg` |
| 超分原始样片（可选） | 单独的 Real-ESRGAN 环境、`realesrgan-ncnn-vulkan` 可执行文件与 `models` 目录；参数见 `python tools/upscale_video.py --help` |

启动本地预览与静态体检：

```powershell
npm run dev      # 本地预览：http://127.0.0.1:4173/
npm run check    # 静态体检：检查关键文件、引用、脚本语法与 #dive / #standby 预加载约束
```

需要换端口时（如需局域网访问可将 `HOST` 改为 `0.0.0.0`）：

```powershell
$env:PORT=4174; $env:HOST='127.0.0.1'; npm run dev
```

CI（`.github/workflows/check.yml`）会在每次推送到 `main` 和 PR 时自动执行 `npm run check`，并对 `tools/*.mjs` 与 `tools/*.py` 做语法检查。

## 想改东西，从哪里下手？

| 我想…… | 要改哪里 |
|---|---|
| 换入场视频 | 替换 `assets/dive.mp4`；同时把 `assets/168.jpg` 换成新视频最后一帧（保留 1888×1072，供兜底动画用） |
| 换待机视频 | 用新的可灵成片跑一遍下面的成片命令，替换 `assets/standby.mp4` |
| 改页面文字、导航、弹窗 | `index.html`、`site.css`、`site.js` |
| 调 AI 提示词 | 看 `kling-input/prompt*.txt`、`exports/` 里的过程证据图与 `docs/intro-water-frame-analysis.md` |

重新生成待机循环片需要 Python 3.10+、`av`（PyAV）、`numpy`、`opencv-python`、`imageio-ffmpeg`：

```powershell
python tools/make_kling_standby.py `
  --input "<可灵成片.mp4>" `
  --reference kling-input/first.png `
  --clean-white-spots `
  --cadence-loop `
  --output assets/standby.mp4 `
  --work-dir .upscale-work/kling/standby-build
```

脚本会全量解码、去白底残影、按照检测到的 3 帧节拍整理循环、编码成无音轨的 1920×1090 H.264，并自动校验帧数 / 帧率 / faststart / 接缝。`--reference` 默认就是 `kling-input/first.png`（兼容含非 ASCII 字符的本地路径）；调试时可加 `--preview-out <预览文件>` 只写预览而不覆盖正式素材。编码日志写入 `<work-dir>/ffmpeg.stderr.log`，校验失败或异常退出会自动清理临时文件，不会污染 `assets/`；直接写入 `assets/standby.mp4` 时，工具会先把旧成片备份到 `<work-dir>/backup/`。编码需要可用的 FFmpeg（含 libx264），可用 `--ffmpeg` 或 `FFMPEG_BINARY` 指定。当前这条成片的源文件是 480p 样片，所以前面多了一步 Real-ESRGAN 超分；如果你生成的是同为 24fps、3 帧保持节拍的 1080p 成片，可以直接交给上面的脚本，并先检查验收报告。

## 目录结构

```text
wolf/
├─ index.html                 主站页面
├─ site.css / site.js         样式与交互（预加载、入场、待机切换、暂停逻辑）
├─ assets/                    实际给网页用的视频、图片、图标
├─ .github/                   Issue/PR 模板、CODEOWNERS 与 CI 工作流（静态体检 + 工具语法检查）
├─ tools/
│  ├─ serve.mjs               零依赖本地静态服务器（Range / 安全路径与符号链接校验）
│  ├─ check.mjs               静态体检（文件/引用/注释剥离/语法/#dive 与 #standby 预加载约束）
│  ├─ make_kling_standby.py   当前待机的成片工具（去鬼影 + 节拍循环 + 验收）
│  ├─ upscale_video.py        Real-ESRGAN 视频超分流水线
│  └─ make_standby.py         旧 v6 程序水面方案（历史备份；默认输出到 .upscale-work/，不会覆盖 assets/standby.mp4）
├─ kling-input/               可灵首尾帧 + 历代提示词
├─ exports/                   过程证据图、超分对照、入场水纹逐帧分析
├─ docs/                      专门的项目文档目录
│  ├─ README.md               文档中心与阅读路线
│  ├─ CONTRIBUTING.md         贡献指南与提交前验收
│  ├─ CODE_OF_CONDUCT.md      社区行为准则
│  ├─ SECURITY.md             安全策略与漏洞报告
│  ├─ SUPPORT.md              常见问题与支持渠道
│  ├─ CHANGELOG.md            版本更新日志
│  ├─ NOTICE.md               第三方素材与 AI 输出的许可声明
│  └─ intro-water-frame-analysis.md  入场水纹逐帧分析记录
├─ README.md                  项目总览、本地运行与部署
├─ LICENSE                    MIT（仅代码与项目文档）
├─ .editorconfig / .gitignore 编辑器规范与忽略规则
└─ package.json               npm 脚本
```

开发过程中的高清缓存、原始样片和浏览器逐帧录屏放在 `.upscale-work/`，已被 `.gitignore` 忽略，常规提交不会包含（请不要用 `git add -f` 强制加入）；它们不影响网页运行。

## 贡献、安全与支持

- **参与贡献**：先读 [CONTRIBUTING.md](docs/CONTRIBUTING.md)，了解零依赖约束、本地验收、成片预览命令、分支与 PR 规范。
- **社区行为**：参与项目即表示同意遵守 [CODE_OF_CONDUCT.md](docs/CODE_OF_CONDUCT.md)。
- **安全漏洞**：不要公开提交可直接利用的细节，请按 [SECURITY.md](docs/SECURITY.md) 私密报告。
- **使用帮助**：环境排错、常见问题和提问模板见 [SUPPORT.md](docs/SUPPORT.md)；版本变化见 [CHANGELOG.md](docs/CHANGELOG.md)。
- **素材许可**：代码、文档、游戏素材与 AI 输出的逐目录边界见 [NOTICE.md](docs/NOTICE.md)。

## 部署

整个站点是纯静态文件。把 `index.html`、`site.css`、`site.js`、`assets/` 放到任意 HTTPS 静态服务器的同一目录即可；`README.md` 中提到的本地路径只用于开发，服务器不需要 Node.js 或 Python 运行时。作者自建的线上演示环境（配置不随本仓库提供）使用 Caddy 把 `/dive-v2/*` 映射到 `/srv/dive-v2`，并提供 `Cache-Control: no-cache`（视频和图片仍可协商缓存），可作为部署示例参考。

## 许可

- 项目作者编写的源代码与文档采用 [MIT License](LICENSE) 开源。
- `assets/`、`exports/`、`kling-input/` 里的 PERSONA3 RELOAD / ATLUS / SEGA 游戏名称、角色、商标与美术素材版权归原权利人所有，**不包在 MIT 许可里**。本仓库只是非官方同人概念展示，公开仓库不等于授予这些第三方素材的再分发或商用许可。
- 逐目录的许可边界、提示词文本与 AI 生成输出的区分，见 [NOTICE.md](docs/NOTICE.md)。
