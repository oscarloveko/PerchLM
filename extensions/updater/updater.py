"""模块 5：自动更新器（静态 JSON 清单 + 独立更新器 + SHA256/签名校验 + 失败自动回滚 + 断网静默跳过）。"""

from __future__ import annotations

import hashlib
import hmac
import json
import shutil
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional, Tuple
from urllib.request import urlopen

from extensions.common import CapabilityState, ErrorCode


@dataclass
class UpdateManifest:
    version: str
    release_notes: str
    download_url: str
    sha256: str
    signature: str
    min_os_version: str = ""

    @classmethod
    def from_dict(cls, d: dict) -> "UpdateManifest":
        return cls(
            version=str(d["version"]),
            release_notes=str(d.get("release_notes", "")),
            download_url=str(d["download_url"]),
            sha256=str(d["sha256"]),
            signature=str(d.get("signature", "")),
            min_os_version=str(d.get("min_os_version", "")),
        )


def parse_semver(v: str) -> Tuple[int, ...]:
    nums = []
    for part in v.strip().lstrip("v").split("."):
        digits = "".join(ch for ch in part if ch.isdigit())
        nums.append(int(digits) if digits else 0)
    while len(nums) < 3:
        nums.append(0)
    return tuple(nums[:3])


def compute_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while True:
            b = f.read(1024 * 1024)
            if not b:
                break
            h.update(b)
    return h.hexdigest()


def sign_digest(sha256_hex: str, secret_key: str) -> str:
    """演示级 HMAC-SHA256 清单签名（生产环境请替换为非对称 Ed25519 / 代码签名证书，待验证）。"""
    return hmac.new(secret_key.encode("utf-8"), sha256_hex.encode("utf-8"), hashlib.sha256).hexdigest()


class AutoUpdater:
    """独立自动更新器：避免主程序自锁，支持校验中止与失败回滚旧版。"""

    def __init__(
        self,
        current_version: str,
        manifest_url: str,
        *,
        verify_secret: Optional[str] = None,
        timeout_sec: float = 5.0,
    ) -> None:
        self.current_version = current_version
        self.manifest_url = manifest_url
        self.verify_secret = verify_secret
        self.timeout_sec = timeout_sec
        self.state = CapabilityState(name="auto_updater")

    def check_update(self) -> Optional[UpdateManifest]:
        """检查更新；断网或源不可达时静默跳过，不阻塞主程序启动。"""
        if not self.state.enabled:
            return None
        if not self.manifest_url.lower().startswith(("http://", "https://")):
            self.state.record("ERROR", ErrorCode.UPDATER_OFFLINE, "更新清单地址不是 http/https，已跳过")
            return None
        try:
            with urlopen(self.manifest_url, timeout=self.timeout_sec) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            manifest = UpdateManifest.from_dict(data)
            if parse_semver(manifest.version) > parse_semver(self.current_version):
                self.state.record("INFO", ErrorCode.OK, f"发现新版本 {manifest.version}")
                return manifest
            return None
        except Exception as exc:
            self.state.record("INFO", ErrorCode.UPDATER_OFFLINE, f"离线或更新源不可达，已静默跳过：{exc}")
            return None

    def download_verify_and_apply(
        self,
        manifest: UpdateManifest,
        target_binary: Path,
        *,
        post_install_hook: Optional[Callable[[Path], None]] = None,
    ) -> Dict[str, object]:
        """下载到临时目录 -> 校验 SHA256 与签名 -> 备份旧版并替换 -> 失败自动回滚。"""
        target = Path(target_binary)
        backup = target.with_suffix(target.suffix + ".bak")

        if not manifest.download_url.lower().startswith(("http://", "https://")):
            self.state.record("ERROR", ErrorCode.UPDATER_VERIFY_FAILED, "更新包下载地址不是 http/https，已拒绝")
            return {
                "ok": False,
                "code": ErrorCode.UPDATER_VERIFY_FAILED.value,
                "error": "更新包下载地址非法，已保留当前旧版本。",
                "version": self.current_version,
            }

        with tempfile.TemporaryDirectory(prefix="perchlm_upd_") as td:
            tmp_pkg = Path(td) / f"update_{manifest.version}.bin"
            # 流式写盘，避免大更新包一次性读进内存
            with urlopen(manifest.download_url, timeout=30) as resp, tmp_pkg.open("wb") as out:
                total = 0
                while True:
                    chunk = resp.read(1024 * 1024)
                    if not chunk:
                        break
                    total += len(chunk)
                    if total > 2 * 1024 * 1024 * 1024:
                        self.state.record(
                            "ERROR", ErrorCode.UPDATER_VERIFY_FAILED, "更新包超过 2GB 安全上限，已中止"
                        )
                        return {
                            "ok": False,
                            "code": ErrorCode.UPDATER_VERIFY_FAILED.value,
                            "error": "更新包过大，已保留当前旧版本。",
                            "version": self.current_version,
                        }
                    out.write(chunk)

            # 1. SHA256 校验
            actual_sha = compute_sha256(tmp_pkg)
            if actual_sha.lower() != manifest.sha256.lower():
                self.state.record("ERROR", ErrorCode.UPDATER_VERIFY_FAILED, "更新包 SHA256 校验失败，已中止更新")
                return {
                    "ok": False,
                    "code": ErrorCode.UPDATER_VERIFY_FAILED.value,
                    "error": "下载文件 SHA256 校验不匹配，已保留当前旧版本。",
                    "version": self.current_version,
                }

            # 2. 签名校验（若配置了校验密钥）
            if self.verify_secret:
                expected_sig = sign_digest(actual_sha, self.verify_secret)
                if not hmac.compare_digest(expected_sig, manifest.signature):
                    self.state.record("ERROR", ErrorCode.UPDATER_VERIFY_FAILED, "更新包数字签名校验失败，已中止更新")
                    return {
                        "ok": False,
                        "code": ErrorCode.UPDATER_VERIFY_FAILED.value,
                        "error": "更新包数字签名无效，拒绝替换，已保留旧版本。",
                        "version": self.current_version,
                    }

            # 3. 备份旧版 -> 替换 -> 若安装后检查异常则自动回滚
            had_old = target.exists()
            backup_created = False
            write_started = False
            try:
                if had_old:
                    shutil.copy2(target, backup)
                    backup_created = True
                target.parent.mkdir(parents=True, exist_ok=True)
                write_started = True
                shutil.copy2(tmp_pkg, target)
                if post_install_hook:
                    post_install_hook(target)
                if backup.exists():
                    backup.unlink()
                self.current_version = manifest.version
                return {"ok": True, "version": manifest.version, "message": f"已成功更新至 {manifest.version}"}
            except Exception as exc:
                if backup_created and backup.exists():
                    shutil.copy2(backup, target)
                    backup.unlink(missing_ok=True)
                elif not had_old and write_started:
                    # 首次安装失败、没有旧版可回滚时，删除写了一半的新文件
                    try:
                        target.unlink(missing_ok=True)
                    except OSError:
                        pass
                self.state.record("ERROR", ErrorCode.UPDATER_ROLLBACK, f"更新替换失败，已自动回滚旧版：{exc}")
                return {
                    "ok": False,
                    "code": ErrorCode.UPDATER_ROLLBACK.value,
                    "error": f"安装过程异常，已自动回滚至 {self.current_version}：{exc}",
                    "version": self.current_version,
                }
