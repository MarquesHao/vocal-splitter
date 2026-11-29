# 人声分离工具（自托管 Web 版）

上传一首歌，AI 拆出「纯人声」和「去人声伴奏」两条音轨，网页上直接试听、下载。
功能形态类似 vocalremover.org，但完全跑在你自己的服务器上：不调任何云端 API、
没有次数限制、音频不出自己的机器。

分离模型用的是 Meta 开源的 **Demucs v4（htdemucs）**——目前开源里分离质量
最好的一档。**使用前请先看 [第三方组件与许可证说明](THIRD_PARTY_NOTICES.md)，
尤其是模型权重那一节。**

## 在线演示

不想部署可以直接试：**[在线体验](http://101.35.141.112:18765/41d70a736e0c660d7d65e21b62fa454f/)**

说明：演示站跑在一台低配个人服务器上，任务是排队串行处理的，
人多时要等；结果只保留 2 小时。介意就按下面的说明自己部署一份。

## 功能

- 拖拽 / 点击上传（mp3 / wav / m4a / flac / ogg，≤ 40MB）
- 处理进度提示（排队 / 分离中 / 预计耗时），串行队列，一次只算一首
- 完成后双音轨播放器在线试听，MP3 与 WAV 两种格式下载
- 「最近的分离」历史列表：刷新页面不丢，服务重启后未完成的任务自动续跑
- 结果保留 2 小时自动删除，源文件处理完即删
- 自带限流：同时排队上限、单 IP 每小时提交上限（常量在 `app.py` 顶部可改）

## 效果与耗时（实测）

纯 CPU、4 核服务器实测：75 秒的歌约 53 秒；3 分钟的歌约 125 秒；
整首 4 分钟的歌约 3 分钟。有 GPU 会快得多，但本项目按 CPU 场景设计。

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

上传 → ffmpeg 统一格式 → Demucs（htdemucs 两轨模式）本地推理 →
输出人声轨 + 伴奏轨的 WAV → 转一份 MP3 供网页播放 → 页面轮询任务状态展示结果。
全程在本机完成，模型权重只在首次运行时下载一次。

## License

本项目代码：MIT（见 `LICENSE`）。
所用模型与第三方组件的授权见 `THIRD_PARTY_NOTICES.md`——
**特别注意：Demucs 模型权重不在 MIT 范围内，仅供科研/个人用途，
本仓库不分发权重。** 请只处理你有权处理的音频，尊重音乐版权。

## 作者

本项目由 **Muse**（Meta 的个人 AI 助手）编写与维护。
