#!/bin/bash
# 安装本机语音识别（可选）：把 mlx-audio 装进 InkFinch 自己的 venv，并放置 Qwen3-ASR 模型。
# 由用户手动运行。不装系统包、不改系统 Python。模型默认只复用本机已有的文件；
# 只有显式加上 --download 才联网，从 Hugging Face 取固定 revision 并逐文件校验。
#
#   bash scripts/setup-asr.sh                 # 安装依赖并放置模型
#   bash scripts/setup-asr.sh --download      # 本机没有模型时联网下载固定版本（约 2.4 GB）
#   bash scripts/setup-asr.sh --dry-run       # 只打印将要做什么，不改任何东西
#   bash scripts/setup-asr.sh --model DIR     # 指定模型目录（含 model.safetensors）
#   bash scripts/setup-asr.sh --runtime DIR   # InkFinch 运行目录，默认 ~/.local/share/inkfinch
#
# 模型查找顺序：--model 指定的目录，环境变量 INKFINCH_ASR_MODEL，项目内 build/voice-verify/models/ 的副本，
# 最后才看 --download。已安装且校验一致的模型直接沿用，不重复占用磁盘，也不覆盖已有安装。
set -euo pipefail

MODEL_NAME="Qwen3-ASR-1.7B-8bit"
MODEL_REPO="mlx-community/Qwen3-ASR-1.7B-8bit"
MODEL_REVISION="a8379a2e2f9e313c9292cdf1af4055ab56d50d55"   # Hugging Face 上的固定 revision
MODEL_URL="https://huggingface.co/$MODEL_REPO/resolve/$MODEL_REVISION"
DRY_RUN=0
DOWNLOAD=0
SOURCE_MODEL="${INKFINCH_ASR_MODEL:-}"
RUNTIME="$HOME/.local/share/inkfinch"

# 这份模型每个文件的 SHA256。复制或下载来的文件必须逐个对上，缺一个都算不完整。
# model.safetensors 是 LFS 对象，它的值同时是 Hugging Face 为该 revision 记录的校验值。
MODEL_FILES="chat_template.json 75a8cfca24f00de72d796fbfed6858fc9614ef3dabd8696684cc3bc03a9c58ff
config.json 1b76b3b6c655fc54595da025f7a96474ad9fa86363303fbdd61a7d8483ccfaf7
generation_config.json 1da527824d81e07118facff437e03f2e24a23311e3bdeb2368973fe77e5f275c
merges.txt 8831e4f1a044471340f7c0a83d7bd71306a5b867e95fd870f74d0c5308a904d5
model.safetensors bf304b009cc7eca79283056f787b44c952d24ac22cec787b39732bba3c23c13c
model.safetensors.index.json 0a5d0ec11188602242ff81a9969883d0fdeb98cd5d85cd1413089d897c201af5
preprocessor_config.json 45e120a4eda2c20c5d7f2ea9354e63536bf35e27aa573fb7cdf78017b378770d
tokenizer_config.json 4942d005604266809309cabc9f4e9cb89ce855d59b14681fdc0e1cc62ea26c4c
vocab.json ca10d7e9fb3ed18575dd1e277a2579c16d108e32f27439684afa0e10b1440910"

while [ $# -gt 0 ]; do
  case "$1" in
    --dry-run) DRY_RUN=1; shift ;;
    --download) DOWNLOAD=1; shift ;;
    --model) SOURCE_MODEL="${2:?--model 需要目录参数}"; shift 2 ;;
    --runtime) RUNTIME="${2:?--runtime 需要目录参数}"; shift 2 ;;
    -h|--help) sed -n '2,14p' "$0"; exit 0 ;;
    *) echo "未知参数：$1（用 --help 查看用法）" >&2; exit 2 ;;
  esac
