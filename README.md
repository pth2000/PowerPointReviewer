<div align="center">
  <img src="image/readme-banner.png" alt="演示文稿、播放按钮与语音波形组成的项目封面" width="100%">
  <h1>PowerPointReviewer</h1>
  <p>PowerPoint 讲稿朗读与审阅工具</p>

  <p>
    <a href="https://gitee.com/pth2000/PowerPointReviewer/releases">下载（Gitee）</a>
    &nbsp; · &nbsp;
    <a href="https://github.com/pth2000/PowerPointReviewer/releases/latest">下载（GitHub）</a>
    &nbsp; · &nbsp;
    <a href="#使用方法">使用方法</a>
    &nbsp; · &nbsp;
    <a href="CHANGELOG.md">更新日志</a>
    &nbsp; · &nbsp;
    <a href="https://github.com/pth2000/PowerPointReviewer/issues">反馈问题</a>
  </p>
</div>

![主界面：讲稿导入与播放控制（浅色 / 深色主题）](./image/screenshots.webp)

## 项目简介

一个基于PySide6实现的演讲稿朗读审阅工具，使用TTS引擎朗读PPT中的备注部分，从而辅助您进一步完善演讲的内容与措辞，助您顺利完成精彩的PPT演讲与展示。

## 基本特性

- 基于Python、PySide6、PySide6-Fluent-Widgets实现
- 支持从 PPT 备注导入演讲稿，也可从 Word / JSON 讲稿文件导入
- 支持编辑页内分隔符，用于在一页PPT中执行点击效果
- 支持朗读前显示倒计时，配合简短提示音
- 支持PPT同步翻页功能
- 支持悬浮控制条，放映时可控制播放、提词与快速跳页，并支持自动弹出与防录屏隐藏
- 支持停止朗读后重新从当前语句开始朗读
- 支持页码跳转
- 支持讲稿信息统计
- 支持文件拖入导入
- 支持导出 PPT备注、Markdown、SRT字幕、音频文件（逐条或合并）及工程包格式
- 支持通过 PowerPoint 导出或 OBS 录制制作演示视频
- 支持多TTS引擎切换、短句配音与参数独立保存
- 支持在线TTS引擎（Edge / 阿里百炼 / 千问复刻）
- 支持连接本机或其他设备部署的 qwentts.cpp 服务，合成讲稿配音
- 支持 AI 讲稿审校，兼容多种协议的在线与本地模型，也可与外部 AI 协作
- 支持历史记录与会话恢复，可重新关联移动或改名后的 PPT
- 支持更新 PPT 讲稿及 Word / JSON 往返编辑，复用未变更片段的配音
- 支持逐段审听配音，调整语速、音量和头尾留白
- 支持讲稿注释，以及生成前的空讲稿与点击动画校验，可在设置中开启或关闭
- 支持切换界面字体
- 支持自动检查更新与新版本通知，可在设置中关闭

## TTS引擎说明

当前内置5种引擎：

- 本地 TTSx3：离线可用，稳定，适合无网场景
- 在线 Edge-TTS：配置简单，音色自然，支持切换语言地区
- 在线 阿里百炼 CosyVoice：可配置模型/语速/音量/音调
- 在线 千问音色复刻：支持云端复刻音色，支持 Qwen-Audio-TTS 3.1 Flash、3.0 系列模型
- qwentts.cpp：连接已部署的服务，支持模型与音色读取、试听和批量合成

## 使用方法

1. 在设置页选择 TTS 引擎和发音人，试听后保存设置。
2. 在 PPT 备注中准备讲稿。一页内有点击动画时，用分隔符将备注分段，默认使用 `●`，可在主页修改。
3. 点击主页的“导入演示文稿”，或将文件拖入窗口，生成讲稿配音。
4. 点击“播放”审听，按需启用倒计时或同步翻页。
5. 在“实用工具”中逐段调整配音、优化讲稿，或导出文档、字幕、音频和视频。

首次使用可查看入门指引，完成后可继续了解进阶技巧。两种指引均可在“设置 → 常规 → 使用指引”中重新查看。

仅处理讲稿时，可在设置中关闭“自动生成配音”，直接编辑和导出讲稿。

### 修改讲稿

修改并保存 PPT 备注后，点击主页的更新提醒，或在导入菜单中选择“更新 PPT 讲稿”。确认后会替换当前讲稿，包括已有的编辑和 AI 改写。更新沿用当前历史记录，复用未变更片段的配音，并保留所在页。

Word / JSON 讲稿可导出编辑后再导入，按页更新已关联 PPT 的讲稿。未关联 PPT 时也可独立导入和播放配音，同步翻页、视频导出和写回 PPT 备注需先关联文稿。

### 恢复历史记录

从导入菜单的“历史记录列表”可恢复已有讲稿和配音。PPT 移动或改名后，可在记录中点击“关联 PPT”重新选择。

### 调整配音

