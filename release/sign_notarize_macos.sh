#!/usr/bin/env bash
# 模块 6：macOS Developer ID 签名 + Hardened Runtime + notarytool 公证 + Stapling
# 状态：待验证（需在 macOS + Apple Developer 账号环境下实测）
set -euo pipefail

APP_PATH="${1:-dist/PerchLM.app}"
DMG_PATH="${2:-dist/PerchLM.dmg}"
SIGN_ID="${APPLE_DEVELOPER_ID:?请设置环境变量 APPLE_DEVELOPER_ID}"
NOTARY_PROFILE="${APPLE_NOTARY_PROFILE:?请设置 notarytool 凭据名 APPLE_NOTARY_PROFILE}"

echo "[1/4] 使用 Hardened Runtime 签名 .app ..."
codesign --deep --force --options runtime --timestamp --sign "$SIGN_ID" "$APP_PATH"
codesign --verify --deep --strict --verbose=2 "$APP_PATH"

echo "[2/4] 制作并签名 .dmg ..."
hdiutil create -volname "PerchLM" -srcfolder "$APP_PATH" -ov -format UDZO "$DMG_PATH"
codesign --force --timestamp --sign "$SIGN_ID" "$DMG_PATH"

echo "[3/4] 提交 Apple notarytool 公证..."
xcrun notarytool submit "$DMG_PATH" --keychain-profile "$NOTARY_PROFILE" --wait

echo "[4/4] 执行 Stapling 装订公证票据..."
xcrun stapler staple "$DMG_PATH"
spctl -a -vv -t open --context context:primary-signature "$DMG_PATH"
echo "macOS 签名与公证完成：$DMG_PATH"
