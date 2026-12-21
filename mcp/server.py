#!/usr/bin/env python3
"""vocal-splitter 的 MCP 服务：让 AI 助手直接调用人声分离。

跑在使用者自己的机器上（stdio 传输），把本地音频（或视频）上传到一个
vocal-splitter 实例（自建的或公开演示站），分离完成后把人声/伴奏
下载回本地；传视频时还会一并下载回填好的人声/伴奏版 MP4。

配置：环境变量 VOCAL_SPLITTER_URL = 实例的完整基址（含令牌路径），
例如 http://your-host:18765/<token>（不要带结尾斜杠也行）。

依赖：pip install "mcp>=2.0" httpx
"""
import os
from pathlib import Path

import httpx
from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

BASE_URL = os.environ.get("VOCAL_SPLITTER_URL", "").rstrip("/")
AUDIO_EXT = {".mp3", ".wav", ".m4a", ".flac", ".ogg", ".aac"}
VIDEO_EXT = {".mp4", ".mov", ".mkv", ".webm", ".avi"}
ALLOWED_EXT = AUDIO_EXT | VIDEO_EXT
MAX_AUDIO_BYTES = 40 * 1024 * 1024   # 服务端音频上限 40MB
MAX_VIDEO_BYTES = 100 * 1024 * 1024  # 服务端视频上限 100MB
RESULT_FILES = ("vocals.mp3", "no_vocals.mp3", "vocals.wav", "no_vocals.wav")
MODELS = ("demucs", "roformer")

mcp = MCPServer("vocal-splitter")


def _base() -> str:
    if not BASE_URL:
        raise ToolError(
            "未配置 VOCAL_SPLITTER_URL 环境变量。"
            "请把它设为 vocal-splitter 实例的完整基址（含令牌路径），"
            "例如 http://your-host:18765/<token>。"
        )
    return BASE_URL


def _http_error(resp: httpx.Response, action: str) -> ToolError:
    """把服务端的 HTTP 错误翻译成 AI 能据此行动的说明。"""
    detail = ""
    try:
        detail = resp.json().get("detail", "")
    except Exception:
        pass
    if resp.status_code == 429:
        return ToolError(
            f"{action}被限流（429）：{detail or '提交太频繁或排队已满'}。"
            "请等几分钟再重试，不要连续重复提交。"
        )
    if resp.status_code == 404:
        return ToolError(
            f"{action}失败（404）：{detail or '任务不存在或已过期'}。"
            "结果只保留 2 小时，过期后需要重新提交分离。"
        )
    if resp.status_code == 400:
        return ToolError(f"{action}被拒绝（400）：{detail or '请求不合法'}。")
    return ToolError(f"{action}失败（HTTP {resp.status_code}）：{detail or resp.text[:200]}")


def _client() -> httpx.AsyncClient:
    """建 HTTP 客户端。环境里代理变量格式异常时 httpx 会直接抛 InvalidURL，
    这时退回不读环境变量，保证工具可用。"""
    try:
        return httpx.AsyncClient(timeout=httpx.Timeout(180.0))
    except httpx.InvalidURL:
        return httpx.AsyncClient(timeout=httpx.Timeout(180.0), trust_env=False)


@mcp.tool()
async def submit_separation(file_path: str, model: str = "demucs") -> dict:
    """提交一首歌做人声分离，返回 job_id，之后用 get_separation_result 查结果。

    模型二选一（提交时定，之后不能改）：
    - demucs（默认，快速）：质量稳定，3 分钟的歌约 2 分钟出结果；
      缺点是伴奏串音略多。日常用、赶时间选它。
    - roformer（高质量）：人声更干净、串音更少、细节更好；
      缺点是慢很多，3 分钟的歌约 17 分钟。做精修、翻唱伴奏选它。

    file_path 是本地文件的绝对路径：音频支持 mp3/wav/m4a/flac/ogg/aac
    （不超过 40MB）；也支持视频 mp4/mov/mkv/webm/avi（不超过 100MB，
    服务端自动抽声音分离，并额外产出回填好的人声/伴奏版 MP4）。
    分离是异步的：本工具只负责提交，不等待完成。
    任务串行排队，结果保留 2 小时，记得及时取。
    """
    if model not in MODELS:
        raise ToolError(
            f"model 只能是 demucs（快速）或 roformer（高质量），收到的是 {model!r}。"
        )
    path = Path(file_path).expanduser()
    if not path.is_file():
        raise ToolError(f"找不到文件：{path}。请确认 file_path 是存在的本地音频文件路径。")
    ext = path.suffix.lower()
    if ext not in ALLOWED_EXT:
        raise ToolError(
            f"不支持的格式 {ext or '(无扩展名)'}，"
            f"请用 {'/'.join(sorted(e[1:] for e in ALLOWED_EXT))} 之一。"
        )
    is_video = ext in VIDEO_EXT
    max_bytes = MAX_VIDEO_BYTES if is_video else MAX_AUDIO_BYTES
    size = path.stat().st_size
    if size > max_bytes:
        raise ToolError(
            f"文件 {size / 1024 / 1024:.1f}MB，超过服务端"
            f"{'视频 100MB' if is_video else '音频 40MB'}上限。"
            "请先压缩或截取后再提交。"
        )
    base = _base()
    async with _client() as client:
        try:
            resp = await client.post(
                f"{base}/api/upload",
                files={"file": (path.name, path.read_bytes())},
                data={"model": model},
            )
        except httpx.HTTPError as e:
            raise ToolError(f"连不上 vocal-splitter 实例（{base}）：{e}。请检查 VOCAL_SPLITTER_URL 与网络。")
        if resp.status_code != 200:
            raise _http_error(resp, "提交分离")
        job_id = resp.json()["job_id"]
        estimate = None
        try:
            st = await client.get(f"{base}/api/status/{job_id}")
            if st.status_code == 200:
                estimate = st.json().get("estimate")
        except httpx.HTTPError:
            pass
    return {
        "job_id": job_id,
        "model": model,
        "file_name": path.name,
        "estimate_seconds": estimate,
        "next_step": (
            "分离已提交（串行排队中）。等 estimate_seconds 左右后调用 "
            "get_separation_result(job_id) 取结果；未完成时它会告诉你还要等多久。"
            "结果只保留 2 小时。"
        ),
    }


