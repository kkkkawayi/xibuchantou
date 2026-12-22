#!/bin/bash
# LibTV × 西枢词元 一键配置（macOS 双击运行）
set -o pipefail
cd "$HOME" || exit 1
echo "LibTV × 西枢词元 一键配置"
echo
URL="${LIBTV_XISHU_SETUP_URL:-https://api.xibuchantou.com/market/docs/libtv/setup.sh}"
if [ -z "${LIBTV_XISHU_BASE:-}" ]; then
  LIBTV_XISHU_BASE="${URL%/setup.sh}"
  export LIBTV_XISHU_BASE
fi
TMP_SH="${TMPDIR:-/tmp}/libtv-xishu-setup-$$.sh"
if ! curl -fsSL "$URL" -o "$TMP_SH"; then
  echo "下载失败：请检查网络 / 代理后重试，或手动打开安装页：$URL"
  read -n 1 -s -r -p "按任意键关闭这个窗口…" _ 2>/dev/null || true
  exit 1
fi
bash "$TMP_SH" "$@"
rc=$?
echo
read -n 1 -s -r -p "按任意键关闭这个窗口…" _ 2>/dev/null || true
echo
exit $rc
