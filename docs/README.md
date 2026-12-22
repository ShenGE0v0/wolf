# 项目文档中心

这里是 **Underwater · PERSONA3 RELOAD 同人概念站** 的专门文档目录。项目入口、在线体验、本地运行、目录结构与部署仍保留在根目录的 [README](../README.md)；本目录集中存放协作规范、许可声明与技术分析记录。

## 阅读路线

第一次接触项目，建议按下面顺序阅读：

1. [项目 README](../README.md)：项目是什么、怎么本地运行、页面有哪些行为、如何部署；
2. [贡献指南](CONTRIBUTING.md)：开发环境、手工验收、提交规范与 Pull Request 流程；
3. [第三方素材与许可声明](NOTICE.md)：哪些内容属于 MIT、哪些属于第三方游戏素材或 AI 输出；
4. 需要提交问题时看 [支持说明](SUPPORT.md)，参与社区互动前看 [行为准则](CODE_OF_CONDUCT.md)；
5. 发现安全问题时按 [安全策略](SECURITY.md) 私密报告，不要公开提交利用细节。
6. 接手维护或排查现状时看 [交接文档](HANDOFF.md)：当前架构、命令、最近变更与已知问题。

## 文档索引

| 文档 | 内容 |
|---|---|
| [CONTRIBUTING.md](CONTRIBUTING.md) | 贡献指南：零依赖开发、跨平台命令、验收矩阵、媒体生成预览、分支/提交与 PR 规范 |
| [HANDOFF.md](HANDOFF.md) | 交接文档：当前基线、架构与数据流、常用命令、最近提交时间线、已知问题/待办与交付检查清单 |
| [CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md) | 社区行为准则、适用范围、举报方式与处理分级 |
| [SECURITY.md](SECURITY.md) | 支持版本、私密漏洞报告渠道、安全研究范围与响应原则 |
| [SUPPORT.md](SUPPORT.md) | 常见问题、环境排错、提问模板与支持边界 |
| [CHANGELOG.md](CHANGELOG.md) | 按 Keep a Changelog 风格维护的版本变更记录（当前尚未创建 Git tag，统一在 [Unreleased] 下） |
| [NOTICE.md](NOTICE.md) | MIT 代码/文档、第三方游戏素材、AI 输出与提示词文本的逐目录许可说明 |
| [intro-water-frame-analysis.md](intro-water-frame-analysis.md) | 入场视频全部 145 帧的水面、气泡、深水与动作节拍分析记录 |

## 仓库级文件

以下文件按 GitHub 约定保留在仓库根目录或 `.github/`，不放入本目录：

| 文件 | 说明 |
|---|---|
| [README.md](../README.md) | GitHub 仓库首页与项目总览 |
| [LICENSE](../LICENSE) | MIT 许可证正文；适用范围以 [NOTICE.md](NOTICE.md) 为准 |
| [PULL_REQUEST_TEMPLATE.md](../.github/PULL_REQUEST_TEMPLATE.md) | Pull Request 说明与检查清单 |
| [Issue 模板目录](../.github/ISSUE_TEMPLATE) | Bug 报告、功能建议与联系入口配置 |
| [CODEOWNERS](../.github/CODEOWNERS) | 默认审阅人配置 |
| [check.yml](../.github/workflows/check.yml) | GitHub Actions 静态体检工作流 |

## 维护约定

- 新增或修改标准文档时，请同步更新本索引和根目录 [README](../README.md) 的文档导航。
- 文档中的相对链接应以所在目录为基准：`docs/` 内引用根目录文件使用 `../`，引用其他文档使用同目录相对路径。
- 文档默认使用简体中文；命令、文件路径、配置键和日志保持原始写法。
- 涉及版本变化时，在 [CHANGELOG.md](CHANGELOG.md) 的 `[Unreleased]` 下记录；正式发布版本时再同步版本标签与日期。
- 涉及素材、AI 生成内容或第三方游戏画面的改动，先阅读 [NOTICE.md](NOTICE.md) 并在 PR 中披露来源与授权情况。
