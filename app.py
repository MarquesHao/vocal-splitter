#!/usr/bin/env python3
"""人声分离工具 - 单文件 FastAPI 服务
上传歌曲 -> 选模型分离 -> 人声轨 + 伴奏轨，可试听/下载。
模型二选一：demucs（Demucs htdemucs，快）/ roformer（Mel-Band RoFormer，质量高但慢，
走 roformer/ 下的独立 venv 子进程，不污染生产 venv）。
访问保护：全部路由挂在随机令牌路径 /<TOKEN>/ 下，令牌从环境变量 VS_TOKEN 读。
任务串行队列（两种模型共用），自用场景足够。
"""
import json
import os
import re
import shutil
import subprocess
import threading
import time
import uuid
from pathlib import Path

from fastapi import FastAPI, File, Form, UploadFile, HTTPException, Request
from fastapi.responses import HTMLResponse, FileResponse, JSONResponse

BASE = Path(__file__).resolve().parent
DATA = BASE / "data"
UPLOADS = DATA / "uploads"
RESULTS = DATA / "results"
for d in (UPLOADS, RESULTS):
    d.mkdir(parents=True, exist_ok=True)

TOKEN = os.environ.get("VS_TOKEN", "")
if not TOKEN:
    raise RuntimeError("VS_TOKEN not set")
VENV_PY = os.environ.get("VS_PYTHON", str(BASE.parent / "venv" / "bin" / "python"))

# ---- 模型配置 ----
MODELS = ("demucs", "roformer")
# RoFormer 正式落位：独立 venv + 权重 + 子进程入口，都在 BASE/roformer/ 下
ROFORMER_DIR = BASE / "roformer"
ROFORMER_PY = str(ROFORMER_DIR / "venv" / "bin" / "python")
ROFORMER_RUNNER = str(ROFORMER_DIR / "runner.py")
ROFORMER_MODEL_DIR = str(ROFORMER_DIR / "models")
# 预估公式（实测标定）：demucs 时长×0.65+15；roformer 时长×5.5+10
ESTIMATE_FACTOR = {"demucs": (0.65, 15), "roformer": (5.5, 10)}

MAX_AUDIO_BYTES = 40 * 1024 * 1024   # 音频上限 40MB
MAX_VIDEO_BYTES = 100 * 1024 * 1024  # 视频上限 100MB
MAX_ACTIVE = 4          # 排队+处理中最多 4 个任务，超了直接拒绝
PER_IP_PER_HOUR = 5     # 每个 IP 每小时最多提交 5 次
ip_history: dict[str, list] = {}
AUDIO_EXT = {".mp3", ".wav", ".m4a", ".flac", ".ogg", ".aac"}
VIDEO_EXT = {".mp4", ".mov", ".mkv", ".webm", ".avi"}
ALLOWED_EXT = AUDIO_EXT | VIDEO_EXT
KEEP_SEC = 2 * 3600  # 结果保留 2 小时

app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
jobs: dict[str, dict] = {}
jobs_lock = threading.Lock()
queue_lock = threading.Lock()  # 串行处理
JOBS_FILE = DATA / "jobs.json"


def save_jobs():
    try:
        with jobs_lock:
            snap = {k: {f: v for f, v in j.items() if f != "src_obj"}
                    for k, j in jobs.items()}
        JOBS_FILE.write_text(json.dumps(snap, ensure_ascii=False), encoding="utf-8")
    except OSError:
        pass


def load_jobs():
    # 恢复上次的任务记录（服务重启不丢历史）
    if JOBS_FILE.exists():
        try:
            jobs.update(json.loads(JOBS_FILE.read_text(encoding="utf-8")))
        except Exception:
            pass
    # 结果目录里有成品但没记录的（更早的任务），补一条 done 记录
    known = set(jobs)
    for d in RESULTS.iterdir():
        if d.is_dir() and d.name not in known and (d / "vocals.mp3").exists():
            name = "之前的分离"
            for up in UPLOADS.iterdir():
                if up.name.startswith(d.name + "-"):
                    name = up.name[len(d.name) + 1:]
                    break
            rec = {"status": "done", "created": d.stat().st_mtime,
                   "name": name, "duration": 0, "estimate": None,
                   "elapsed": None, "recovered": True}
            vfiles = [f for f in ("vocals.mp4", "no_vocals.mp4") if (d / f).exists()]
            if vfiles:
                rec["is_video"] = True
                rec["video_files"] = vfiles
            jobs[d.name] = rec
    # 重启时还在处理中的：源文件还在就重新排队跑完，不在就标中断
    for jid, j in list(jobs.items()):
        if j["status"] in ("queued", "processing"):
            src = Path(j.get("src", ""))
            if src.exists():
                j["status"] = "queued"
                threading.Thread(target=run_job, args=(jid, src), daemon=True).start()
            else:
                j["status"] = "error"
                j["error"] = "处理被中断（服务重启），请重新上传"
    save_jobs()


