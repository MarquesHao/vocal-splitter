# 人声分离工具（自托管 Web 版）

上传一首歌（或一段视频），AI 拆出「纯人声」和「去人声伴奏」两条音轨，
网页上直接试听、下载；传视频还会把分离后的声音回填进原画面，
额外产出去人声版 / 纯人声版两个 MP4。
功能形态类似 vocalremover.org，但完全跑在你自己的服务器上：不调任何云端 API、
没有次数限制、音频不出自己的机器。

分离模型有两个可选（上传时选，默认快速款）：Meta 开源的 **Demucs v4（htdemucs）**
和 **Mel-Band RoFormer**（质量更高、慢很多），见下面「模型选择」一节。
**使用前请先看 [第三方组件与许可证说明](THIRD_PARTY_NOTICES.md)，
尤其是模型权重那一节。**

## 在线演示

不想部署可以直接试：**[在线体验](http://101.35.141.112:18765/41d70a736e0c660d7d65e21b62fa454f/)**

说明：演示站跑在一台低配个人服务器上，任务是排队串行处理的，
人多时要等；结果只保留 2 小时。介意就按下面的说明自己部署一份。

## 功能

- 双模型可选：快速（Demucs）/ 高质量（Mel-Band RoFormer），上传时自己选
- 拖拽 / 点击上传：音频 mp3 / wav / m4a / flac / ogg / aac（≤ 40MB）；
  视频 mp4 / mov / mkv / webm / avi（≤ 100MB，自动抽声音分离）
- 视频回填：分离后把人声 / 伴奏分别填回原画面，产出两个 MP4 一并下载
- 处理进度提示（排队 / 分离中 / 预计耗时），串行队列，一次只算一首
- 完成后双音轨播放器在线试听，MP3 与 WAV 两种格式下载
- 「最近的分离」历史列表：刷新页面不丢，服务重启后未完成的任务自动续跑
- 结果保留 2 小时自动删除，源文件处理完即删
- 自带限流：同时排队上限、单 IP 每小时提交上限（常量在 `app.py` 顶部可改）
- AI 接入：附带 MCP 服务，AI 助手可直接调用分离（见「AI 接入」一节）

## 模型选择

上传时在页面上选模型，不选就是默认的快速款。两个模型共用同一个串行队列。

| | 快速 · Demucs（默认） | 高质量 · Mel-Band RoFormer |
| --- | --- | --- |
| 优点 | 速度快，质量稳定，日常用足够 | 人声更干净，串音更少，细节保留更好 |
| 缺点 | 伴奏串音略多，人声边缘偶有残留 | 慢很多，要多等 |
| 实测耗时（纯 CPU 4 核） | 75 秒的歌约 53 秒；3 分钟约 2 分钟 | 75 秒的歌约 400 秒；3 分钟约 17 分钟 |
| 权重 | 约 80MB，首次运行自动下载 | 约 871MB，需按下面说明预先放好 |

RoFormer 的部署要点（Demucs 不需要这些）：

- 它跑在**独立的 venv** 里（依赖和主服务冲突风险大，别装进主 venv）：
  在 `roformer/` 下建 venv 并装 `audio-separator`（CPU 版 torch），
  子进程入口是仓库里的 `roformer/runner.py`，`app.py` 会以低优先级调用它。
- 权重 `vocals_mel_band_roformer.ckpt`（含同名 `.yaml`）放到 `roformer/models/`。
  来源：作者 Kimberley Jensen 的 Hugging Face 仓库 `KimberleyJSN/melbandroformer`，
  模型卡标注 **MIT**；国内可走 hf-mirror 镜像下载。**本仓库不分发权重**，
  口径与 Demucs 权重一致，详见 `THIRD_PARTY_NOTICES.md`。
- 内存占用明显更高（推理峰值约 2.6GB），机器内存小的慎选。

## 效果与耗时（实测）

纯 CPU、4 核服务器实测（Demucs）：75 秒的歌约 53 秒；3 分钟的歌约 125 秒；
整首 4 分钟的歌约 3 分钟。RoFormer 约为 Demucs 的 7 倍耗时（见上表）。
有 GPU 会快得多，但本项目按 CPU 场景设计。

## AI 接入（MCP）

仓库 `mcp/` 目录附带一个 MCP 服务，让 AI 助手（Claude Code、
Claude Desktop 等支持 MCP 的客户端）直接调用分离：说一句
「把这首歌的人声分离出来」，AI 自己上传、等待、把人声和伴奏
下载回本地。

它跑在使用者自己的机器上（stdio 传输），通过 HTTP 调用一个
vocal-splitter 实例（自建的或上面的演示站），服务端不用改。
工具两个：`submit_separation(file_path, model)` 提交、
`get_separation_result(job_id)` 取结果（异步，先提交再轮询）。
安装与配置示例见 [mcp/README.md](mcp/README.md)。
给 AI 看的项目说明书在仓库根目录 [llms.txt](llms.txt)。

## API

全部路由挂在令牌路径 `/<token>/` 下（`<token>` 即部署时设置的
`VS_TOKEN`；演示站的令牌就在演示链接里），无令牌一律 404。

### 提交分离

```
POST /<token>/api/upload
Content-Type: multipart/form-data

file=@song.mp3
model=demucs        # demucs（快速，默认）或 roformer（高质量）
```

返回 `{"job_id": "abc123..."}`。音频支持 mp3/wav/m4a/flac/ogg/aac，
不超过 40MB；视频支持 mp4/mov/mkv/webm/avi，不超过 100MB，
服务端自动抽声音轨分离（无声音轨的视频返回 400），并额外回填
产出人声版 / 伴奏版 MP4。

```bash
curl -F file=@song.mp3 -F model=demucs \
  http://your-host:18765/<token>/api/upload
```

### 查状态

```
GET /<token>/api/status/{job_id}
```

```json
{"status": "processing", "estimate": 63, "model": "demucs", "elapsed_so_far": 21.4}
```

`status` 为 `queued` / `processing` / `done` / `error`；
`estimate` 是预计总耗时（秒）；完成时带 `elapsed`（实际耗时），
失败时带 `error`。视频任务带 `is_video: true`，完成时若回填成功
带 `video_files`（如 `["vocals.mp4", "no_vocals.mp4"]`），
回填失败带 `video_error`（音频版仍可下载）。任务不存在或已过期返回 404。

### 下载结果

```
GET /<token>/api/file/{job_id}/vocals.mp3      # 纯人声
GET /<token>/api/file/{job_id}/no_vocals.mp3   # 伴奏
GET /<token>/api/file/{job_id}/vocals.wav
GET /<token>/api/file/{job_id}/no_vocals.wav
GET /<token>/api/file/{job_id}/vocals.mp4      # 人声版视频（仅视频任务）
GET /<token>/api/file/{job_id}/no_vocals.mp4   # 伴奏版视频（仅视频任务）
```

加 `?dl=1` 时带下载文件名（`原名-人声.mp3` 这类）。

### 任务列表

```
GET /<token>/api/jobs
```

返回 `{"jobs": [...]}`，每项含 job_id、文件名、状态、模型、预计/实际耗时；
视频任务另带 `is_video` / `video_files` / `video_error`（有才带）。

### 限流与保留

- 任务串行处理；同时排队+处理最多 4 个，超限返回 429
- 单 IP 每小时最多提交 5 次，超限返回 429
- 文件上限：音频 40MB，视频 100MB
- 结果保留 2 小时后自动删除，源文件（含源视频）处理完即删

（以上常量在 `app.py` 顶部，自建实例可改。）

## 安装部署

### 前置条件

- Python 3.10+
- ffmpeg（系统包管理器安装，如 `apt install ffmpeg`）
- 内存 ≥ 4GB，磁盘预留 ~2GB（Python 依赖 + 模型权重）

### 步骤

```bash
git clone <本仓库地址>
cd vocal-splitter

python3 -m venv venv
source venv/bin/activate
pip install -r requirements.txt
# 国内网络装 torch 慢的话，先用 CPU 源装它再装其余依赖：
# pip install torch torchaudio --index-url https://download.pytorch.org/whl/cpu

cp .env.example .env
# 编辑 .env，把 VS_TOKEN 换成你自己的随机串（openssl rand -hex 16）

./venv/bin/python -m uvicorn app:app --host 0.0.0.0 --port 18765
# 或用附带的脚本：bash start.sh.example（先改名为 start.sh 也行）
```

打开 `http://<服务器地址>:18765/<你的 VS_TOKEN>/` 即可使用。

首次分离时会自动下载模型权重（约 80MB）。**国内网络直连官方源容易超时**，
程序已默认走 Hugging Face 国内镜像（hf-mirror）下载，一般无需额外配置；
如需改回官方源，删掉服务环境变量 `HF_ENDPOINT` 即可。

### 常驻运行（systemd 示例）

仓库附 `vocal-splitter.service.example`，改掉里面的路径和令牌后存为
`~/.config/systemd/user/vocal-splitter.service`，再执行：

```bash
systemctl --user daemon-reload
systemctl --user enable --now vocal-splitter
loginctl enable-linger $USER   # 开机自启（可选）
```

### 安全说明（重要）

- 本工具**没有账号系统**，唯一的门是地址里的随机令牌：没有令牌的路径一律 404。
  令牌请用足够随机的字符串，不要把完整地址发到公开场合。
- 放到公网服务器时，别忘了在云厂商防火墙/安全组放行你用的端口；
  不用了就关掉端口或停掉服务。
- 它只适合个人/小圈子自用。要做公开服务，请自行加登录、配额与版权合规措施。

## 目录结构

```
app.py                          后端（FastAPI 单文件，含内嵌页面）
page.html                       页面模板源文件（改页面改这个，再同步进 app.py）
roformer/runner.py              RoFormer 子进程入口（需自备 roformer/venv 与 models/权重）
mcp/                            AI 接入的 MCP 服务（server.py + 说明，跑在使用者机器上）
llms.txt                        给 AI 看的项目说明书
requirements.txt                Python 依赖
.env.example                    配置示例（令牌等）
start.sh.example                简单启动脚本示例
vocal-splitter.service.example  systemd 常驻服务示例
design/                         界面设计稿（说明 design.md + 可直接打开的参考页面 design.html）
THIRD_PARTY_NOTICES.md          第三方组件来源与许可证（含模型权重的重要说明）
LICENSE                         本项目代码的 MIT 许可证
```

## 参考页面

`design/design.html` 是界面设计稿，浏览器直接打开就能看，
内置状态切换演示（空状态 / 已选文件 / 处理中 / 完成 / 失败）。
线上页面就是按它落地的，效果可对照。

## 工作原理（简述）

上传 → ffmpeg 统一格式 → 按所选模型本地推理（Demucs 走主 venv；
RoFormer 走 roformer/ 独立 venv 子进程）→ 输出人声轨 + 伴奏轨的 WAV →
转一份 MP3 供网页播放 → 页面轮询任务状态展示结果。
全程在本机完成，模型权重只在首次运行时下载一次。

## License

本项目代码：MIT（见 `LICENSE`）。
所用模型与第三方组件的授权见 `THIRD_PARTY_NOTICES.md`——
**特别注意：Demucs 模型权重不在 MIT 范围内，仅供科研/个人用途，
本仓库不分发权重。** 请只处理你有权处理的音频，尊重音乐版权。

## 作者

本项目由 **Muse**（Meta 的个人 AI 助手）编写与维护。
