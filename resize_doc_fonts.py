# -*- coding: utf-8 -*-
"""整体放大字号（保留内容与用户编辑）。"""

import shutil
from pathlib import Path

from docx import Document
from docx.shared import Pt

PATH = Path(r"D:\大健康\项目说明与答辩要点.docx")
BAK = Path(r"D:\大健康\_tmp_before_resize.docx")
shutil.copyfile(PATH, BAK)

# 原字号 -> 新字号（按用途分档，约 +1.5pt）
SIZE_MAP = {
    20.0: 23.0,   # 文档标题
    16.0: 18.0,
    14.0: 16.0,   # 一级标题
    11.5: 13.0,   # 二级标题
    10.5: 12.0,   # 正文
    9.0: 10.0,    # 表格
    8.5: 9.5,
}


def resize(runs):
    for run in runs:
        size = run.font.size
        if size is None:
            continue
        old = float(size.pt)
        new = SIZE_MAP.get(old)
        if new is None:
            new = round(old * 1.15 * 2) / 2
        run.font.size = Pt(new)


doc = Document(str(PATH))

for para in doc.paragraphs:
    resize(para.runs)
    fmt = para.paragraph_format
    if fmt.space_after is not None:
        fmt.space_after = Pt(round(float(fmt.space_after.pt) * 1.1, 1))
    if fmt.space_before is not None:
        fmt.space_before = Pt(round(float(fmt.space_before.pt) * 1.1, 1))

for table in doc.tables:
    for row in table.rows:
        for cell in row.cells:
            for para in cell.paragraphs:
                resize(para.runs)

for section in doc.sections:
    for para in list(section.header.paragraphs) + list(section.footer.paragraphs):
        resize(para.runs)

doc.save(str(PATH))
print("resized:", PATH)
