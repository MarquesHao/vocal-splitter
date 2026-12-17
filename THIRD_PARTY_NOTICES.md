# 第三方组件与许可证说明

本项目自身的代码以 MIT 许可证发布（见 `LICENSE`）。它用到下列开源项目，
各自的版权与许可证归其原作者所有，本文件只做来源标注，不改变任何上游条款。

## 核心组件

| 组件 | 用途 | 来源 | 许可证 |
| --- | --- | --- | --- |
| Demucs (htdemucs) | 人声/伴奏分离模型与推理代码 | https://github.com/facebookresearch/demucs （维护分支 adefossez/demucs） | 代码 MIT（Copyright (c) Meta Platforms, Inc.） |
| Mel-Band RoFormer（人声权重） | 高质量模型权重 `vocals_mel_band_roformer.ckpt` | 训练者 Kimberley Jensen，Hugging Face 仓库 `KimberleyJSN/melbandroformer` | 模型卡标注 MIT（权重不随本仓库分发，见下节） |
| audio-separator | RoFormer 推理工具（独立 venv 子进程） | https://github.com/nomadkaraoke/python-audio-separator | MIT |
| PyTorch / torchaudio | 模型推理运行时 | https://pytorch.org | BSD-3-Clause |
| FastAPI / Starlette | Web 后端框架 | https://fastapi.tiangolo.com | MIT / BSD-3-Clause |
| Uvicorn | ASGI 服务器 | https://www.uvicorn.org | BSD-3-Clause |
| Pydantic | 数据校验（FastAPI 依赖） | https://docs.pydantic.dev | MIT |
| python-multipart | 文件上传解析 | https://github.com/Kludex/python-multipart | Apache-2.0 |
| NumPy | 数值计算 | https://numpy.org | BSD-3-Clause |
| ffmpeg | 音频格式转换（外部系统工具，需自行安装，本仓库不分发） | https://ffmpeg.org | LGPL-2.1+ / GPL（视构建而定） |
| MCP Python SDK（`mcp`） | `mcp/` 下 AI 接入服务的协议实现（跑在使用者机器上，不进服务端） | https://github.com/modelcontextprotocol/python-sdk | MIT |
| httpx | `mcp/` 服务调用 HTTP API 的客户端 | https://www.python-httpx.org | BSD-3-Clause |

## ⚠️ 关于 Demucs 模型权重（重要）

- **Demucs 的代码是 MIT，但预训练模型权重不在 MIT 覆盖范围内。**
  Demucs 维护者已明确说明（facebookresearch/demucs#327）：模型权重
  "not covered by the MIT license, and are provided only for scientific purposes"。
  其训练数据包含 MUSDB18-HQ（仅限教育/非商业用途，部分内容为 CC BY-NC-SA）
  以及约 800 首未公开歌曲。
- **本仓库不包含、也不分发任何模型权重**（`.gitignore` 已排除 `*.th` 等权重文件）。
  程序首次运行时会从官方源（或其 Hugging Face 镜像仓库 `adefossez/HTDemucs`）
  自动下载权重到使用者自己的机器上。
- 因此：**将本工具用于商业用途前，请自行评估模型权重的授权问题**；
  个人学习、科研用途与上游的提供方式一致。

## 关于 Mel-Band RoFormer 模型权重

- 权重由训练者 Kimberley Jensen 发布在其 Hugging Face 仓库
  `KimberleyJSN/melbandroformer`，模型卡标注 **MIT** 许可证；
  经 audio-separator（UVR 生态）分发，官方发布有 SHA-256 校验值可核对。
- **本仓库同样不分发这份权重**（`.gitignore` 已排除 `*.ckpt`），
  使用者自行从上述来源下载到 `roformer/models/` 后使用。

## 引用

如在论文或文章中使用 Demucs，请按上游要求引用：

- Rouard, Massa, Défossez, *Hybrid Transformers for Music Source Separation*, ICASSP 2023.
- Défossez, *Hybrid Spectrogram and Waveform Source Separation*, ISMIR 2021 Workshop on Music Source Separation.
- 训练数据：Rafii et al., *MUSDB18-HQ*, Zenodo, https://doi.org/10.5281/zenodo.3338373

## 界面设计

页面视觉与交互设计稿（`design/` 目录）由 AI 设计工具协助生成，代码实现为本项目原创。
