#!/usr/bin/env python3
"""Optional real-document integration smoke, with installed Crew parsers.
Developer-only fixture dependencies: python-docx, python-pptx, openpyxl, reportlab.
Run using an interpreter where Crew is importable even under Python -I (PDF child).
No generated Office document, external dependency, or host code goes in the App.
"""
import hashlib
import json
import tempfile
import zipfile
from pathlib import Path

from docx import Document
from pptx import Presentation
from pptx.util import Inches
from openpyxl import Workbook
from reportlab.pdfgen import canvas
from kiro_byo.native_tools import NativeToolRuntime
import kiro_crew


def variant(source, dest, old, new):
    with zipfile.ZipFile(source) as z, zipfile.ZipFile(dest, 'w', zipfile.ZIP_DEFLATED) as out:
        for item in z.infolist():
            data=z.read(item)
            if item.filename=='[Content_Types].xml':
                assert old in data
                data=data.replace(old,new)
            out.writestr(item,data)


def main():
    with tempfile.TemporaryDirectory(prefix='byo-office-smoke-') as tmp:
        root=Path(tmp)
        expected='Cardinal test document'
        word=root/'报告.docx';doc=Document();doc.add_paragraph(expected);doc.save(word)
        slide=root/'幻灯片.pptx';deck=Presentation();s=deck.slides.add_slide(deck.slide_layouts[6]);s.shapes.add_textbox(Inches(1),Inches(1),Inches(5),Inches(1)).text=expected;deck.save(slide)
        book=root/'表格.xlsx';wb=Workbook();wb.active['A1']=expected;wb.active['B2']='=1+2';wb.save(book)
        pdf=root/'报告.pdf';c=canvas.Canvas(str(pdf));c.drawString(50,750,expected);c.save()
        groups=[(word,'application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml',{
                'docm':'application/vnd.ms-word.document.macroEnabled.main+xml',
                'dotx':'application/vnd.openxmlformats-officedocument.wordprocessingml.template.main+xml',
                'dotm':'application/vnd.ms-word.template.macroEnabledTemplate.main+xml'}),
                (slide,'application/vnd.openxmlformats-officedocument.presentationml.presentation.main+xml',{
                'pptm':'application/vnd.ms-powerpoint.presentation.macroEnabled.main+xml',
                'ppsx':'application/vnd.openxmlformats-officedocument.presentationml.slideshow.main+xml',
                'ppsm':'application/vnd.ms-powerpoint.slideshow.macroEnabled.main+xml',
                'potx':'application/vnd.openxmlformats-officedocument.presentationml.template.main+xml',
                'potm':'application/vnd.ms-powerpoint.template.macroEnabled.main+xml'}),
                (book,'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml',{
                'xlsm':'application/vnd.ms-excel.sheet.macroEnabled.main+xml',
                'xltx':'application/vnd.openxmlformats-officedocument.spreadsheetml.template.main+xml',
                'xltm':'application/vnd.ms-excel.template.macroEnabled.main+xml'})]
        for src,old,variants in groups:
            for suffix,mime in variants.items():variant(src,src.with_suffix('.'+suffix),old.encode(),mime.encode())
        results=[]
        rt=NativeToolRuntime(root)
        try:
            for p in sorted(root.iterdir()):
                if not p.is_file(): continue
                before=hashlib.sha256(p.read_bytes()).hexdigest()
                text=rt.execute(rt.validate('read',dict(path=p.name,mode='auto'))).text
                assert expected in text, (p.name,text)
                assert hashlib.sha256(p.read_bytes()).hexdigest()==before
                results.append({'format':p.suffix,'bytes':p.stat().st_size,'preview_verified':True,'source_unchanged':True})
            xml=rt.execute(rt.validate('read',dict(path=book.name,mode='package',member='xl/worksheets/sheet1.xml'))).text
            assert '<f>1+2</f>' in xml
        finally:rt.close()
        print(json.dumps({'crew_version':kiro_crew.__version__,'crew_source':kiro_crew.__file__,'document_results':results,'formula_source_verified':True,'macros':'content-type variants only; no macros present or executed'},ensure_ascii=False,indent=2))


if __name__=='__main__':main()
