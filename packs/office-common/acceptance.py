"""Exercise real office files using the bundled CPython 3.7 runtime (offline)."""
import argparse
import csv
import hashlib
import json
import platform
from pathlib import Path
import sys
import unittest
import zipfile


class OfficeAcceptance(unittest.TestCase):
    output = None

    def test_frozen_base(self):
        import docx
        import lxml.etree
        self.assertEqual(platform.python_version(), "3.7.9")
        self.assertEqual(docx.__version__, "0.8.11")
        self.assertEqual(lxml.etree.LXML_VERSION[:3], (4, 9, 4))

    def test_xml_guard_and_image_binary(self):
        import openpyxl.xml
        from PIL import Image
        self.assertTrue(openpyxl.xml.DEFUSEDXML)
        path = self.output / "codec.jpg"
        Image.new("RGB", (30, 20), "blue").save(str(path), format="JPEG")
        with Image.open(str(path)) as image:
            image.load()
            self.assertEqual(image.size, (30, 20))
            self.assertEqual(image.format, "JPEG")

    def test_docx_create_modify_table(self):
        from docx import Document
        path = self.output / "工作报告.docx"
        document = Document()
        document.add_heading("周报测试", 0)
        document.add_paragraph("初稿内容")
        table = document.add_table(rows=1, cols=2)
        table.rows[0].cells[0].text = "项目"
        table.rows[0].cells[1].text = "数量"
        cells = table.add_row().cells
        cells[0].text, cells[1].text = "离线验证", "12"
        document.save(str(path))
        reopened = Document(str(path))
        reopened.paragraphs[1].text = "修订后的中文内容"
        reopened.save(str(path))
        result = Document(str(path))
        self.assertEqual(result.paragraphs[1].text, "修订后的中文内容")
        self.assertEqual(result.tables[0].cell(1, 1).text, "12")

    def test_xlsx_read_modify_style_formula(self):
        from openpyxl import Workbook, load_workbook
        from openpyxl.styles import Font
        path = self.output / "汇总.xlsx"
        workbook = Workbook()
        sheet = workbook.active
        sheet.title = "汇总"
        sheet.append(["项目", "金额"])
        sheet.append(["甲", 12.5])
        sheet.append(["乙", 7.5])
        sheet["B4"] = "=SUM(B2:B3)"
        sheet["A1"].font = Font(bold=True)
        sheet["B2"].number_format = "0.00"
        workbook.save(str(path))
        reopened = load_workbook(str(path))
        reopened.active["B2"] = 15
        reopened.save(str(path))
        result = load_workbook(str(path))
        self.assertEqual(result.active["B2"].value, 15)
        self.assertEqual(result.active["B4"].value, "=SUM(B2:B3)")
        self.assertTrue(result.active["A1"].font.bold)
        self.assertEqual(result.active["B2"].number_format, "0.00")
        self.assertIsNone(load_workbook(str(path), data_only=True).active["B4"].value)

    def test_csv_json_txt_roundtrip(self):
        rows = [{"项目": "逗号,与引号\"", "数量": "12"}, {"项目": "第二行\n换行", "数量": "7"}]
        path = self.output / "明细.csv"
        with path.open("w", encoding="utf-8-sig", newline="") as stream:
            writer = csv.DictWriter(stream, fieldnames=["项目", "数量"])
            writer.writeheader()
            writer.writerows(rows)
        with path.open(encoding="utf-8-sig", newline="") as stream:
            result = list(csv.DictReader(stream))
        self.assertEqual(result, rows)
        payload = {"items": result, "total": sum(int(row["数量"]) for row in result)}
        target = self.output / "明细.json"
        target.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        self.assertEqual(json.loads(target.read_text(encoding="utf-8"))["total"], 19)
        text = self.output / "汇总.txt"
        text.write_text("合计：19\n", encoding="utf-8")
        self.assertEqual(text.read_text(encoding="utf-8"), "合计：19\n")

    def test_pptx_text_table_image_modify(self):
        from PIL import Image, ImageDraw
        from pptx import Presentation
        from pptx.util import Inches
        image = self.output / "示意.png"
        bitmap = Image.new("RGB", (160, 90), "white")
        ImageDraw.Draw(bitmap).rectangle((20, 20, 140, 70), fill="#397b54")
        bitmap.save(str(image))
        path = self.output / "周报.pptx"
        presentation = Presentation()
        slide = presentation.slides.add_slide(presentation.slide_layouts[5])
        slide.shapes.title.text = "中文周报"
        table = slide.shapes.add_table(2, 2, Inches(1), Inches(2), Inches(5), Inches(1)).table
        table.cell(0, 0).text = "数量"
        table.cell(1, 1).text = "12"
        slide.shapes.add_picture(str(image), Inches(1), Inches(4), width=Inches(2))
        presentation.save(str(path))
        reopened = Presentation(str(path))
        reopened.slides[0].shapes.title.text = "修订周报"
        reopened.save(str(path))
        result = Presentation(str(path))
        self.assertEqual(result.slides[0].shapes.title.text, "修订周报")
        self.assertEqual([s.table for s in result.slides[0].shapes if s.has_table][0].cell(1, 1).text, "12")
        self.assertEqual(sum(1 for s in result.slides[0].shapes if s.shape_type == 13), 1)
        with zipfile.ZipFile(str(path)) as archive:
            self.assertTrue(any(name.startswith("ppt/media/") for name in archive.namelist()))

    def test_xlsxwriter_chart_and_cached_formula(self):
        import xlsxwriter
        from openpyxl import load_workbook
        path = self.output / "图表.xlsx"
        with xlsxwriter.Workbook(str(path)) as book:
            sheet = book.add_worksheet("图表")
            sheet.write_column("A1", ["项目", "甲", "乙"])
            sheet.write_column("B1", ["金额", 12, 7])
            sheet.write_formula("B4", "=SUM(B2:B3)", None, 19)
            chart = book.add_chart({"type": "column"})
            chart.add_series({"categories": "='图表'!$A$2:$A$3", "values": "='图表'!$B$2:$B$3"})
            sheet.insert_chart("D2", chart)
        self.assertEqual(load_workbook(str(path), data_only=True).active["B4"].value, 19)
        self.assertEqual(load_workbook(str(path)).active["B4"].value, "=SUM(B2:B3)")
        with zipfile.ZipFile(str(path)) as archive:
            self.assertIn("xl/charts/chart1.xml", archive.namelist())

    def test_pdf_create_extract_merge_split(self):
        from reportlab.pdfgen import canvas
        from pypdf import PdfReader, PdfWriter
        source = self.output / "source.pdf"
        document = canvas.Canvas(str(source), pageCompression=1)
        for number in (1, 2):
            document.drawString(72, 720, "Office offline page %d" % number)
            document.showPage()
        document.save()
        reader = PdfReader(str(source))
        self.assertEqual(len(reader.pages), 2)
        self.assertIn("Office offline page 1", reader.pages[0].extract_text())
        text = self.output / "pdf-extracted.txt"
        text.write_text("\n".join(page.extract_text() for page in reader.pages), encoding="utf-8")
        pieces = []
        for index, page in enumerate(reader.pages):
            path = self.output / ("split-%d.pdf" % (index + 1))
            writer = PdfWriter()
            writer.add_page(page)
            with path.open("wb") as stream:
                writer.write(stream)
            pieces.append(path)
            self.assertEqual(len(PdfReader(str(path)).pages), 1)
        merged = PdfWriter()
        for path in reversed(pieces):
            merged.append(str(path))
        target = self.output / "merged.pdf"
        with target.open("wb") as stream:
            merged.write(stream)
        result = PdfReader(str(target))
        self.assertEqual(len(result.pages), 2)
        self.assertIn("Office offline page 2", result.pages[0].extract_text())

    def test_invalid_inputs_fail(self):
        from docx import Document
        from openpyxl import load_workbook
        from pptx import Presentation
        from pypdf import PdfReader
        for reader, suffix in ((Document, '.docx'), (load_workbook, '.xlsx'),
                               (Presentation, '.pptx'), (PdfReader, '.pdf')):
            path = self.output / ('invalid' + suffix)
            path.write_bytes(b"not an office document")
            with self.subTest(reader=reader.__name__):
                with self.assertRaises(Exception):
                    reader(str(path))

    def test_pdf_without_text_has_no_ocr(self):
        from reportlab.pdfgen import canvas
        from pypdf import PdfReader
        target = self.output / "graphics-only.pdf"
        document = canvas.Canvas(str(target))
        document.rect(70, 700, 80, 30, fill=1)
        document.showPage()
        document.save()
        self.assertEqual(PdfReader(str(target)).pages[0].extract_text(), "")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--report", type=Path, required=True)
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    OfficeAcceptance.output = args.out
    suite = unittest.defaultTestLoader.loadTestsFromTestCase(OfficeAcceptance)
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    report = {"python": sys.version, "platform": platform.platform(), "executable": sys.executable, "testsRun": result.testsRun,
              "successful": result.wasSuccessful(), "failures": [str(test) for test, _ in result.failures],
              "errors": [str(test) for test, _ in result.errors], "artifacts": []}
    report["modules"] = []
    for name in ("docx", "lxml", "openpyxl", "et_xmlfile", "pptx", "PIL", "xlsxwriter", "pypdf", "reportlab", "typing_extensions", "defusedxml"):
        try:
            module = __import__(name)
            report["modules"].append({"name": name, "file": str(module.__file__),
                                       "versionAttribute": getattr(module, "__version__", getattr(module, "Version", None))})
        except ImportError:
            report["modules"].append({"name": name, "missing": True})
    for path in sorted(args.out.iterdir()):
        if path.is_file():
            report["artifacts"].append({"path": path.name, "bytes": path.stat().st_size,
                                         "sha256": hashlib.sha256(path.read_bytes()).hexdigest()})
    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return 0 if result.wasSuccessful() else 1


if __name__ == "__main__":
    sys.exit(main())
