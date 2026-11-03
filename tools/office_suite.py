"""
ARIA — Office Suite Tool
Creates Word (.docx), Excel (.xlsx), and PowerPoint (.pptx) documents.
"""

from pathlib import Path

import sys
sys.path.insert(0, str(Path(__file__).parent.parent))
from tools.registry import ToolResult
from safety.sandbox import Sandbox
from memory.logger import logger
from config import WORKSPACE_DIR


class OfficeSuiteTool:
    """Creates Microsoft Office documents programmatically."""

    def __init__(self, sandbox: Sandbox):
        self.sandbox = sandbox

    def execute(self, params: dict) -> ToolResult:
        doc_type = params.get("doc_type", "docx")

        dispatch = {
            "docx": self._create_docx,
            "xlsx": self._create_xlsx,
            "pptx": self._create_pptx,
        }

        handler = dispatch.get(doc_type)
        if not handler:
            return ToolResult(success=False, error=f"Unsupported document type: {doc_type}")

        return handler(params)

    def _create_docx(self, params: dict) -> ToolResult:
        try:
            from docx import Document
            from docx.shared import Pt, Inches

            filename = params.get("filename", "document.docx")
            if not filename.endswith(".docx"):
                filename += ".docx"

            content = params.get("content", "")
            title = params.get("title", "")

            doc = Document()

            if title:
                doc.add_heading(title, level=0)

            # Parse content - handle headings and paragraphs
            for line in content.split("\n"):
                stripped = line.strip()
                if not stripped:
                    continue
                if stripped.startswith("# "):
                    doc.add_heading(stripped[2:], level=1)
                elif stripped.startswith("## "):
                    doc.add_heading(stripped[3:], level=2)
                elif stripped.startswith("### "):
                    doc.add_heading(stripped[4:], level=3)
                elif stripped.startswith("- ") or stripped.startswith("* "):
                    doc.add_paragraph(stripped[2:], style="List Bullet")
                elif stripped[0:3].replace(".", "").isdigit() and ". " in stripped:
                    doc.add_paragraph(stripped.split(". ", 1)[1], style="List Number")
                else:
                    doc.add_paragraph(stripped)

            path = self.sandbox.get_workspace_subpath(filename)
            path.parent.mkdir(parents=True, exist_ok=True)
            doc.save(str(path))

            return ToolResult(
                success=True,
                output=f"Created Word document: {filename}",
                data={"file_path": str(path), "filename": filename},
            )
        except ImportError:
            return ToolResult(
                success=False,
                error="python-docx not installed. Run: pip install python-docx"
            )
        except Exception as e:
            return ToolResult(success=False, error=f"Failed to create Word document: {e}")

    def _create_xlsx(self, params: dict) -> ToolResult:
        try:
            from openpyxl import Workbook
            from openpyxl.styles import Font, Alignment

            filename = params.get("filename", "spreadsheet.xlsx")
            if not filename.endswith(".xlsx"):
                filename += ".xlsx"

            content = params.get("content", "")
            title = params.get("title", "Sheet1")

            wb = Workbook()
            ws = wb.active
            ws.title = title

            # Parse content as rows (lines) and columns (tab or comma separated)
            for row_idx, line in enumerate(content.split("\n"), 1):
                stripped = line.strip()
                if not stripped:
                    continue

                # Try tab first, then comma
                if "\t" in stripped:
                    cells = stripped.split("\t")
                elif "," in stripped:
                    cells = stripped.split(",")
                else:
                    cells = [stripped]

                for col_idx, cell_value in enumerate(cells, 1):
                    cell = ws.cell(row=row_idx, column=col_idx, value=cell_value.strip())
                    # Bold first row (header)
                    if row_idx == 1:
                        cell.font = Font(bold=True)

            # Auto-adjust column widths
            for col in ws.columns:
                max_length = max(len(str(c.value or "")) for c in col)
                ws.column_dimensions[col[0].column_letter].width = min(max_length + 2, 50)

            path = self.sandbox.get_workspace_subpath(filename)
            path.parent.mkdir(parents=True, exist_ok=True)
            wb.save(str(path))

            return ToolResult(
                success=True,
                output=f"Created Excel spreadsheet: {filename}",
                data={"file_path": str(path), "filename": filename},
            )
        except ImportError:
            return ToolResult(
                success=False,
                error="openpyxl not installed. Run: pip install openpyxl"
            )
        except Exception as e:
            return ToolResult(success=False, error=f"Failed to create spreadsheet: {e}")

    def _create_pptx(self, params: dict) -> ToolResult:
        try:
            from pptx import Presentation
            from pptx.util import Inches, Pt

            filename = params.get("filename", "presentation.pptx")
            if not filename.endswith(".pptx"):
                filename += ".pptx"

            content = params.get("content", "")
            title = params.get("title", "Presentation")

            prs = Presentation()

            # Title slide
            slide_layout = prs.slide_layouts[0]
            slide = prs.slides.add_slide(slide_layout)
            slide.shapes.title.text = title
            if slide.placeholders[1]:
                slide.placeholders[1].text = "Generated by ARIA"

            # Parse content into slides (split by "---" or "## ")
            slides_content = []
            current_slide = {"title": "", "body": []}

            for line in content.split("\n"):
                stripped = line.strip()
                if stripped == "---" or stripped.startswith("## "):
                    if current_slide["title"] or current_slide["body"]:
                        slides_content.append(current_slide)
                    heading = stripped[3:] if stripped.startswith("## ") else ""
                    current_slide = {"title": heading, "body": []}
                elif stripped.startswith("# "):
                    continue  # Skip top-level heading (already used as title)
                elif stripped:
                    current_slide["body"].append(stripped)

            if current_slide["title"] or current_slide["body"]:
                slides_content.append(current_slide)

            # Create slides
            for sc in slides_content:
                slide_layout = prs.slide_layouts[1]  # Title + Content
                slide = prs.slides.add_slide(slide_layout)
                slide.shapes.title.text = sc["title"] or "Slide"
                body = slide.placeholders[1].text_frame
                body.clear()
                for i, line in enumerate(sc["body"]):
                    if i == 0:
                        body.paragraphs[0].text = line
                    else:
                        p = body.add_paragraph()
                        p.text = line

            path = self.sandbox.get_workspace_subpath(filename)
            path.parent.mkdir(parents=True, exist_ok=True)
            prs.save(str(path))

            return ToolResult(
                success=True,
                output=f"Created PowerPoint: {filename} ({len(slides_content)+1} slides)",
                data={"file_path": str(path), "filename": filename},
            )
        except ImportError:
            return ToolResult(
                success=False,
                error="python-pptx not installed. Run: pip install python-pptx"
            )
        except Exception as e:
            return ToolResult(success=False, error=f"Failed to create presentation: {e}")
