#!/usr/bin/env bash
# 模块 6：Linux AppImage / .deb 发布包 GPG 签名与 SHA256 校验脚本
# 状态：待验证（需在配置好发布 GPG 私钥的 Linux 构建机上实测）
set -euo pipefail

TARGET_PKG="${1:?用法: ./sign_linux_gpg.sh <PerchLM.AppImage|PerchLM.deb>}"
GPG_KEY_ID="${PERCHLM_GPG_KEY:-}"

sha256sum "$TARGET_PKG" > "${TARGET_PKG}.sha256"
if [ -n "$GPG_KEY_ID" ]; then
  gpg --batch --yes --armor --detach-sign --local-user "$GPG_KEY_ID" --output "${TARGET_PKG}.asc" "$TARGET_PKG"
  gpg --verify "${TARGET_PKG}.asc" "$TARGET_PKG"
else
  echo "[提示] 未设置 PERCHLM_GPG_KEY，已生成 SHA256 校验文件（未执行 GPG 签名）。"
fi
echo "完成：${TARGET_PKG}.sha256"
