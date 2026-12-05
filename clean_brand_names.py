# -*- coding: utf-8 -*-
"""清理文档中的品牌名与页脚文字（保留用户已做的编辑）。"""

import shutil
from pathlib import Path

from docx import Document

SRC = Path(r"D:\大健康\杏林大健康_项目说明与答辩要点.docx")
BAK = Path(r"D:\大健康\_tmp_src_backup.docx")
DST = Path(r"D:\大健康\项目说明与答辩要点.docx")

shutil.copyfile(SRC, BAK)

doc = Document(str(SRC))

# 1) 标题：去掉品牌名
title = doc.paragraphs[0]
if "杏林" in title.text:
    runs = title.runs
    first = runs[0]
    for r in runs[1:]:
        r._element.getparent().remove(r._element)
    first.text = "项目说明与答辩要点"

# 2) 正文：逐 run 替换
REPLACES = [
    ("（系统名「杏林大健康」）", ""),
    ("（系统名“杏林大健康”）", ""),
    ("「杏林大健康」", ""),
    ("杏林大健康 · ", ""),
    ("杏林大健康·", ""),
    ("杏林大健康", ""),
    ("杏林", ""),
]

report = []
targets = []
for para in doc.paragraphs:
    if "杏林" in para.text:
        targets.append(para)

for para in targets:
    before = para.text
    for run in para.runs:
        txt = run.text
        for old, new in REPLACES:
            if old in txt:
                txt = txt.replace(old, new)
        if txt != run.text:
            run.text = txt
    # 跨 run 兜底：若仍残留，按段重建（保留首个 run 的格式）
    if "杏林" in para.text:
        rebuilt = para.text
        for old, new in REPLACES:
            rebuilt = rebuilt.replace(old, new)
        runs = para.runs
        first = runs[0]
        for r in runs[1:]:
            r._element.getparent().remove(r._element)
        first.text = rebuilt
        report.append(f"REBUILT: {before[:30]} -> {rebuilt[:30]}")
    else:
        report.append(f"OK: {before[:30]} -> {para.text[:30]}")

# 3) 页脚文字清空
for sec in doc.sections:
    for p in list(sec.footer.paragraphs):
        for r in list(p.runs):
            r._element.getparent().remove(r._element)
    for p in list(sec.header.paragraphs):
        for r in list(p.runs):
            r._element.getparent().remove(r._element)

# 4) 文档属性里若含品牌名一并清掉
cp = doc.core_properties
for attr in ("title", "subject", "author", "last_modified_by", "comments", "keywords"):
    val = getattr(cp, attr, "") or ""
    if "杏林" in str(val):
        setattr(cp, attr, str(val).replace("杏林大健康", "").replace("杏林", ""))

doc.save(str(DST))

print("\n".join(report))
print("saved:", DST)