def cleanup_old():
    now = time.time()
    with jobs_lock:
        dead = [j for j, v in jobs.items() if now - v["created"] > KEEP_SEC]
        for j in dead:
            jobs.pop(j, None)
    if dead:
        save_jobs()  # 清理结果落盘，否则 jobs.json 里过期记录一直残留
    for folder in (UPLOADS, RESULTS):
        for p in folder.iterdir():
            try:
                if now - p.stat().st_mtime > KEEP_SEC:
                    if p.is_dir():
                        shutil.rmtree(p, ignore_errors=True)
                    else:
                        p.unlink(missing_ok=True)
            except OSError:
                pass


def probe_duration(path: Path) -> float:
    try:
        out = subprocess.run(
            ["ffprobe", "-v", "error", "-show_entries", "format=duration",
             "-of", "csv=p=0", str(path)],
            capture_output=True, text=True, timeout=30)
        return float(out.stdout.strip())
    except Exception:
        return 0.0


def probe_streams(path: Path):
    """返回 (有声音轨, 有画面流)。探不到一律 (False, False)。"""
    try:
        out = subprocess.run(
            ["ffprobe", "-v", "error", "-show_entries", "stream=codec_type",
             "-of", "csv=p=0", str(path)],
            capture_output=True, text=True, timeout=30)
        types = [ln.strip().strip(",") for ln in out.stdout.splitlines() if ln.strip()]
        return ("audio" in types, "video" in types)
    except Exception:
        return (False, False)


def remux_videos(src: Path, outdir: Path):
    """把分离好的人声/伴奏回填进原视频画面，产出 vocals.mp4 / no_vocals.mp4。
    画面流优先 copy 不重编码；不兼容时兜底重编码；仍失败只交付音频并注明。
    返回 (成功的文件名列表, 错误说明或 None)。"""
    done_files, failed = [], []
    for name in ("vocals", "no_vocals"):
        wav = outdir / f"{name}.wav"
        out = outdir / f"{name}.mp4"
        attempts = [
            ["ffmpeg", "-y", "-v", "error", "-i", str(src), "-i", str(wav),
             "-map", "0:v:0", "-map", "1:a:0",
             "-c:v", "copy", "-c:a", "aac", "-b:a", "192k",
             "-movflags", "+faststart", str(out)],
            ["ffmpeg", "-y", "-v", "error", "-i", str(src), "-i", str(wav),
             "-map", "0:v:0", "-map", "1:a:0",
             "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
             "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "192k",
             "-movflags", "+faststart", str(out)],
        ]
        ok = False
        for cmd in attempts:
            try:
                proc = subprocess.run(cmd, capture_output=True, text=True, timeout=1800)
            except subprocess.TimeoutExpired:
                break
            if proc.returncode == 0 and out.exists() and out.stat().st_size > 0:
                ok = True
                break
            out.unlink(missing_ok=True)
        if ok:
            done_files.append(f"{name}.mp4")
        else:
            failed.append(name)
    if not failed:
        return done_files, None
    if done_files:
        return done_files, "部分视频版生成失败，音频版可正常下载"
    return done_files, "视频版生成失败，音频版可正常下载"


