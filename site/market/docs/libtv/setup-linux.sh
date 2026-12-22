#!/bin/bash
# LibTV × 西枢词元 一键配置（Linux）
set -o pipefail
BASE="${LIBTV_XISHU_BASE:-https://api.xibuchantou.com/market/docs/libtv}"
BASE="${BASE%/}"
URL="$BASE/setup.sh"
export LIBTV_XISHU_BASE="$BASE"

if command -v curl >/dev/null 2>&1; then
  curl -fsSL "$URL" | bash -s -- "$@"
  rc=$?
elif command -v wget >/dev/null 2>&1; then
  wget -qO- "$URL" | bash -s -- "$@"
  rc=$?
else
  echo "没有找到 curl 或 wget，无法下载安装脚本。" >&2
  echo "请先安装其中一个（Ubuntu/Debian：sudo apt install curl；CentOS：sudo yum install curl），再重新运行。" >&2
  rc=1
fi

if [ "$rc" -ne 0 ]; then
  echo "安装没有完成（退出码 ${rc}）。请检查网络后重试；也可以打开 ${BASE%/libtv}/libtv-setup.html 按手动步骤安装。" >&2
fi

if [ -t 0 ]; then
  echo
  read -r -p "按回车关闭…" _ 2>/dev/null || true
fi
exit "$rc"
