#!/usr/bin/env python3
"""RoFormer 分离子进程入口：用 RoFormer 专用 venv 的解释器运行。
用法: runner.py <输入音频> <输出目录> <模型目录>
输出: 在输出目录生成 <名>_(vocals)_*.wav 与 <名>_(other)_*.wav

注：audio-separator 底层用 soundfile 读输入，libsndfile 读不了 m4a/aac
（2026-12-16 线上两次 RoFormer 处理 .m4a 均报 Format not recognised，
同文件 Demucs 正常）。这两种格式先用 ffmpeg 转成 wav 再分离。
"""
import os
import subprocess
import sys
import tempfile
from pathlib import Path

os.environ.setdefault("HF_ENDPOINT", "https://hf-mirror.com")
from audio_separator.separator import Separator

src, outdir, model_dir = sys.argv[1], sys.argv[2], sys.argv[3]

converted = None
if Path(src).suffix.lower() in {".m4a", ".aac"}:
    tmpdir = tempfile.mkdtemp(prefix="roformer-in-")
    converted = str(Path(tmpdir) / (Path(src).stem + ".wav"))
    proc = subprocess.run(
        ["ffmpeg", "-y", "-v", "error", "-i", src,
         "-ar", "44100", "-ac", "2", converted],
        capture_output=True, text=True, timeout=600)
    if proc.returncode != 0:
        print("ffmpeg 转码失败:", (proc.stderr or "")[-500:], file=sys.stderr)
        sys.exit(1)
    src = converted

try:
    sep = Separator(output_dir=outdir, model_file_dir=model_dir, output_format="WAV")
    sep.load_model(model_filename="vocals_mel_band_roformer.ckpt")
    files = sep.separate(src)
    print("OUTPUTS:", files, flush=True)
finally:
    if converted:
        Path(converted).unlink(missing_ok=True)
        Path(converted).parent.rmdir()