def run_job(job_id: str, src: Path):
    job = jobs[job_id]
    model = job.get("model", "demucs")
    if model not in MODELS:
        model = "demucs"
    extracted = None  # 视频抽出的声音轨临时文件
    with queue_lock:
        job["status"] = "processing"
        job["started"] = time.time()
        save_jobs()
        outdir = RESULTS / job_id
        outdir.mkdir(parents=True, exist_ok=True)
        env = dict(os.environ)
        env["HF_ENDPOINT"] = "https://hf-mirror.com"
        try:
            sep_src = src
            if job.get("is_video"):
                # 视频先抽声音轨转 44.1kHz wav，再走现有分离流水线
                extracted = UPLOADS / f"{job_id}-audio.wav"
                proc = subprocess.run(
                    ["ffmpeg", "-y", "-v", "error", "-i", str(src), "-vn",
                     "-ar", "44100", "-ac", "2", str(extracted)],
                    capture_output=True, text=True, timeout=600)
                if proc.returncode != 0 or not extracted.exists():
                    job["status"] = "error"
                    job["error"] = "抽取视频声音失败，请确认视频带声音轨后重试"
                    return
                sep_src = extracted
            if model == "roformer":
                # RoFormer 走独立 venv 子进程（nice 低优先级），输出 wav 直接落 outdir
                dur = job.get("duration") or 0
                timeout = int(dur * 6 + 600) if dur else 7200
                proc = subprocess.run(
                    ["nice", "-n", "10", ROFORMER_PY, ROFORMER_RUNNER,
                     str(sep_src), str(outdir), ROFORMER_MODEL_DIR],
                    capture_output=True, text=True, timeout=timeout, env=env)
                if proc.returncode in (-15, -9):
                    job["status"] = "queued"  # 被重启打断，不算失败，重启后自动续跑
                    return
                if proc.returncode != 0:
                    job["status"] = "error"
                    job["error"] = (proc.stderr or "分离失败")[-500:]
                    return
                vocals_wav = accomp_wav = None
                for p in sorted(outdir.glob("*.wav")):
                    low = p.name.lower()
                    if "(vocals)" in low:
                        vocals_wav = p
                    elif "(other)" in low or "(instrumental)" in low:
                        accomp_wav = p
            else:
                proc = subprocess.run(
                    [VENV_PY, "-m", "demucs", "--two-stems=vocals", "-n", "htdemucs",
                     "-o", str(outdir), str(sep_src)],
                    capture_output=True, text=True, timeout=1800, env=env)
                if proc.returncode in (-15, -9):
                    job["status"] = "queued"  # 被重启打断，不算失败，重启后自动续跑
                    return
                if proc.returncode != 0:
                    job["status"] = "error"
                    job["error"] = (proc.stderr or "分离失败")[-500:]
                    return
                stem_dir = outdir / "htdemucs" / sep_src.stem
                vocals_wav = stem_dir / "vocals.wav"
                accomp_wav = stem_dir / "no_vocals.wav"
            if (not vocals_wav or not accomp_wav
                    or not vocals_wav.exists() or not accomp_wav.exists()):
                job["status"] = "error"
                job["error"] = "分离完成但没找到输出文件"
                return
            # 转 mp3 供网页播放/下载（wav 也保留下载）
            for name, wav in (("vocals", vocals_wav), ("no_vocals", accomp_wav)):
                subprocess.run(
                    ["ffmpeg", "-y", "-v", "error", "-i", str(wav),
                     "-codec:a", "libmp3lame", "-q:a", "3",
                     str(outdir / f"{name}.mp3")],
                    check=True, timeout=600)
                shutil.copy(wav, outdir / f"{name}.wav")
                # RoFormer 的原始长名 wav 就在 outdir 里，归一后删掉省空间
                if wav.parent == outdir and wav.name != f"{name}.wav":
                    wav.unlink(missing_ok=True)
            if job.get("is_video"):
                # 回填：原画面 + 分离后的人声/伴奏 → 两个 MP4；失败不拖垮整个任务
                video_files, video_error = remux_videos(src, outdir)
                if video_files:
                    job["video_files"] = video_files
                if video_error:
                    job["video_error"] = video_error
            job["status"] = "done"
            job["finished"] = time.time()
            job["elapsed"] = round(job["finished"] - job["started"], 1)
        except subprocess.TimeoutExpired:
            job["status"] = "error"
            job["error"] = "处理超时，请换快速模型或换一首短一点的歌重试"
        except Exception as e:  # noqa: BLE001
            job["status"] = "error"
            job["error"] = str(e)[:500]
        finally:
            if extracted is not None:
                extracted.unlink(missing_ok=True)
            if job.get("status") != "queued":
                # 源文件（含源视频，回填已完成）处理完立即删除
                src.unlink(missing_ok=True)
            save_jobs()


