# 贡献指南

感谢你愿意改进 **Underwater · PERSONA3 RELOAD 同人概念站**！无论是修复页面交互、改进媒体生成工具、补充文档还是报告问题，都很有价值。

参与本项目前，请先阅读 [行为准则](CODE_OF_CONDUCT.md) 与 [安全策略](SECURITY.md)。普通问题、环境求助和功能讨论请使用 [GitHub Issues](https://github.com/ShenGE0v0/wolf/issues)，并优先选择对应的 Issue 模板。

## 项目范围

| 适合贡献的内容 | 说明 |
|---|---|
| 页面与交互 | `index.html`、`site.css`、`site.js`：预加载、入场、待机切换、暂停/恢复、减少动态效果等 |
| 开发与校验工具 | `tools/serve.mjs`、`tools/check.mjs` 的健壮性、可读性和边界处理 |
| 媒体处理工具 | `tools/make_kling_standby.py`、`tools/upscale_video.py` 的算法、兼容性与文档 |
| 文档与示例 | README、本指南、提示词记录、分析报告和 Issue 模板 |
| 无障碍与性能 | 键盘操作、减少动态效果、资源加载与内存占用 |

当前主站是**零 npm 依赖的纯静态站点**，请保持这一约束；不要为了小型功能引入打包器或运行时依赖。旧版 `tools/make_standby.py` 仅作历史参考，不在正常播放路径中。

## 开发环境

| 用途 | 要求 |
|---|---|
| 运行站点与静态体检 | Node.js 18 或更高版本；无需 `npm install` |
| 重新生成待机视频（可选） | Python 3.10+、`av`（PyAV）、`numpy`、`opencv-python`、`imageio-ffmpeg` |
| 超分原始样片（可选） | 可用的 Real-ESRGAN 环境与权重；见 `tools/upscale_video.py` |
| 浏览器验证 | 支持 HTML5 视频、`fetch` 与 Blob 的现代浏览器 |

## 本地开发

1. Fork 仓库并克隆你的 Fork：

   ```powershell
   git clone https://github.com/<你的用户名>/wolf.git
   cd wolf
   git remote add upstream https://github.com/ShenGE0v0/wolf.git
   ```

2. 启动本地预览：

   ```powershell
   npm run dev
   # http://127.0.0.1:4173/
   ```

   需要换端口时：

   ```powershell
   $env:PORT=4174; $env:HOST='127.0.0.1'; npm run dev
   ```

   在 bash / macOS / Linux 中可用：

   ```bash
   PORT=4174 HOST=127.0.0.1 npm run dev
   ```

   把 `HOST` 设为 `0.0.0.0` 会监听局域网接口，请仅在明确需要时使用。页面依赖 `fetch` 加载完整视频，请通过本地 HTTP 服务访问，不要直接双击 `index.html`。

3. 修改后运行静态体检：

   ```powershell
   npm run check
   ```

   `npm test` 是同一项检查的别名。提交前请确保输出中的失败项为 0。

   注意：`npm run check` 只检查关键文件、静态引用、脚本语法和预加载架构标记，**不验证** HTML 规范、无障碍、外部链接可达性、视频编码/哈希或真实浏览器播放；这些需要在下面的手工验收中确认。

## 提交前的手工验收

`npm run check` 只做静态检查。涉及页面、视频或样式的改动，请在浏览器中至少确认以下流程：

| 改动类型 | 至少验证 |
|---|---|
| 加载与入场 | 加载页完整展示、进度不会卡在假 100%、结束后没有白闪或双重曝光、入场按 24fps 正常推进 |
| 入场 → 待机 | 入场自然结束后直接切到待机，无黑帧/空白帧；待机首个动作节拍与入场节奏衔接 |
| 待机循环 | 至少观察两轮循环，回绕处没有多余停顿、跳帧或淡入淡出重影 |
| 页面交互 | `Replay opening` 不重新下载视频；`PLAY TRAILER` 打开/关闭后能从原处继续；滚出视野或切到后台会自动暂停并恢复 |
| 减少动态效果 | 系统开启 `prefers-reduced-motion: reduce` 时显示静态画面，不自动播放循环 |
| 视频失败降级 | 禁用/改坏 `assets/standby.mp4` 请求时，能回退到静态尾帧 + Canvas 水面，不抛未捕获异常 |
| 移动端/窗口尺寸 | 桌面和窄屏下画面裁切、导航与按钮不被遮挡 |

如果改动涉及画面或时序，建议在 PR 中附上修改前后的截图、短录屏或逐帧对比说明。

## 重新生成待机视频

仅当改动涉及可灵成片、超分或成片脚本时需要 Python 环境。调试时优先写入独立预览文件，不要直接覆盖 `assets/standby.mp4`：

```powershell
python tools/make_kling_standby.py `
  --input "<可灵成片.mp4>" `
  --clean-white-spots `
  --cadence-loop `
  --preview-out .upscale-work/kling/standby-preview.mp4 `
  --work-dir .upscale-work/kling/standby-build
```

确认无误后再把 `--preview-out` 换成 `--output assets/standby.mp4`。当前公开成片源是 480p 样片，先经 `tools/upscale_video.py` 做 Real-ESRGAN 2× 超分；如果输入已经是 1080p，可直接交给成片脚本。详细规格与验收项见 [README](../README.md#两段核心视频)。

生成脚本的中间结果、原始样片、超分缓存和浏览器逐帧录屏应放在被忽略的 `.upscale-work/` 中，不要提交到仓库。

## 分支、提交与 Pull Request

- 从最新的 `main` 创建短生命周期分支，例如 `fix/handoff-cadence`、`docs/contributing`、`feat/issue-template`。
- 提交信息使用清晰的英文祈使句，并沿用仓库已有的 Conventional Commits 前缀：
  - `feat: ...` 新功能
  - `fix: ...` 问题修复
  - `docs: ...` 仅文档
  - `chore: ...` 构建、清理或维护
- 一次 PR 聚焦一个主题；不要混入无关格式化、缓存或大体积二进制文件。
- PR 描述中写清：改了什么、为什么改、如何验证、可能影响哪些流程；涉及界面时附上截图。
- 新增或调整用户可见行为时，同步更新 README 或相关文档；需要记录版本变化时在 `CHANGELOG.md` 的 `[Unreleased]` 下补充条目。
- 提交 PR 后，GitHub Actions 会在 Node.js 18 环境自动运行 `npm run check`（见 `.github/workflows/check.yml`），请确保工作流通过。
- 维护者可能会要求拆分提交或补充验证；合并前请保持分支可重新基于 `main` 整理。

## 素材、许可与隐私

- 项目作者编写的代码与文档采用 [MIT License](../LICENSE)。
- `assets/`、`exports/`、`kling-input/` 中的 PERSONA3 RELOAD / ATLUS / SEGA 名称、角色、商标与美术素材版权归原权利人所有，**不包含在 MIT 许可中**。请勿在贡献中新增你无权提交的第三方素材；逐目录说明见 [NOTICE.md](NOTICE.md)。
- 新增 AI 生成媒体时，请在 `kling-input/` 或 `exports/` 中保留提示词、首尾帧、工具/模型版本、生成日期和必要的来源说明，方便复现与审查；并确认你有权提交相应输入与输出。
- 不要在 Issue、PR、提交记录或日志中粘贴 API Key、Cookie、访问令牌、私人邮箱、IP 白名单或其他敏感信息。安全漏洞请走私密渠道，见 [SECURITY.md](SECURITY.md)。

## 报告问题与安全漏洞

- 可复现的 Bug / 功能建议：使用 [Issues](https://github.com/ShenGE0v0/wolf/issues) 模板，并先搜索是否已有相同主题。
- 使用问题、环境排错：先看 [SUPPORT.md](SUPPORT.md)。
- 安全漏洞：**不要公开提交可利用细节的 Issue**，请按 [SECURITY.md](SECURITY.md) 私密报告。
