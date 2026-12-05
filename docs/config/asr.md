# ASR 配置指南

语音识别（ASR）配置详解。

## 支持的 ASR 引擎

| 引擎 | 特点 | 推荐场景 |
|------|------|---------|
| **FasterWhisper** | 准确度高，支持GPU | 推荐使用 |
| **WhisperCpp** | 轻量级 | CPU环境 |
| **Whisper API** | 云端服务 | 无需本地模型 |
| **B接口/J接口** | 免费在线 | 快速测试 |
| **Haas-ja-v1.0 / Qwen3-ASR-1.7B** | 本地日语识别，需要 Windows | 日语视频与音频 |

## 本地日语转录（Windows）

这两个选项使用 CrispASR 的 Windows x86_64 Vulkan 版和单独下载的 GGUF 文件。转录时使用日语，生成的日文字幕可以进入原有的字幕优化和翻译流程。

1. 下载 [CrispASR v0.8.56](https://github.com/CrispStrobe/CrispASR/releases/tag/v0.8.56) 的 `crispasr-windows-x86_64-vulkan.zip`，将其中的 `crispasr-windows-x86_64-vulkan` 文件夹解压到 `external-asr/crispasr/`。
2. 将所需的 GGUF 文件放到 `external-asr/`。Haas 使用 [haas-ja-v1.0-q8_0.gguf](https://huggingface.co/cstr/Haas-ja-v1.0-GGUF/blob/main/haas-ja-v1.0-q8_0.gguf)，Qwen 使用 [qwen3-asr-1.7b-q8_0.gguf](https://huggingface.co/cstr/qwen3-asr-1.7b-GGUF/blob/main/qwen3-asr-1.7b-q8_0.gguf) 和 [qwen3-forced-aligner-0.6b-q4_k.gguf](https://huggingface.co/cstr/qwen3-forced-aligner-0.6b-GGUF/blob/main/qwen3-forced-aligner-0.6b-q4_k.gguf)。对齐模型用于生成 Qwen 的字幕时间轴。
3. 安装版默认从 `%LOCALAPPDATA%\VideoCaptioner\VideoCaptioner\external-asr` 读取文件，源码版默认使用 `AppData/external-asr`。如果文件已下载到其他位置，启动前将 `VIDEOCAPTIONER_JAPANESE_ASR_DIR` 设为该目录的完整路径。
4. 在「语音转录」的引擎菜单里选择模型。转录需要 FFmpeg，可以使用应用的 Faster Whisper 目录内自带的 FFmpeg，也可以从 `PATH` 找到已安装的版本。

## 模型下载

待补充...

## 配置参数

待补充...

---

相关文档：
- [快速开始](/guide/getting-started)
- [LLM 配置](/config/llm)