PAGE = r"""
<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>人声分离工具</title>
<style>
  :root{
    --bg:#0B0E14;--bg-soft:#0F131C;--card:#151B26;--card-hover:#1A2130;
    --border:#263041;--border-strong:#3A4763;
    --primary:#7C5CFF;--primary-hover:#907BFF;--primary-active:#6A4DEE;--primary-soft:rgba(124,92,255,.12);
    --accent:#38BDF8;--text-1:#F3F5F9;--text-2:#A7B0C0;--text-3:#6E7789;
    --success:#34D399;--success-soft:rgba(52,211,153,.12);
    --danger:#F87171;--danger-soft:rgba(248,113,113,.12);
    --radius-sm:10px;--radius-md:12px;--radius-lg:16px;--radius-pill:999px;
  }
  *{box-sizing:border-box}
  body{margin:0;background:var(--bg);color:var(--text-1);
    font-family:-apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC","Hiragino Sans GB","Microsoft YaHei","Noto Sans SC",sans-serif;
    font-size:15px;line-height:1.7}
  .glow{position:fixed;inset:0;pointer-events:none;
    background:radial-gradient(600px 300px at 50% -60px,rgba(124,92,255,.16),transparent 70%)}
  .container{max-width:840px;margin:0 auto;padding:48px 24px 64px;position:relative}
  header{text-align:center;margin-bottom:40px}
  h1{font-size:30px;font-weight:700;letter-spacing:.02em;margin:0 0 8px}
  .subtitle{color:var(--text-2);font-size:15px;margin:0}
  .stage{background:var(--card);border:1px solid var(--border);border-radius:var(--radius-lg);padding:32px;margin-bottom:24px}
  .drop{border:1.5px dashed var(--border);border-radius:var(--radius-lg);padding:40px 20px;text-align:center;cursor:pointer;transition:all .15s ease}
  .drop:hover{border-color:var(--border-strong)}
  .drop.over{border-color:var(--primary);background:var(--primary-soft);box-shadow:0 0 0 4px var(--primary-soft)}
  .drop .icon{width:56px;height:56px;margin:0 auto 14px;border-radius:50%;background:var(--primary-soft);
    display:flex;align-items:center;justify-content:center;font-size:26px}
  .drop .main-text{font-size:16px;font-weight:500}
  .drop .main-text a{color:var(--primary);text-decoration:none}
  .drop .hint{color:var(--text-3);font-size:13px;margin-top:6px}
  .filebar{display:none;align-items:center;gap:12px;background:var(--bg-soft);border:1px solid var(--border);
    border-radius:var(--radius-md);padding:12px 16px;margin-top:16px;text-align:left}
  .filebar .fi{font-size:20px}
  .filebar .fn{font-weight:500;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;flex:1;min-width:0}
  .filebar .fs{color:var(--text-3);font-size:13px;font-variant-numeric:tabular-nums}
  .link-btn{background:none;border:0;color:var(--primary);cursor:pointer;font-size:14px;padding:6px 10px;border-radius:8px}
  .link-btn:hover{background:var(--primary-soft)}
  .models{display:grid;grid-template-columns:1fr 1fr;gap:12px;margin-top:20px}
  .model-card{border:1.5px solid var(--border);border-radius:var(--radius-md);padding:14px 16px;cursor:pointer;text-align:left;transition:all .15s ease;background:var(--bg-soft)}
  .model-card:hover{border-color:var(--border-strong)}
  .model-card.sel{border-color:var(--primary);background:var(--primary-soft);box-shadow:0 0 0 3px var(--primary-soft)}
  .model-card .mc-head{display:flex;align-items:center;gap:8px;font-weight:600;font-size:15px;margin-bottom:6px}
  .model-card .dot{width:10px;height:10px;border-radius:50%;border:2px solid var(--border-strong);flex:none}
  .model-card.sel .dot{border-color:var(--primary);background:var(--primary)}
  .model-card .mc-line{font-size:13px;color:var(--text-2);line-height:1.6}
  .model-card .mc-line b{font-weight:600}
  .model-card .pro b{color:var(--success)}
  .model-card .con b{color:var(--danger)}
  .mtag{display:inline-block;font-size:11px;color:var(--accent);border:1px solid var(--border-strong);border-radius:var(--radius-pill);padding:0 8px;margin-left:8px;vertical-align:1px}
  .actions{margin-top:20px;text-align:center}
  .btn{background:var(--primary);color:#fff;border:0;border-radius:var(--radius-sm);
    padding:11px 28px;font-size:15px;font-weight:500;cursor:pointer;transition:all .15s ease}
  .btn:hover:not(:disabled){background:var(--primary-hover);transform:translateY(-1px)}
  .btn:active:not(:disabled){background:var(--primary-active);transform:translateY(0)}
  .btn:disabled{opacity:.45;cursor:not-allowed}
  .btn-danger{background:transparent;color:var(--danger);border:1px solid var(--danger)}
  .btn-danger:hover:not(:disabled){background:var(--danger-soft);transform:none}
  .prog{display:none;margin-top:22px}
  .prog .bar{height:6px;border-radius:var(--radius-pill);background:var(--border);overflow:hidden;position:relative}
  .prog .fill{position:absolute;top:0;left:0;height:100%;width:40%;border-radius:var(--radius-pill);
    background:linear-gradient(90deg,var(--primary),var(--accent));animation:slide 1.2s ease-in-out infinite}
  @keyframes slide{0%{transform:translateX(-100%)}100%{transform:translateX(350%)}}
  .prog .ptext{color:var(--text-2);font-size:14px;margin-top:12px;text-align:center}
  .wave{display:none;justify-content:center;align-items:center;gap:4px;height:44px;margin-top:20px}
  .wave i{width:4px;height:44px;border-radius:2px;background:linear-gradient(180deg,var(--primary),var(--accent));
    animation:eq 1s ease-in-out infinite;transform-origin:center}
  .wave i:nth-child(1){animation-delay:0s}.wave i:nth-child(2){animation-delay:.08s}
  .wave i:nth-child(3){animation-delay:.16s}.wave i:nth-child(4){animation-delay:.24s}
  .wave i:nth-child(5){animation-delay:.32s}.wave i:nth-child(6){animation-delay:.4s}
  .wave i:nth-child(7){animation-delay:.48s}
  @keyframes eq{0%,100%{transform:scaleY(.3)}50%{transform:scaleY(1)}}
  .alert{display:none;border-radius:var(--radius-md);padding:14px 16px;margin-top:20px;font-size:14px;text-align:left}
  .alert.ok{display:block;background:var(--success-soft);color:var(--success)}
  .alert.err{display:block;background:var(--danger-soft);color:var(--danger)}
  .tracks{display:none;grid-template-columns:repeat(2,minmax(0,1fr));gap:20px}
  .tracks.show{display:grid}
  .track-card{background:var(--card);border:1px solid var(--border);border-radius:var(--radius-lg);padding:20px;transition:all .15s ease}
  .track-card:hover{background:var(--card-hover)}
  .track-card .tag{font-size:13px;color:var(--text-2)}
  .track-card h3{margin:2px 0 4px;font-size:17px;font-weight:600}
  .track-card .desc{font-size:13px;color:var(--text-3);margin:0 0 12px}
  .track-card audio{width:100%;margin:4px 0 12px}
  .dl-row{display:flex;gap:10px;flex-wrap:wrap}
  .dl-row a{flex:1;text-align:center;background:var(--primary);color:#fff;text-decoration:none;
    border-radius:var(--radius-sm);padding:9px 10px;font-size:14px;font-weight:500}
  .dl-row a.wav{background:transparent;border:1px solid var(--border-strong);color:var(--text-1)}
  .again{text-align:center;margin-top:24px}
  .foot{color:var(--text-3);font-size:12px;text-align:center;margin-top:16px}
  .hist-card{background:var(--card);border:1px solid var(--border);border-radius:var(--radius-lg);padding:16px 20px;margin-bottom:14px}
  .hist-card .hn{font-weight:600;font-size:15px;word-break:break-all}
  .hist-card .hm{color:var(--text-3);font-size:12px;margin:2px 0 10px}
  .hist-card audio{width:100%;margin:4px 0 8px}
  .hist-card .lab{font-size:13px;color:var(--text-2);margin-top:6px}
  footer{color:var(--text-3);font-size:12px;text-align:center;margin-top:40px}
  footer a{color:var(--text-2);text-decoration:none}
  footer a:hover{color:var(--primary)}
  .hidden{display:none!important}
  @media (prefers-reduced-motion: reduce){*{animation:none!important}}
  @media (max-width:767px){
    .container{padding:32px 16px 48px}
    h1{font-size:24px}.subtitle{font-size:14px}
    .stage{padding:20px}
    .tracks{grid-template-columns:1fr}
    .models{grid-template-columns:1fr}
    .track-card{padding:16px}
    .actions .btn{width:100%}
  }
</style>
</head>
<body>
<div class="glow"></div>
<div class="container">
  <header>
    <h1>人声分离工具</h1>
    <p class="subtitle">上传一首歌或一段视频，AI 拆出纯人声和伴奏两条音轨；视频还会回填成去人声 / 纯人声版。</p>
  </header>

  <section class="stage">
    <div class="drop" id="drop">
      <div class="icon">🎵</div>
      <div class="main-text" id="dropText">拖拽音频或视频文件到此处，或 <a href="javascript:void(0)">点击选择文件</a></div>
      <div class="hint">音频 MP3 / WAV / M4A / FLAC / OGG（≤ 40 MB）；视频 MP4 / MOV / MKV / WEBM（≤ 100 MB，自动抽声音分离并回填视频）</div>
    </div>
    <input type="file" id="file" accept=".mp3,.wav,.m4a,.flac,.ogg,.aac,.mp4,.mov,.mkv,.webm,.avi,audio/*,video/*" class="hidden">
    <div class="filebar" id="filebar">
      <span class="fi">🎧</span>
      <span class="fn" id="fname"></span>
      <span class="fs" id="fsize"></span>
      <button class="link-btn" id="reselect">重新选择</button>
    </div>
    <div class="models" id="models">
      <div class="model-card sel" data-model="demucs">
        <div class="mc-head"><span class="dot"></span>快速 · Demucs</div>
        <div class="mc-line pro"><b>优点：</b>速度快，一首歌约 1–3 分钟；质量稳定，日常用足够。</div>
        <div class="mc-line con"><b>缺点：</b>伴奏串音略多，人声边缘偶有残留。</div>
      </div>
      <div class="model-card" data-model="roformer">
        <div class="mc-head"><span class="dot"></span>高质量 · Mel-Band RoFormer</div>
        <div class="mc-line pro"><b>优点：</b>人声更干净，串音更少，细节保留更好。</div>
        <div class="mc-line con"><b>缺点：</b>慢很多，一首 3 分钟的歌约 17 分钟，要多等。</div>
      </div>
    </div>
    <div class="actions" id="actions"><button class="btn" id="go" disabled>开始分离</button></div>
    <div class="wave" id="wave"><i></i><i></i><i></i><i></i><i></i><i></i><i></i></div>
    <div class="prog" id="prog">
      <div class="bar"><div class="fill"></div></div>
      <div class="ptext" id="ptext"></div>
    </div>
    <div class="alert" id="alert"></div>
  </section>

  <section class="tracks" id="tracks">
    <div class="track-card">
      <div class="tag">音轨一</div>
      <h3>🎤 纯人声</h3>
      <p class="desc">仅保留人声，去除全部伴奏</p>
      <audio id="aVocals" controls preload="none"></audio>
      <div class="dl-row">
        <a id="dVocalsMp3" download>下载 MP3</a>
        <a id="dVocalsWav" class="wav" download>WAV 无损</a>
        <a id="dVocalsMp4" class="wav hidden" download>人声视频</a>
      </div>
    </div>
    <div class="track-card">
      <div class="tag">音轨二</div>
      <h3>🎹 伴奏（去人声）</h3>
      <p class="desc">去掉人声的伴奏，K 歌就用它</p>
      <audio id="aAcc" controls preload="none"></audio>
      <div class="dl-row">
        <a id="dAccMp3" download>下载 MP3</a>
        <a id="dAccWav" class="wav" download>WAV 无损</a>
        <a id="dAccMp4" class="wav hidden" download>伴奏视频</a>
      </div>
    </div>
  </section>
  <div class="again hidden" id="again"><button class="btn" onclick="location.reload()">再分离一首</button></div>
  <div class="foot hidden" id="keepNote">结果文件在服务器上保留 2 小时，过期自动删除。</div>

  <section id="history" class="hidden">
    <h2 style="font-size:18px;font-weight:600;margin:32px 0 6px">最近的分离</h2>
    <div class="muted" style="color:var(--text-3);font-size:13px;margin-bottom:12px">刷新页面不会丢，结果保留 2 小时。</div>
    <div id="histList"></div>
  </section>

  <footer>AI 分离（Demucs / Mel-Band RoFormer 双模型可选）· 纯 CPU 处理 · <a href="https://github.com/MarquesHao/vocal-splitter" target="_blank" rel="noopener">开源项目 · GitHub</a></footer>
</div>
<script>
const BASE = location.pathname.replace(/\/?$/, '');
const $ = id => document.getElementById(id);
const drop=$('drop'), fileIn=$('file'), go=$('go'), prog=$('prog'), ptext=$('ptext'),
      wave=$('wave'), alertBox=$('alert'), filebar=$('filebar'), actions=$('actions');
let picked=null;
let selectedModel='demucs';
const MODEL_LABEL={demucs:'快速 · Demucs',roformer:'高质量 · RoFormer'};
document.querySelectorAll('.model-card').forEach(c=>{
  c.onclick=()=>{
    document.querySelectorAll('.model-card').forEach(x=>x.classList.remove('sel'));
    c.classList.add('sel'); selectedModel=c.dataset.model;
  };
});
drop.onclick=()=>fileIn.click();
$('reselect').onclick=e=>{e.stopPropagation();fileIn.click();};
drop.ondragover=e=>{e.preventDefault();drop.classList.add('over');$('dropText').textContent='松开鼠标，开始上传';};
drop.ondragleave=()=>{drop.classList.remove('over');resetDropText();};
drop.ondrop=e=>{e.preventDefault();drop.classList.remove('over');resetDropText();if(e.dataTransfer.files.length)setFile(e.dataTransfer.files[0]);};
fileIn.onchange=()=>{if(fileIn.files.length)setFile(fileIn.files[0]);};
function resetDropText(){$('dropText').innerHTML='拖拽音频或视频文件到此处，或 <a href="javascript:void(0)">点击选择文件</a>';}
function setFile(f){
  picked=f;
  $('fname').textContent=f.name;
  $('fsize').textContent=(f.size/1048576).toFixed(1)+' MB';
  filebar.style.display='flex';
  go.disabled=false;
  alertBox.className='alert'; alertBox.textContent='';
}
function showAlert(kind,msg){alertBox.className='alert '+kind;alertBox.textContent=msg;}
function setBusy(on){
  prog.style.display=on?'block':'none';
  wave.style.display=on?'flex':'none';
  actions.style.display=on?'none':'block';
  drop.style.pointerEvents=on?'none':'auto';
  $('models').style.pointerEvents=on?'none':'auto';
  $('models').style.opacity=on?'.55':'1';
}
function fmtTime(ts){ const d=new Date(ts*1000); return d.getHours().toString().padStart(2,'0')+':'+d.getMinutes().toString().padStart(2,'0'); }
async function loadHistory(){
  let data;
  try{ data=await (await fetch(BASE+'/api/jobs')).json(); }catch(e){ return; }
  const list=(data.jobs||[]).filter(j=>j.status==='done'||j.status==='error');
  const sec=$('history'), box=$('histList');
  if(!list.length){ sec.classList.add('hidden'); return; }
  sec.classList.remove('hidden'); box.innerHTML='';
  for(const j of list){
    const card=document.createElement('div'); card.className='hist-card';
    const mtag='<span class="mtag">'+(MODEL_LABEL[j.model]||MODEL_LABEL.demucs)+'</span>';
    if(j.status==='error'){
      card.innerHTML='<div class="hn">'+j.name+mtag+'</div><div class="hm">'+fmtTime(j.created)+' · <span style="color:var(--danger)">失败：'+(j.error||'')+'</span></div>';
    } else {
      const vids=(j.video_files||[]).map(f=>'<a class="wav" href="'+BASE+'/api/file/'+j.job_id+'/'+f+'?dl=1" download>'+(f.startsWith('vocals')?'人声视频':'伴奏视频')+'</a>').join('');
      card.innerHTML='<div class="hn">'+j.name+mtag+'</div><div class="hm">'+fmtTime(j.created)+' · 用时 '+(j.elapsed??'?')+' 秒</div>'
        +'<div class="lab">🎤 纯人声</div><audio controls preload="none" src="'+BASE+'/api/file/'+j.job_id+'/vocals.mp3"></audio>'
        +'<div class="lab">🎹 伴奏</div><audio controls preload="none" src="'+BASE+'/api/file/'+j.job_id+'/no_vocals.mp3"></audio>'
        +'<div class="dl-row"><a href="'+BASE+'/api/file/'+j.job_id+'/vocals.mp3?dl=1" download>人声 MP3</a>'
        +'<a href="'+BASE+'/api/file/'+j.job_id+'/no_vocals.mp3?dl=1" download>伴奏 MP3</a>'
        +'<a class="wav" href="'+BASE+'/api/file/'+j.job_id+'/vocals.wav?dl=1" download>人声 WAV</a>'
        +'<a class="wav" href="'+BASE+'/api/file/'+j.job_id+'/no_vocals.wav?dl=1" download>伴奏 WAV</a></div>'
        +(vids?'<div class="dl-row" style="margin-top:10px">'+vids+'</div>':'')
        +(j.video_error?'<div class="hm" style="color:var(--danger);margin-top:8px">'+j.video_error+'</div>':'');
    }
    box.appendChild(card);
  }
}
loadHistory();
go.onclick=async()=>{
  if(!picked)return;
  setBusy(true); showAlert('',''); ptext.textContent='上传中，请稍候…';
  const fd=new FormData(); fd.append('file',picked); fd.append('model',selectedModel);
  let job;
  try{
    const r=await fetch(BASE+'/api/upload',{method:'POST',body:fd});
    job=await r.json();
    if(!r.ok) throw new Error(job.detail||'上传失败');
  }catch(e){ setBusy(false); showAlert('err','❌ 分离失败：'+e.message+'。可以点「开始分离」重试。'); return; }
  const t0=Date.now();
  const timer=setInterval(async()=>{
    const sec=Math.round((Date.now()-t0)/1000);
    let s;
    try{ const rr=await fetch(BASE+'/api/status/'+job.job_id); if(!rr.ok) throw new Error('gone'); s=await rr.json(); }
    catch(e){ if(e.message==='gone'){ clearInterval(timer); setBusy(false); showAlert('err','这个任务已经不在了（可能已过期），请重新上传。'); loadHistory(); } return; }
    if(s.status==='queued') ptext.textContent='排队中，前面还有任务…（已等 '+sec+' 秒）';
    else if(s.status==='processing') ptext.textContent='AI 正在分离人声与伴奏（'+(MODEL_LABEL[s.model]||MODEL_LABEL.demucs)+'）… 已用 '+sec+' 秒'+(s.estimate?'，预计约 '+s.estimate+' 秒':'');
    else if(s.status==='done'){
      clearInterval(timer); setBusy(false);
      showAlert('ok','✅ 分离完成！实际用时 '+s.elapsed+' 秒，可在线试听或下载两条音轨。'+((s.video_files||[]).length?'视频版也已生成，在下方下载。':(s.video_error?'（'+s.video_error+'）':'')));
      $('aVocals').src=BASE+'/api/file/'+job.job_id+'/vocals.mp3';
      $('aAcc').src=BASE+'/api/file/'+job.job_id+'/no_vocals.mp3';
      $('dVocalsMp3').href=BASE+'/api/file/'+job.job_id+'/vocals.mp3?dl=1';
      $('dVocalsWav').href=BASE+'/api/file/'+job.job_id+'/vocals.wav?dl=1';
      $('dAccMp3').href=BASE+'/api/file/'+job.job_id+'/no_vocals.mp3?dl=1';
      $('dAccWav').href=BASE+'/api/file/'+job.job_id+'/no_vocals.wav?dl=1';
      const vf=s.video_files||[];
      $('dVocalsMp4').classList.toggle('hidden',!vf.includes('vocals.mp4'));
      $('dAccMp4').classList.toggle('hidden',!vf.includes('no_vocals.mp4'));
      $('dVocalsMp4').href=BASE+'/api/file/'+job.job_id+'/vocals.mp4?dl=1';
      $('dAccMp4').href=BASE+'/api/file/'+job.job_id+'/no_vocals.mp4?dl=1';
      $('tracks').classList.add('show');
      $('again').classList.remove('hidden');
      $('keepNote').classList.remove('hidden');
      $('tracks').scrollIntoView({behavior:'smooth',block:'start'});
      loadHistory();
    } else if(s.status==='error'){
      clearInterval(timer); setBusy(false);
      showAlert('err','❌ 分离失败：'+(s.error||'未知错误')+'。可以点「开始分离」重试。');
      loadHistory();
    }
  },3000);
};
</script>
</body>
</html>
"""

