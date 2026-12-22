"""模块 6：跨平台发布与签名清单生成流水线（构建哈希 -> 签名 -> 生成静态更新 JSON）。"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Dict

from extensions.updater.updater import compute_sha256, sign_digest


def generate_release_manifest(
    artifact_path: Path,
    *,
    version: str,
    release_notes: str,
    download_url: str,
    signing_secret: str,
    min_os_version: str = "Windows 10 / macOS 13 / Ubuntu 22.04",
    output_json: Path,
) -> Dict[str, str]:
    """为发布产物计算 SHA256、生成签名并输出标准更新清单 JSON。"""
    sha = compute_sha256(artifact_path)
    sig = sign_digest(sha, signing_secret)
    manifest = {
        "version": version,
        "release_notes": release_notes,
        "download_url": download_url,
        "sha256": sha,
        "signature": sig,
        "min_os_version": min_os_version,
    }
    output_json.parent.mkdir(parents=True, exist_ok=True)
    output_json.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    # 同时输出标准 .sha256 校验文件
    sha_file = artifact_path.with_suffix(artifact_path.suffix + ".sha256")
    sha_file.write_text(f"{sha}  {artifact_path.name}\n", encoding="utf-8")
    return manifest
