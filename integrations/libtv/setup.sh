#!/usr/bin/env bash
# LibTV × 西枢词元 一键配置——引导脚本（macOS / Linux）
# 用法：
#   bash setup.sh
#   curl -fsSL https://api.xibuchantou.com/market/docs/libtv/setup.sh | bash
set -e

BASE="${LIBTV_XISHU_BASE:-https://api.xibuchantou.com/market/docs/libtv}"
BASE="${BASE%/}"
export LIBTV_XISHU_PUBLIC_BASE="${LIBTV_XISHU_PUBLIC_BASE:-${BASE%/market/docs/libtv}}"
APP="$HOME/.libtv-xishu"
mkdir -p "$APP"

PY=""
for c in python3 python; do
  if command -v "$c" >/dev/null 2>&1 && "$c" -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 8) else 1)' 2>/dev/null; then
    PY="$c"
    break
  fi
done

if [ -z "$PY" ]; then
  echo "需要 Python 3.8 或更高版本。"
  if [ "$(uname -s)" = "Darwin" ]; then
    echo "正在打开 macOS 命令行工具安装（里面包含 python3）……"
    xcode-select --install 2>/dev/null || true
    echo "装好后再双击一次本文件即可。"
  else
    echo "请先安装 python3（Ubuntu/Debian：sudo apt install python3；其他发行版用包管理器），然后重试。"
  fi
  read -r -p "按回车关闭…" _ 2>/dev/null || true
  exit 1
fi

echo "下载配置向导…"
if command -v curl >/dev/null 2>&1; then
  curl -fsSL "$BASE/libtv_xishu_setup.py" -o "$APP/libtv_xishu_setup.py" || {
    echo "下载配置向导失败，请检查网络后重试。" >&2
    read -r -p "按回车关闭…" _ 2>/dev/null || true
    exit 1
  }
elif command -v wget >/dev/null 2>&1; then
  wget -qO "$APP/libtv_xishu_setup.py" "$BASE/libtv_xishu_setup.py" || {
    echo "下载配置向导失败，请检查网络后重试。" >&2
    read -r -p "按回车关闭…" _ 2>/dev/null || true
    exit 1
  }
else
  echo "没有找到 curl 或 wget，无法下载。" >&2
  read -r -p "按回车关闭…" _ 2>/dev/null || true
  exit 1
fi

exec "$PY" "$APP/libtv_xishu_setup.py" "$@"