P = f"/{TOKEN}"


@app.on_event("startup")
def _startup():
    load_jobs()


@app.get(P + "/", response_class=HTMLResponse)
@app.get(P, response_class=HTMLResponse)
def index():
    cleanup_old()
    return PAGE


@app.post(P + "/api/upload")
async def upload(request: Request, file: UploadFile = File(...),
                 model: str = Form("demucs"), hidden: str = Form("")):
    if model not in MODELS:
        model = "demucs"
    now = time.time()
    ip = request.client.host if request.client else "?"
    with jobs_lock:
        active = sum(1 for j in jobs.values() if j["status"] in ("queued", "processing"))
        hist = [t for t in ip_history.get(ip, []) if now - t < 3600]
        ip_history[ip] = hist
    if active >= MAX_ACTIVE:
        raise HTTPException(429, "现在排队的人有点多，过几分钟再试")
    if len(hist) >= PER_IP_PER_HOUR:
        raise HTTPException(429, "这个网络地址提交太频繁了，一小时后再试")
    ip_history[ip].append(now)
    ext = Path(file.filename or "").suffix.lower()
    if ext not in ALLOWED_EXT:
        raise HTTPException(
            400, f"不支持的格式 {ext}，音频请用 mp3/wav/m4a/flac/ogg/aac，"
                 "视频请用 mp4/mov/mkv/webm/avi")
    is_video_ext = ext in VIDEO_EXT
    max_bytes = MAX_VIDEO_BYTES if is_video_ext else MAX_AUDIO_BYTES
    job_id = uuid.uuid4().hex[:12]
    safe_name = re.sub(r"[^\w.-]", "_", Path(file.filename).name, flags=re.UNICODE) or f"song{ext}"
    dest = UPLOADS / f"{job_id}-{safe_name}"
    size = 0
    with dest.open("wb") as f:
        while chunk := await file.read(1 << 20):
            size += len(chunk)
            if size > max_bytes:
                f.close()
                dest.unlink(missing_ok=True)
                raise HTTPException(
                    400, "视频文件超过 100MB" if is_video_ext else "音频文件超过 40MB")
            f.write(chunk)
    is_video = False
    if is_video_ext:
        has_audio, has_video = probe_streams(dest)
        if not has_audio:
            dest.unlink(missing_ok=True)
            raise HTTPException(400, "这个视频没有声音轨，没法分离，请换一个带声音的视频")
        is_video = has_video  # 只有声音轨的容器按音频处理，不回填
    dur = probe_duration(dest)
    factor, base_sec = ESTIMATE_FACTOR[model]
    with jobs_lock:
        jobs[job_id] = {
            "status": "queued", "created": time.time(), "name": safe_name,
            "duration": dur, "src": str(dest), "model": model, "is_video": is_video,
            "estimate": int(dur * factor + base_sec) if dur else None,
            # 巡检等内部测试任务：不出现在 /api/jobs 历史里，仍可按 job_id 查状态
            "hidden": hidden.strip().lower() in ("1", "true", "yes"),
        }
    save_jobs()
    threading.Thread(target=run_job, args=(job_id, dest), daemon=True).start()
    return {"job_id": job_id}


