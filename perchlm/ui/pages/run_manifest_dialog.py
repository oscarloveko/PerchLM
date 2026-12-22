"""运行验收报告窗口：展示契约检查、source_span、证据、台账和暂存路径。"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, Optional

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QDialog, QFileDialog, QHBoxLayout, QHeaderView, QLabel, QPushButton,
    QPlainTextEdit, QTreeWidget, QTreeWidgetItem, QVBoxLayout,
)

from perchlm.core.services import RunController


class RunManifestDialog(QDialog):
    """只读展示 run_manifest.json；可打开原始 JSON 与脱敏版。"""

    def __init__(self, manifest: Dict[str, Any], *, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("运行验收报告（run_manifest）")
        self.resize(940, 640)
        self.manifest = manifest
        layout = QVBoxLayout(self)

        status = str(manifest.get("status") or "")
        reasons = ", ".join(manifest.get("reason_codes") or [])
        header = QLabel(
            f"运行：{manifest.get('run_id', '')}｜状态：{status}｜策略：{manifest.get('strategy', '')}\n"
            f"原因码：{reasons or '无'}\n"
            f"暂存路径：{manifest.get('staging_dir') or '无'}（incomplete 时正式工作区零修改）"
        )
        header.setWordWrap(True)
        layout.addWidget(header)

        self.tree = QTreeWidget()
        self.tree.setHeaderLabels(["检查", "类型", "严重度", "结果", "证据", "为什么验这个（原话）"])
        self.tree.header().setSectionResizeMode(5, QHeaderView.ResizeToContents)
        for row in RunController().check_rows(manifest):
            item = QTreeWidgetItem([
                str(row.get("id") or ""), str(row.get("type") or ""), str(row.get("severity") or ""),
                "通过" if row.get("passed") else "未通过",
                str(row.get("evidence") or ""), str(row.get("source_span") or "")[:240],
            ])
            item.setData(0, Qt.ItemDataRole.UserRole, row)
            self.tree.addTopLevelItem(item)
        self.tree.setAlternatingRowColors(True)
        layout.addWidget(self.tree, stretch=2)

        ledger = manifest.get("ledger") or []
        lines = [
            f"{e.get('path')}  {str(e.get('sha256', ''))[:16]}…  {e.get('writer_step')}  {e.get('bytes')} bytes"
            for e in ledger
        ]
        detail = QPlainTextEdit()
        detail.setReadOnly(True)
        detail.setPlaceholderText("产物台账（Artifact Ledger）")
        detail.setPlainText(
            "产物台账（写入步骤 + SHA256）：\n"
            + ("\n".join(lines) if lines else "（本轮无文件写入）")
            + "\n\n安全告知：脚本以当前 Windows 账户权限运行，暂存区不是操作系统级沙箱。"
        )
        layout.addWidget(detail, stretch=1)

        row = QHBoxLayout()
        open_json = QPushButton("打开原始 run_manifest.json")
        open_json.clicked.connect(self._open_raw)
        row.addWidget(open_json)
        row.addStretch()
        close = QPushButton("关闭")
        close.clicked.connect(self.accept)
        row.addWidget(close)
        layout.addLayout(row)

        self._raw_path = str(manifest.get("_source_path") or "")

    def _open_raw(self) -> None:
        path = self._raw_path
        if not path or not Path(path).is_file():
            path, _ = QFileDialog.getOpenFileName(self, "选择 run_manifest.json", "", "JSON 文件 (*.json)")
        if path:
            import os
            import subprocess
            import sys

            if sys.platform == "win32":
                os.startfile(path)  # noqa: S606
            else:
                subprocess.Popen(["xdg-open", path])
