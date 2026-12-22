# 更新日志

本文件记录项目的重要变更，格式参考 [Keep a Changelog](https://keepachangelog.com/zh-CN/1.1.0/)，版本号遵循 [Semantic Versioning](https://semver.org/lang/zh-CN/)。

> 状态说明：当前仓库的 `package.json` 版本为 `1.0.0`，但尚未创建 Git 版本标签（tag）。以下先统一记录在 `[Unreleased]` 中；正式发布 `v1.0.0` 时，再拆分到对应版本并补充发布日期。

## [Unreleased]

### Added

- 纯静态水下开场同人站：完整预加载进度、加载失败重试、干净的水幕开场、2× Real-ESRGAN 超分入场动画与原音频；
- 可灵 AI 生成的水下待机动态，当前发布成片整理为 144 帧 / 48 组 × 3 帧 / 6.000 秒的节拍对齐循环视频；
- 待机视频预加载、入场自然结束后直接切换、待机循环与“减少动态效果”静态回退；
- 零依赖 Node.js 本地静态服务器 `tools/serve.mjs` 与静态体检 `tools/check.mjs`；
- 待机成片脚本 `tools/make_kling_standby.py`（去白底残影、3 帧节拍循环、编码与校验）；
- 可灵首尾帧、历代提示词、成片参数与逐帧分析证据（`kling-input/`、`exports/`、`docs/intro-water-frame-analysis.md`）；
- 部署说明与第三方素材版权声明；
- 开源仓库标准文档：贡献指南、行为准则、安全策略、支持说明、更新日志与第三方素材声明（统一放在 `docs/`）；
- GitHub Issue 表单（Bug / 功能建议）、Pull Request 模板、CODEOWNERS 与 Node.js 18 静态体检工作流。

### Changed

- 新增交接文档 `docs/HANDOFF.md`：汇总当前架构、运行/验收命令、最近提交时间线、已知问题与待办，并同步 README 与文档中心索引；
- 优化视频预加载时序：首屏优先单独下载入场视频，就绪后再于入场播放窗口后台预载待机视频（不再首屏并行抢带宽或阻塞开播），并在极慢网兜底期支持待机就绪后自动热切；
- 页内锚点直达或按 `Esc` 跳过开场时不再下载/继续下载入场视频，改为点击 `Replay opening` 或 `PLAY TRAILER` 时按需加载；命中缓存或极速加载完成时缩短开场白屏等待至水波动画结束；
- README 增加文档导航、环境要求、社区文档入口，并补充成片工具参数与部署环境说明；
- 详细文档统一迁移到 `docs/`，README 保留项目入口与文档索引。

### Fixed

- 加载页淡出与入场淡入重叠造成的白卡文字/人物双重曝光与白闪；
- 待机首尾不完整保持组合并造成的回绕多停一拍；
- 入场到待机切换时参考帧微小错位与约一帧的额外停顿，改为从待机 f003 起播以对齐 8Hz 动作节拍；
- 页面加载失败或待机视频不可用时的兜底路径与错误处理。

### Removed

- 移除仓库内的 A/B 对照页 `compare/`；外部原版对照站不再随本仓库维护。
- 移除视频超分工具 `tools/upscale_video.py` 及其单元测试、CI 与文档引用；已发布的入场与待机成片保留超分结果，不再随仓库提供超分实现。
- 移除旧版程序水面待机脚本 `tools/make_standby.py` 及其 CI 与文档引用，仓库仅保留当前使用的 `tools/make_kling_standby.py`。
