#!/usr/bin/env bash
# One command: installs whatever is missing, then starts Help Me Learn at http://127.0.0.1:8765
set -euo pipefail
cd "$(dirname "$0")"

command -v brew >/dev/null || { echo "Homebrew is required: https://brew.sh"; exit 1; }
command -v ffmpeg >/dev/null || brew install ffmpeg
command -v whisper-cli >/dev/null || brew install whisper-cpp
command -v uv >/dev/null || brew install uv
command -v pandoc >/dev/null || brew install pandoc   # Word (.docx) uploads

if [ ! -s models/ggml-small.bin ]; then
  echo "Downloading the local Whisper model (465 MB, once)…"
  mkdir -p models
  curl -L --fail -o models/ggml-small.bin.part https://huggingface.co/ggerganov/whisper.cpp/resolve/main/ggml-small.bin
  mv models/ggml-small.bin.part models/ggml-small.bin
fi

[ -x .venv/bin/python ] || uv venv -q --python 3.12 .venv
uv pip install -q --python .venv -r requirements.txt

# local OCR model (OvisOCR2, 0.8 GB, once): formulas as LaTeX from scanned/math/broken PDF pages
export HF_HOME="$PWD/models/hf"
if [ ! -d models/hf/hub/models--mlx-community--OvisOCR2-6bit ]; then
  echo "Downloading the local OCR model (0.8 GB, once)…"
  .venv/bin/python -c "from huggingface_hub import snapshot_download as s; s('mlx-community/OvisOCR2-6bit')"
fi
if [ ! -d models/hf/hub/models--mlx-community--Kokoro-82M-bf16 ]; then
  echo "Downloading the local voice model (Kokoro, 0.3 GB, once)…"
  .venv/bin/python -c "from huggingface_hub import snapshot_download as s; s('mlx-community/Kokoro-82M-bf16')"
fi
export HF_HUB_OFFLINE=1   # never phone home at runtime

[ -n "${NO_OPEN:-}" ] || (sleep 1.5 && open http://127.0.0.1:8765) &
exec .venv/bin/python app.py
