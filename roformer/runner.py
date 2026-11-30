#!/usr/bin/env python3
"""RoFormer 分离子进程入口：用 RoFormer 专用 venv 的解释器运行。
用法: runner.py <输入音频> <输出目录> <模型目录>
输出: 在输出目录生成 <名>_(vocals)_*.wav 与 <名>_(other)_*.wav
"""
import os
import sys

os.environ.setdefault("HF_ENDPOINT", "https://hf-mirror.com")
from audio_separator.separator import Separator

src, outdir, model_dir = sys.argv[1], sys.argv[2], sys.argv[3]
sep = Separator(output_dir=outdir, model_file_dir=model_dir, output_format="WAV")
sep.load_model(model_filename="vocals_mel_band_roformer.ckpt")
files = sep.separate(src)
print("OUTPUTS:", files, flush=True)