@app.get(P + "/api/jobs")
def list_jobs():
    now = time.time()
    with jobs_lock:
        items = []
        for jid, j in jobs.items():
            if j.get("hidden"):
                continue
            if now - j["created"] > KEEP_SEC and j["status"] not in ("queued", "processing"):
                continue
            item = {
                "job_id": jid, "name": j.get("name"), "status": j["status"],
                "created": j["created"], "elapsed": j.get("elapsed"),
                "estimate": j.get("estimate"), "error": j.get("error"),
                "model": j.get("model", "demucs"),
            }
            if j.get("is_video"):
                item["is_video"] = True
            if j.get("video_files"):
                item["video_files"] = j["video_files"]
            if j.get("video_error"):
                item["video_error"] = j["video_error"]
            items.append(item)
    items.sort(key=lambda x: x["created"], reverse=True)
    return {"jobs": items}


@app.get(P + "/api/status/{job_id}")
def status(job_id: str):
    job = jobs.get(job_id)
    if not job:
        raise HTTPException(404, "任务不存在或已过期")
    out = {"status": job["status"], "estimate": job.get("estimate"),
           "model": job.get("model", "demucs")}
    if job["status"] == "processing" and "started" in job:
        out["elapsed_so_far"] = round(time.time() - job["started"], 1)
    if job.get("is_video"):
        out["is_video"] = True
    if job["status"] == "done":
        out["elapsed"] = job.get("elapsed")
        if job.get("video_files"):
            out["video_files"] = job["video_files"]
        if job.get("video_error"):
            out["video_error"] = job["video_error"]
    if job["status"] == "error":
        out["error"] = job.get("error")
    return JSONResponse(out)


@app.get(P + "/api/file/{job_id}/{name}")
def get_file(job_id: str, name: str, request: Request):
    if name not in {"vocals.mp3", "vocals.wav", "no_vocals.mp3", "no_vocals.wav",
                    "vocals.mp4", "no_vocals.mp4"}:
        raise HTTPException(404, "文件不存在")
    path = RESULTS / job_id / name
    if not path.exists():
        raise HTTPException(404, "文件不存在或已过期")
    dl = request.query_params.get("dl")
    job = jobs.get(job_id, {})
    base = Path(job.get("name", "song")).stem
    label = ("人声" if name.startswith("vocals") else "伴奏") + \
        ("视频" if name.endswith(".mp4") else "")
    filename = f"{base}-{label}{Path(name).suffix}"
    return FileResponse(path, filename=filename if dl else None,
                        media_type="application/octet-stream" if dl else None)


@app.get("/healthz")
def healthz():
    return {"ok": True}
