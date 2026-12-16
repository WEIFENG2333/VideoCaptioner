# 本地修改说明（基于上游 master 的 fork 累积改动）

本文档汇总本 fork 相对上游 <https://github.com/WEIFENG2333/VideoCaptioner> 的全部改动，
按主题分组。对应 PR：https://github.com/WEIFENG2333/VideoCaptioner/pull/1223

## 1. 识别引擎（ASR）

### 1.1 新增云端引擎
- **阿里百炼 [API]**（`core/asr/aliyun_asr.py`）：paraformer-v2 异步转写；
  本地文件先走官方临时上传（getPolicy + OSS PostObject）得 `oss://` URL，
  再提交转写任务并轮询；需百炼 API Key。
- **腾讯云语音 [API]**（`core/asr/tencent_asr.py`）：录音文件识别极速版，
  本地音频直传（≤100MB/2 小时，同步返回，word_info=3 字幕级分句）；
  需 SecretId/SecretKey/AppID。

### 1.2 新增本地引擎
- **本地开源模型**（`core/asr/sherpa_onnx.py`）：sherpa-onnx 纯 CPU 推理，
  支持阿里开源的 SenseVoice / Paraformer / Qwen3-ASR（ONNX 导出）；
  设置页可一键下载模型包（GitHub 直连失败自动切国内镜像）。
- 推理设备选项 `cpu / cuda`；非 NVIDIA 机器选 cuda 自动回退 CPU。

### 1.3 既有引擎修复/增强（1.3.3 移植）
- WhisperCpp 运行设备改为 **AMD / NVIDIA / CPU**（不再用 -1/0 索引），
  AMD 走 Vulkan 二进制；`core/asr/backends.py` 新增设备规划与厂商匹配。
- 多语言混合音频：按静音分段、逐段检测语言（`core/asr/audio_chunker.py`）。
- `WhisperModelEnum` 补回 **large-v3 / large-v3-turbo** 条目（国内镜像可用性已验证）。
- 模型可用性检查同时考虑**自定义模型目录**（不再误删非默认目录的模型）。
- FasterWhisper：非 NVIDIA 机器选 cuda 自动回退 CPU，设置页加说明。

## 2. 时间轴对轴（新增，默认开启）

- 设置 → 转录配置 → 「时间轴对轴」开关（`timeline_align`）。
- 原理：转录完成后对整段音频跑一次 ffmpeg 静音检测，
  字幕**起点落在静音里**（提前出现干等对话）→ 推到语音开始处；
  **终点落在静音里**（讲完拖长尾）→ 拉回语音结束处；
  两端留 100ms 缓冲，吸附过短则保留原值；与引擎无关。
- 实现：`core/asr/audio_chunker.py::snap_segments_to_speech`，
  在 `core/asr/transcribe.py` 转录收尾处调用（结果包回 `ASRData`）。

## 3. 字幕与样式

- 字幕样式页恢复列出**全部系统字体**（旧版行为；内置字体置顶）。
- 旧版 ASS V4+ 样式可迁移：新版样式目录支持用户自放 `<名称>.json`
  （ASS 模式 schema 与旧版 txt 字段一一对应）。

## 4. 系统代理与本地 LLM（修复 502）

- **问题**：Windows 上 httpx(trust_env=True) 会从**注册表**读系统代理（如 Clash），
  发往本机 LLM 服务（如 `127.0.0.1:xxxx`）的请求被代理转发后返回 502。
- **修复**：指向本机（localhost/127.0.0.1/::1）的客户端一律 `trust_env=False`
  （LLM 主客户端、检查连接、Whisper 检查三处）；`config.py` 增加
  `NO_PROXY=localhost,127.0.0.1,::1` 兜底。远程 API 仍正常走代理。

## 5. 版本公告修复

- 作者版本服务器返回字段是 `version`，上游代码读 `latest_version` 读不到就
  回退本地版本号，导致每次新装都弹旧版（1.3.3）公告；已改为读取真实字段。

## 6. 任务完成后关机（新增，默认关）

- 设置 → 个性化 → 「任务完成后关机」：单文件转录或批量任务全部完成后
  预约 60 秒关机（`shutdown /s /t 60`，可 `shutdown /a` 取消）。

## 7. 打包与工程

- `VideoCaptioner.spec`：`console=False`（启动不再弹黑窗口）；
  内嵌应用图标（绿色剪刀）；`sherpa_onnx / onnxruntime` 加入 hiddenimports。
- `.gitignore` 补 `artifacts/`；pyproject/uv.lock 增加 sherpa-onnx 依赖。
- 构建命令与作者 CI 一致：`uv run --with pyinstaller pyinstaller VideoCaptioner.spec`。

## 8. 质量门禁（与作者 CI 对齐，全部通过）

- `uv run ruff check videocaptioner/` ✅
- `uv run pyright videocaptioner/cli/` ✅ 0 错误
- `uv run pytest tests/test_cli tests/test_dubbing` ✅ 79 通过
- `uv build` ✅
- 作者桌面冒烟脚本 `scripts/smoke_desktop.py` ✅（软/硬字幕合成验证）