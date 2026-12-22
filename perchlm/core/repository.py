"""PerchLM 本地模型库管理、标签收藏与离线模型包导出模块。

严格实现《PerchLM 开发总提示词》第 2.3、4.3、4.5 节规范：
- 递归扫描 + 增量 JSON 索引持久化（避免重复全盘解析）
- 从文件名与元信息自动识别参数量、量化类型、格式；识别失败标记“未知模型”支持手动补全
- 收藏、自定义标签、多选批量打标签与筛选
- 离线模型包导出：将模型 + 后端程序 + 一键启动脚本打包为离线压缩包，导出前校验依赖完整性
"""

from __future__ import annotations

import json
import re
import time
import zipfile
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Dict, List, Optional


SUPPORTED_EXTS = {".gguf", ".safetensors", ".bin"}


@dataclass
class LocalModelRecord:
    model_id: str
    name: str
    file_path: str
    size_bytes: int
    mtime: float
    param_size: str = "未知"
    quant_type: str = "未知"
    model_format: str = "未知模型"
    is_favorite: bool = False
    tags: List[str] = field(default_factory=list)
    needs_manual_completion: bool = False


class LocalModelRepository:
    """基于本地 JSON 数据库的增量模型库索引。"""

    PARAM_RE = re.compile(r"(\d+(?:\.\d+)?[bB])")
    QUANT_RE = re.compile(r"(Q[2-8]_[01K](?:_[SML])?|IQ[1-4]_[A-Z]+|FP16|BF16|AWQ|GPTQ)", re.IGNORECASE)

    def __init__(self, index_file: Path) -> None:
        self.index_file = Path(index_file)
        self.index_file.parent.mkdir(parents=True, exist_ok=True)
        self.records: Dict[str, LocalModelRecord] = {}
        self.load()

    def load(self) -> None:
        if not self.index_file.exists():
            return
        try:
            data = json.loads(self.index_file.read_text(encoding="utf-8"))
            for item in data.get("models", []):
                rec = LocalModelRecord(**item)
                self.records[rec.file_path] = rec
        except Exception:
            self.records = {}

    def save(self) -> None:
        payload = {
            "version": 1,
            "updated_at": time.time(),
            "models": [asdict(r) for r in self.records.values()],
        }
        self.index_file.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    @classmethod
    def parse_filename_metadata(cls, file_path: Path) -> tuple[str, str, str, bool]:
        stem = file_path.stem
        ext = file_path.suffix.lower()
        fmt = "GGUF" if ext == ".gguf" else ("Safetensors" if ext == ".safetensors" else "未知模型")
        p_match = cls.PARAM_RE.search(stem)
        q_match = cls.QUANT_RE.search(stem)
        param = p_match.group(1).upper() if p_match else "未知"
        quant = q_match.group(1).upper() if q_match else "未知"
        incomplete = (fmt == "未知模型" or param == "未知" or quant == "未知")
        return param, quant, fmt, incomplete

    def incremental_scan(self, model_root: Path) -> Dict[str, int]:
        """2.3 增量扫描：仅解析新增或修改时间变化的文件，移除已删除文件。"""
        root = Path(model_root)
        added = updated = removed = skipped = 0
        seen_paths: set[str] = set()

        if root.exists():
            for fp in root.rglob("*"):
                if not fp.is_file() or fp.suffix.lower() not in SUPPORTED_EXTS:
                    continue
                if any(k in fp.name.lower() for k in ("mmproj", "projector")):
                    # 视觉投影文件随主模型使用，不当作独立模型展示。
                    continue
                sp = str(fp.resolve())
                seen_paths.add(sp)
                st = fp.stat()
                existing = self.records.get(sp)
                if existing and abs(existing.mtime - st.st_mtime) < 1e-3 and existing.size_bytes == st.st_size:
                    skipped += 1
                    continue
                param, quant, fmt, incomplete = self.parse_filename_metadata(fp)
                rec = LocalModelRecord(
                    model_id=existing.model_id if existing else f"mdl_{abs(hash(sp)) % 10**8}",
                    name=existing.name if existing else fp.stem,
                    file_path=sp,
                    size_bytes=st.st_size,
                    mtime=st.st_mtime,
                    param_size=param,
                    quant_type=quant,
                    model_format=fmt,
                    is_favorite=existing.is_favorite if existing else False,
                    tags=existing.tags if existing else [],
                    needs_manual_completion=incomplete,
                )
                if existing:
                    updated += 1
                else:
                    added += 1
                self.records[sp] = rec

        for old_path in list(self.records.keys()):
            if any(k in Path(old_path).name.lower() for k in ("mmproj", "projector")):
                del self.records[old_path]
                continue
            if old_path not in seen_paths and not Path(old_path).exists():
                del self.records[old_path]
                removed += 1

        self.save()
        return {"added": added, "updated": updated, "removed": removed, "skipped": skipped}

    def batch_add_tags(self, file_paths: List[str], new_tags: List[str]) -> int:
        """4.3 多选批量打标签并持久化。"""
        count = 0
        for fp in file_paths:
            rec = self.records.get(fp)
            if rec:
                merged = sorted(set(rec.tags).union(t.strip() for t in new_tags if t.strip()))
                rec.tags = merged
                count += 1
        self.save()
        return count

    def filter_models(
        self, *, tag: Optional[str] = None, favorites_only: bool = False
    ) -> List[LocalModelRecord]:
        res = list(self.records.values())
        if favorites_only:
            res = [r for r in res if r.is_favorite]
        if tag:
            res = [r for r in res if tag in r.tags]
        return res

    def export_offline_bundle(
        self, model_file: Path, backend_executable: Path, output_zip: Path
    ) -> Path:
        """4.5 离线模型包导出：校验依赖完整性并附带 Windows 一键启动脚本。"""
        if not model_file.exists():
            raise FileNotFoundError(f"模型文件缺失，无法导出：{model_file}")
        if not backend_executable.exists():
            raise FileNotFoundError(f"后端程序缺失，无法导出：{backend_executable}")

        start_bat = (
            "@echo off\r\n"
            "chcp 65001 >nul\r\n"
            f"echo 正在启动 PerchLM 离线模型：{model_file.name}\r\n"
            f'"{backend_executable.name}" -m "{model_file.name}" --host 127.0.0.1 --port 11435\r\n'
            "pause\r\n"
        )
        output_zip.parent.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(output_zip, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.write(model_file, arcname=model_file.name)
            zf.write(backend_executable, arcname=backend_executable.name)
            zf.writestr("一键启动推理.bat", start_bat.encode("utf-8"))
        return output_zip