在“实用工具 → 配音审听”中，可逐段或批量调整语速、音量和头尾留白。对比试听后点击“采用新配音”，调整将用于正常播放和导出。

![配音审听（深色 / 浅色主题）](./image/screenshot-audio-review.webp)

### 悬浮控制条

点击主窗口右上角的悬浮图标可切入悬浮控制条，在 PowerPoint 或 WPS 全屏放映时控制播放、翻页、重播本页或点击页码快速跳页，并可展开讲稿区作为提词器。支持横纵向切换、调节提词字号与窗口尺寸，以及双击手柄收起为迷你胶囊。

在“设置 → 放映控制”或悬浮条的“更多”菜单中，可开启“放映时自动弹出悬浮条”、选择多屏显示屏幕，以及开启“防录屏隐藏悬浮条”避免在录屏或屏幕共享中露出。

### 导出视频

在“实用工具 → 导出 → 演示视频”中，选择 PowerPoint 导出或 OBS 录制。导出时可添加字幕。

| 方式 | 特点 | 使用条件与注意事项 |
| --- | --- | --- |
| PowerPoint 导出 | 保留动画和转场，可在后台生成视频 | 需要 Windows 桌面版 Microsoft PowerPoint 2016 或更新版本。耗时取决于视频长度、画面复杂度和导出设置，特殊动画可尝试 OBS 录制 |
| OBS 录制 | 录制实际放映效果，支持 PowerPoint 和 WPS 演示 | 需安装 OBS Studio 28 或更新版本。通常需要与成片时长接近的时间，放映卡顿也会体现在视频中 |

## AI 讲稿审校

在“实用工具 → AI 讲稿审校”中选择页面与审校场景。“朗读纠错”重点修正容易误读的缩写、数字和单位；其他场景包括口语顺稿、精简提炼，也可自定义场景。

支持配置多种协议的在线或本地 AI 接口直接审校，也可导出审校任务并在其他 AI 中处理后导回。审阅时可在原文中逐条采用、忽略或直接编辑修改，选中任意词语获取 AI 推荐读法并试听，或维护个人词典统一术语，确认后应用到讲稿。

![AI 讲稿审校工作台（浅色 / 深色主题）](./image/screenshot-ai-studio.webp)

## 格式规范

为了便于快速上手，本项目提供PPT模板和Word模板，在本项目的`example`目录下。

您可以使用本软件导入，快速预览效果，了解其实现方式。

## 进阶使用

### 本地 NaturalVoiceSAPIAdapter 接入

在Windows系统中，“本地 · TTSx3”通过调用 SAPI 5 text-to-speech (TTS) engine 实现，默认引擎均为微软的普通语音包，发音较为生硬。

推荐本地部署[NaturalVoiceSAPIAdapter](https://github.com/gexgd0419/NaturalVoiceSAPIAdapter)，能够为本软件提供微软自然语音的SAPI 5 TTS引擎。下载本地自然语音包后，启动相关功能即可，具体部署方法请参见该项目文档。

### qwentts.cpp 服务接入

兼容 [ServeurpersoCom 原始项目](https://github.com/ServeurpersoCom/qwentts.cpp) 与 [Panda-Panta Windows 便携版](https://github.com/Panda-Panta/qwentts.cpp/releases)。模型下载和服务启动在 qwentts.cpp 中完成，本软件负责连接服务并生成讲稿音频。

1. 按对应项目说明准备 GGUF 模型并启动服务。Windows 便携版可解压后运行 `Qwen3-TTS-Launcher.exe`，选择模型、语言并启动；原始项目使用 `tts-server` 启动 HTTP 服务。
2. 在本软件设置页选择“自部署 · qwentts.cpp”，填写服务地址。本机服务默认 `http://127.0.0.1:8080`，连接其他设备时请填写该设备的服务地址。
3. 点击“测试连接”，读取当前模型与音色，再选择音色。
4. 按需调整设置，点击试听确认效果，再保存设置。
5. 导入讲稿或重新生成音频。

使用 Windows 便携版的 Base 克隆模型时，可先在服务网页中创建复刻音色，再回本软件刷新音色列表。

## 如何打包

本项目提供 Windows 64 位可执行文件。源码运行使用 uv 管理 Python 3.14 和项目依赖。安装 [uv](https://docs.astral.sh/uv/getting-started/installation/) 后，在项目目录执行：

```shell
uv sync
uv run main.py
```

仅生成程序目录：

```shell
uv sync --group build
uv run --group build python -m PyInstaller PowerPointReviewer.spec
```

如需生成安装器、便携包和增量更新包，先安装 .NET SDK 与 Velopack CLI（`vpk`），再执行：

```shell
uv run --group build build.py --notes CHANGELOG.md
```

最新版本的更新内容见 [CHANGELOG.md](CHANGELOG.md)。开发者可参阅 [开发说明](docs/development.md) 与 [发布流程](docs/releasing.md)。

如果遇到任何bug，或者有任何建议，欢迎提交issue，谢谢。
