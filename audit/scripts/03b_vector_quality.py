"""阶段三补充：chunk 文本可读性检查（发现乱码来源）。

判据：chunk 内 CJK 字符占比。正常中文医学文献 > 40%；编码失败的 PDF 接近 0%。
产出 out/vector_quality_extra.json，并追加到 vector_inventory.md 末尾。
"""

from __future__ import annotations

import json
import re
import statistics

from common import OUT_DIR, snapshot_settings, utf8_stdout, write_json

utf8_stdout()

_CJK = re.compile(r"[\u4e00-\u9fff]")
_ALNUM = re.compile(r"[A-Za-z0-9]")


def ratio(text: str) -> float:
    t = text or ""
    if not t:
        return 0.0
    return len(_CJK.findall(t)) / len(t)


def main() -> None:
    s = snapshot_settings()
    from pymilvus import MilvusClient

    c = MilvusClient(uri=str(s.milvus_db_path))
    rows = c.query(
        collection_name=s.milvus_collection,
        filter="",
        output_fields=["id", "content", "source_name", "page", "chunk_id"],
        limit=2000,
    )
    c.close()

    by_source: dict[str, list[float]] = {}
    for r in rows:
        by_source.setdefault(str(r["source_name"]), []).append(ratio(str(r["content"])))

    detail = []
    for name, vals in sorted(by_source.items()):
        detail.append(
            {
                "source_name": name,
                "chunks": len(vals),
                "cjk_ratio_mean": round(statistics.fmean(vals), 4),
                "cjk_ratio_min": round(min(vals), 4),
                "chunks_below_5pct": sum(1 for v in vals if v < 0.05),
            }
        )

    garbled = [d for d in detail if d["cjk_ratio_mean"] < 0.20]
    out = {
        "method": "CJK 字符占比 = 中文字符数 / chunk 总字符数（正常中文文献 >0.4）",
        "total_chunks": len(rows),
        "garbled_sources": garbled,
        "garbled_chunk_total": sum(d["chunks"] for d in garbled),
        "all_sources": detail,
    }
    write_json("vector_quality_extra.json", out)

    lines = [
        "",
        "## 3.7 补充：chunk 文本可读性（乱码来源识别）",
        "",
        "判据：CJK 字符占比 = 中文字符数 / 总字符数；正常中文医学文献 > 0.40。",
        "",
        "| 来源 | chunk 数 | 平均 CJK 占比 | 最低 | <5% 的 chunk |",
        "|---|---|---|---|---|",
    ]
    for d in sorted(detail, key=lambda x: x["cjk_ratio_mean"])[:8]:
        lines.append(
            f"| {d['source_name']} | {d['chunks']} | {d['cjk_ratio_mean']} | "
            f"{d['cjk_ratio_min']} | {d['chunks_below_5pct']} |"
        )
    lines += [
        "",
        f"判定为乱码（平均 CJK 占比 < 0.20）的来源 **{len(garbled)} 个**，"
        f"涉及 **{out['garbled_chunk_total']}** 个 chunk：",
        "",
    ]
    for d in garbled:
        lines.append(f"- {d['source_name']}（{d['chunks']} chunk，平均 CJK 占比 {d['cjk_ratio_mean']}）")
    lines.append("")

    path = OUT_DIR / "vector_inventory.md"
    text = path.read_text(encoding="utf-8")
    marker = "## 3.7 补充"
    if marker not in text:
        path.write_text(text + "\n".join(lines), encoding="utf-8")

    print("garbled sources:", len(garbled), "chunks:", out["garbled_chunk_total"])
    for d in garbled:
        print(" -", d["source_name"], d["cjk_ratio_mean"])


if __name__ == "__main__":
    main()
