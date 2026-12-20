# 第三方素材与许可声明（NOTICE）

本文件是 [README](../README.md) 与 [LICENSE](../LICENSE) 的补充说明，用于区分项目作者原创内容与第三方素材的适用范围。如本文件与具体权利人的要求不一致，以权利人的要求为准。

## MIT 许可覆盖的内容

[LICENSE](../LICENSE) 中的 MIT License 适用于项目作者编写的源代码与项目文档，包括但不限于：

- 主站页面与交互：`index.html`、`site.css`、`site.js`；
- 开发与校验工具：`tools/serve.mjs`、`tools/check.mjs`；
- 媒体处理脚本：`tools/make_kling_standby.py`、`tools/upscale_video.py`、`tools/make_standby.py`；
- 项目文档：根目录 `README.md` 以及 `docs/` 下的 `CONTRIBUTING.md`、`CODE_OF_CONDUCT.md`、`SECURITY.md`、`SUPPORT.md`、`CHANGELOG.md`、本文件与 `intro-water-frame-analysis.md`；
- 项目作者编写的提示词文本：`kling-input/prompt*.txt`。

上述代码和文档的 MIT 许可是**软件与文档的版权许可**，不包含任何第三方商标、角色、音乐、美术素材或 AI 平台的权利。

## 不包含在 MIT 许可内的内容

以下内容含有《女神异闻录3 Reload》（PERSONA3 RELOAD）相关的游戏名称、角色、商标、画面、美术素材或其衍生内容，版权及相关权利归原权利人（包括但不限于 ATLUS / SEGA 及其关联方）所有，**不适用 MIT License**：

- `assets/` 下的视频、图片与图标等站点资源，包括入场视频 `assets/dive.mp4`、待机视频 `assets/standby.mp4` 及其截图素材；
- `kling-input/` 下的首尾帧参考图（如 `first.png`、`first.jpg`、`last.png`、`last.jpg`），它们由游戏画面或游戏画面衍生的参考帧整理而来；
- `exports/` 下的超分对照、过程证据、逐帧分析图、录屏与派生视频；
- 任何由上述素材、提示词或可灵 AI 等第三方平台生成、截取、整理得到的画面、视频或音频，以及其中出现的游戏角色、名称、标志与美术表达。

`kling-input/prompt*.txt` 的**文本本身**由项目作者编写，按 MIT 许可提供；但提示词中提及的游戏角色、商标与美术元素不因此获得任何授权，提示词生成的输出画面也不自动归入 MIT 范围。使用可灵 AI 或其他第三方平台时，还应遵守对应平台的服务条款与内容政策。

## 项目定位与使用边界

- 本项目是**非官方、非商业的同人概念演示**，与 ATLUS / SEGA 无关联，也未获其认可或背书。
- “非商业”是项目定位与素材使用的声明，**不是对 MIT 许可代码的额外限制**；对作者原创代码与文档仍按 MIT 许可处理。
- 公开托管本仓库或可访问在线演示，不等于向任何人授予第三方游戏素材的再分发、商用、改编或转授权许可。
- 如需复用、再发布或商用任何第三方素材、AI 生成画面或其中的角色/商标，请自行向相应权利人确认授权。
- 如权利人认为仓库中的某项素材需要移除或替换，请通过仓库 Issue 联系维护者；我们会尊重权利人的要求并及时处理。
