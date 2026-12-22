"""Word / PPT / Markdown 文件生成测试。"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from perchlm.core.document_files import (
    _slide_outline,
    generate_document,
    _first_title,
)


SAMPLE = """# 北京天气报告

## 一、今日概览
- 今天北京晴，最高 -7℃
- 明天晴转多云，3℃ / -7℃

## 二、出行建议
- 天气寒冷，建议穿厚羽绒服
- 空气质量较好，适合室内运动

## 三、总结
北京未来几天以晴到多云为主，气温较低，注意保暖。
"""


class TestDocumentFiles(unittest.TestCase):
    def test_docx_generation_contains_headings_and_bullets(self) -> None:
        from docx import Document

        with tempfile.TemporaryDirectory() as td:
            path = generate_document(
                SAMPLE,
                "docx",
                title="北京天气报告",
                sources=[{"title": "中国天气网", "url": "https://www.weather.com.cn/"}],
                output_dir=Path(td),
            )
            self.assertTrue(path.exists())
            self.assertEqual(path.suffix, ".docx")
            doc = Document(str(path))
            texts = [p.text for p in doc.paragraphs]
            self.assertIn("北京天气报告", texts)
            self.assertIn("一、今日概览", texts)
            self.assertTrue(any("最高 -7℃" in t for t in texts))
            self.assertTrue(any("中国天气网" in t for t in texts))

    def test_pptx_generation_splits_headings_into_slides(self) -> None:
        from pptx import Presentation

        with tempfile.TemporaryDirectory() as td:
            path = generate_document(
                SAMPLE,
                "pptx",
                title="北京天气报告",
                output_dir=Path(td),
            )
            self.assertTrue(path.exists())
            prs = Presentation(str(path))
            # 封面 + 3 个内容页
            self.assertEqual(len(prs.slides), 4)
            all_text = "\n".join(
                shape.text_frame.text
                for slide in prs.slides
                for shape in slide.shapes
                if hasattr(shape, "text_frame")
            )
            self.assertIn("北京天气报告", all_text)
            self.assertIn("一、今日概览", all_text)
            self.assertIn("厚羽绒服", all_text)
            self.assertIn("•", all_text)

    def test_outline_plain_paragraph_fallback_and_title(self) -> None:
        title, slides = _slide_outline("这是一段没有标题的总结。\n\n第二段说明天气很冷。", "默认标题")
        self.assertEqual(title, "默认标题")
        self.assertTrue(slides)
        self.assertIn("没有标题", "\n".join(slides[0][1]))
        md = "## 小标题\n内容"
        self.assertEqual(_first_title(md, ""), "小标题")
        with tempfile.TemporaryDirectory() as td:
            with self.assertRaises(ValueError):
                generate_document("", "docx", output_dir=Path(td))
            for kind in ("md", "txt"):
                p = generate_document(SAMPLE, kind, title="报告", output_dir=Path(td))
                self.assertTrue(p.read_text(encoding="utf-8").startswith(("# 报告", "报告")))


if __name__ == "__main__":
    unittest.main()