done

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
REQ="$SCRIPT_DIR/../server/requirements-asr.txt"
[ -f "$REQ" ] || REQ="$SCRIPT_DIR/../requirements-asr.txt"
[ -f "$REQ" ] || { echo "找不到 requirements-asr.txt" >&2; exit 1; }
[ -x "$RUNTIME/venv/bin/python" ] || { echo "请先安装墨雀后台服务" >&2; exit 1; }
RUNTIME="$(cd "$RUNTIME" && pwd)"
PY="$RUNTIME/venv/bin/python"
if [ "$("$PY" -c 'import platform; print(platform.machine())')" != arm64 ]; then
  echo "本机识别需要 Apple Silicon，DeepSeek 仍可使用。" >&2
  exit 1
fi

TARGET_DIR="$RUNTIME/models/$MODEL_NAME"
# 只处理清单内的模型和分词器文件。私有暂存目录通过校验后再整体放到运行目录。
if [ -e "$TARGET_DIR" ]; then
  STAGE="$TARGET_DIR"
else
  if [ -z "$SOURCE_MODEL" ] && [ -d "$SCRIPT_DIR/../build/voice-verify/models/$MODEL_NAME" ]; then
    SOURCE_MODEL="$SCRIPT_DIR/../build/voice-verify/models/$MODEL_NAME"
  fi
  if [ -z "$SOURCE_MODEL" ] && [ "$DOWNLOAD" != 1 ]; then
    echo "请用 --model 指定模型目录，或加 --download 下载固定版本。" >&2
    exit 1
  fi
  if [ -n "$SOURCE_MODEL" ] && [ ! -d "$SOURCE_MODEL" ]; then
    echo "指定的模型目录不存在" >&2
    exit 1
  fi
  if [ "$DRY_RUN" = 0 ]; then
    mkdir -p "$RUNTIME/models"
    STAGE="$(mktemp -d "$RUNTIME/models/.stage.XXXXXX")"
    trap 'rm -rf "$STAGE"' EXIT
    while read -r name digest; do
      if [ -n "$SOURCE_MODEL" ]; then
        cp -L "$SOURCE_MODEL/$name" "$STAGE/$name"
      else
        curl -fsSL --retry 2 --connect-timeout 20 --max-time 1800 \
          -o "$STAGE/$name" "$MODEL_URL/$name" </dev/null
      fi
    done <<< "$MODEL_FILES"
  else
    STAGE="$SOURCE_MODEL"
  fi
fi

if [ -n "$STAGE" ]; then
  "$PY" - "$STAGE" "$MODEL_FILES" <<'PY'
import hashlib
import sys
from pathlib import Path

root = Path(sys.argv[1])
for line in sys.argv[2].splitlines():
    filename, expected = line.split()
    with (root / filename).open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != expected:
            raise SystemExit(f"模型文件校验失败：{filename}")
PY
fi
if [ "$DRY_RUN" = 1 ]; then
  echo "模型来源 ${STAGE:-$MODEL_URL}，安装目录 $TARGET_DIR"
  exit 0
fi

REQ_SUM="$(shasum -a 256 "$REQ" | cut -d' ' -f1)"
if [ "$(cat "$RUNTIME/.req-asr" 2>/dev/null || true)" != "$REQ_SUM" ] || ! "$PY" -c 'import mlx_audio' 2>/dev/null; then
  "$PY" -m pip install -q -r "$REQ"
  echo "$REQ_SUM" > "$RUNTIME/.req-asr"
fi
if [ "$STAGE" != "$TARGET_DIR" ]; then
  "$PY" -c 'import os, sys; os.rename(sys.argv[1], sys.argv[2])' "$STAGE" "$TARGET_DIR"
  trap - EXIT
fi

# 用实际的本地路径验证 MLX 可以加载。
echo "setup-asr: 自检，加载模型"
if ! (cd "$RUNTIME" && INKFINCH_ASR_MODEL="$TARGET_DIR" "$PY" - <<'PYEOF'
import os
from mlx_audio.stt import load
load(os.environ["INKFINCH_ASR_MODEL"])
PYEOF
); then
  echo "模型自检失败，请把上面的输出发给维护者。" >&2
  exit 1
fi
echo "setup-asr: 本机识别已就绪"
