#!/bin/bash
# 在 Mac（Apple Silicon）上用 MLX 訓練共同模型的第一版。資料、套件、模型都放外接 SSD。
#   bash tools/simulate/train_mac.sh <訓練資料夾（to_train.py 的輸出）> [模型]
# SSD 沒接上就停，不會改寫內建硬碟。位置可用 IPLOT_DATA 換（手下沒有這顆 SSD）。
set -euo pipefail
DATA_ROOT="${IPLOT_DATA:-/Volumes/剪輯素材/iplot-data}"
TRAIN="${1:?請給訓練資料夾}"
MODEL="${2:-mlx-community/Qwen2.5-0.5B-Instruct-4bit}"
VOL="$(dirname "$DATA_ROOT")"
if [ ! -d "$VOL" ]; then echo "找不到 $VOL：外接 SSD 沒接上。接上之後再跑一次。"; exit 1; fi
mkdir -p "$DATA_ROOT/models" "$DATA_ROOT/hf-cache"
export HF_HOME="$DATA_ROOT/hf-cache"          # 下載的模型也放 SSD
VENV="$DATA_ROOT/venv-mlx"
[ -x "$VENV/bin/python" ] || python3 -m venv "$VENV"
"$VENV/bin/pip" install -q mlx-lm
OUT="$DATA_ROOT/models/$(basename "$TRAIN")-$(date +%H%M)"
echo "訓練資料：$TRAIN"; echo "模型：$MODEL"; echo "存到：$OUT"
"$VENV/bin/mlx_lm.lora" --model "$MODEL" --train --data "$TRAIN" --adapter-path "$OUT" \
  --batch-size 1 --num-layers 8 --iters "${ITERS:-600}" --max-seq-length 4096 --grad-checkpoint \
  --steps-per-eval 100 --save-every 100
cp "$TRAIN/manifest.json" "$OUT/"             # 這版用了哪些題，跟模型放一起
"$VENV/bin/python" "$(dirname "$0")/eval.py" "$TRAIN" --mlx-model "$MODEL" --adapter "$OUT" | tee "$OUT/score.json"