@mcp.tool()
async def get_separation_result(job_id: str, output_dir: str = "") -> dict:
    """查询分离任务状态；完成后把人声/伴奏下载到本地并返回文件路径。

    - 还在排队/分离中：返回 status 与预计剩余信息，过一会儿再查，不要高频轮询
      （建议间隔 20–30 秒；roformer 任务总耗时可达十几分钟）。
    - 已完成：下载 vocals.mp3 / no_vocals.mp3 / vocals.wav / no_vocals.wav
      到 output_dir（默认当前目录下的 vocal-splitter-output/<job_id>/），
      返回每个文件的本地绝对路径与大小。提交的是视频时，还会一并下载
      回填好的 vocals.mp4（人声版视频）/ no_vocals.mp4（伴奏版视频）。
    - 失败或已过期（结果只保留 2 小时）：明确报错，需要重新 submit_separation。
    """
    base = _base()
    async with _client() as client:
        try:
            resp = await client.get(f"{base}/api/status/{job_id}")
        except httpx.HTTPError as e:
            raise ToolError(f"连不上 vocal-splitter 实例（{base}）：{e}。请检查 VOCAL_SPLITTER_URL 与网络。")
        if resp.status_code != 200:
            raise _http_error(resp, "查询任务")
        st = resp.json()
        status = st.get("status")
        if status in ("queued", "processing"):
            return {
                "job_id": job_id,
                "status": status,
                "model": st.get("model"),
                "estimate_seconds": st.get("estimate"),
                "elapsed_so_far_seconds": st.get("elapsed_so_far"),
                "next_step": "还没完成。等 20–30 秒后再调用 get_separation_result 查询。",
            }
        if status == "error":
            raise ToolError(
                f"分离失败：{st.get('error') or '服务端未给出原因'}。"
                "可以换个模型或换个文件重新 submit_separation。"
            )
        if status != "done":
            raise ToolError(f"未知任务状态 {status!r}，请稍后重试或重新提交。")
        dest_dir = (
            Path(output_dir).expanduser()
            if output_dir
            else Path.cwd() / "vocal-splitter-output" / job_id
        )
        dest_dir.mkdir(parents=True, exist_ok=True)
        files = {}
        for name in RESULT_FILES + tuple(st.get("video_files") or ()):
            r = await client.get(f"{base}/api/file/{job_id}/{name}")
            if r.status_code != 200:
                raise _http_error(r, f"下载 {name}")
            dest = dest_dir / name
            dest.write_bytes(r.content)
            files[name] = {"path": str(dest.resolve()), "bytes": len(r.content)}
    return {
        "job_id": job_id,
        "status": "done",
        "model": st.get("model"),
        "elapsed_seconds": st.get("elapsed"),
        "output_dir": str(dest_dir.resolve()),
        "files": files,
        "video_error": st.get("video_error"),
        "next_step": (
            "分离完成。人声轨是 vocals.*，伴奏轨是 no_vocals.*，mp3/wav 各一份"
            + ("；vocals.mp4 / no_vocals.mp4 是回填好的人声/伴奏版视频。"
               if st.get("video_files") else "。")
        ),
    }


if __name__ == "__main__":
    mcp.run()  # stdio 传输
