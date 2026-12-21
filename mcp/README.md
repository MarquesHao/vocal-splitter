# vocal-splitter MCP 服务（AI 接入）

让 AI 助手（Claude Code、Claude Desktop 等支持 MCP 的客户端）直接调用
人声分离：你说一句「把这首歌的人声分离出来」，AI 自己上传、等待、
把人声和伴奏文件下载回你的电脑。

这个程序跑在**你自己的机器上**（stdio 传输），通过 HTTP 调用一个
vocal-splitter 实例——可以是你自建的，也可以是公开演示站。
服务端不需要任何改动。

## 工具

| 工具 | 作用 |
| --- | --- |
| `submit_separation(file_path, model="demucs")` | 上传本地音频/视频提交分离，返回 `job_id` 与预计耗时 |
| `get_separation_result(job_id, output_dir="")` | 查状态；完成后下载人声/伴奏（mp3+wav，视频任务含回填 MP4）到本地，返回文件路径 |

模型二选一，提交时定：

- **demucs**（默认，快速）：质量稳定，3 分钟的歌约 2 分钟；伴奏串音略多。
- **roformer**（高质量）：人声更干净、串音更少；慢很多，3 分钟的歌约 17 分钟。

分离是异步的：先 submit 拿 `job_id`，再轮询 get_separation_result
（建议间隔 20–30 秒）。结果在服务端只保留 2 小时，及时取。
音频支持 mp3/wav/m4a/flac/ogg/aac（不超过 40MB）；视频支持
mp4/mov/mkv/webm/avi（不超过 100MB，自动抽声音分离并回填产出
人声版/伴奏版 MP4）。

## 安装

需要 Python 3.10+。

```bash
cd mcp
python3 -m venv venv
venv/bin/pip install -r requirements.txt
```

## 配置

环境变量 `VOCAL_SPLITTER_URL` = 实例的完整基址（含令牌路径），例如
`http://your-host:18765/<token>`。自建实例的令牌就是你 `.env` 里的
`VS_TOKEN`；用公开演示站则填演示链接去掉结尾斜杠。

### Claude Code

```bash
claude mcp add vocal-splitter \
  -e VOCAL_SPLITTER_URL=http://your-host:18765/<token> \
  -- /path/to/vocal-splitter/mcp/venv/bin/python /path/to/vocal-splitter/mcp/server.py
```

### Claude Desktop

编辑 `claude_desktop_config.json`，在 `mcpServers` 里加：

```json
{
  "mcpServers": {
    "vocal-splitter": {
      "command": "/path/to/vocal-splitter/mcp/venv/bin/python",
      "args": ["/path/to/vocal-splitter/mcp/server.py"],
      "env": {
        "VOCAL_SPLITTER_URL": "http://your-host:18765/<token>"
      }
    }
  }
}
```

其他支持 MCP（stdio）的客户端同理：命令是上面这条 python + server.py，
环境变量带上 `VOCAL_SPLITTER_URL` 即可。

## 说明

- 限流与网页版一致：任务串行排队（同时最多 4 个在排队/处理），
  单 IP 每小时最多提交 5 次。被限流时工具会明确告诉 AI 等多久再试。
- 音频会上传到你配置的那个实例处理；介意的话就自建实例，音频不出自己的机器。
