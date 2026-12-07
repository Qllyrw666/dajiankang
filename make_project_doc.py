# -*- coding: utf-8 -*-
"""生成《大健康 · 项目说明与答辩要点》DOCX（口语化讲稿版）。"""

import re

from docx import Document
from docx.enum.table import WD_TABLE_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Cm, Pt, RGBColor

BRAND = "1F5B4E"
ACCENT = "2E7D6B"
RED = "C00000"
GREY = "6B7280"
HEAD_BG = "E8F3EF"

doc = Document()

# ---------- 页面 ----------
sec = doc.sections[0]
sec.page_width, sec.page_height = Cm(21), Cm(29.7)
sec.left_margin = sec.right_margin = Cm(2.2)
sec.top_margin = Cm(2.1)
sec.bottom_margin = Cm(2.0)

normal = doc.styles["Normal"]
normal.font.name = "宋体"
normal.font.size = Pt(10.5)
normal.paragraph_format.line_spacing = 1.45
normal.paragraph_format.space_after = Pt(6)


def _set_font(run, name="宋体", size=10.5, bold=False, color=None):
    run.font.name = name
    run.font.size = Pt(size)
    run.bold = bold
    if color:
        run.font.color.rgb = RGBColor.from_string(color)
    rpr = run._element.get_or_add_rPr()
    rfonts = rpr.find(qn("w:rFonts"))
    if rfonts is None:
        rfonts = OxmlElement("w:rFonts")
        rpr.append(rfonts)
    for attr in ("w:eastAsia", "w:ascii", "w:hAnsi"):
        rfonts.set(qn(attr), name)


def _bottom_border(paragraph, color=BRAND, size=6):
    ppr = paragraph._p.get_or_add_pPr()
    pbdr = OxmlElement("w:pBdr")
    bottom = OxmlElement("w:bottom")
    bottom.set(qn("w:val"), "single")
    bottom.set(qn("w:sz"), str(size))
    bottom.set(qn("w:space"), "3")
    bottom.set(qn("w:color"), color)
    pbdr.append(bottom)
    ppr.append(pbdr)


def _shade(cell, hex_fill):
    tcpr = cell._tc.get_or_add_tcPr()
    shd = OxmlElement("w:shd")
    shd.set(qn("w:fill"), hex_fill)
    tcpr.append(shd)


TOKEN = re.compile(r"(【[^】]*】|\*\*[^*]+\*\*)")


def _fill(p, text, size=10.5, base_color=None):
    for piece in TOKEN.split(text):
        if not piece:
            continue
        if piece.startswith("【") and piece.endswith("】"):
            _set_font(p.add_run(piece), "宋体", size, bold=True, color=RED)
        elif piece.startswith("**") and piece.endswith("**"):
            _set_font(p.add_run(piece[2:-2]), "宋体", size, bold=True, color=base_color or BRAND)
        else:
            _set_font(p.add_run(piece), "宋体", size, color=base_color)


def para(text, size=10.5, space_after=6, color=None):
    p = doc.add_paragraph()
    p.paragraph_format.space_after = Pt(space_after)
    p.paragraph_format.line_spacing = 1.45
    _fill(p, text, size, color)
    return p


def h1(text):
    p = doc.add_paragraph()
    p.paragraph_format.space_before = Pt(14)
    p.paragraph_format.space_after = Pt(6)
    p.paragraph_format.keep_with_next = True
    _set_font(p.add_run(text), "微软雅黑", 14, bold=True, color=BRAND)
    _bottom_border(p)
    return p


def h2(text):
    p = doc.add_paragraph()
    p.paragraph_format.space_before = Pt(9)
    p.paragraph_format.space_after = Pt(3)
    p.paragraph_format.keep_with_next = True
    _set_font(p.add_run(text), "微软雅黑", 11.5, bold=True, color=ACCENT)
    return p


def bullets(items, size=10.5):
    for item in items:
        p = doc.add_paragraph(style="List Bullet")
        p.paragraph_format.space_after = Pt(2)
        p.paragraph_format.line_spacing = 1.4
        p.paragraph_format.left_indent = Cm(0.75)
        _fill(p, item, size)


def _no_split(row, header=False):
    trpr = row._tr.get_or_add_trPr()
    cant = OxmlElement("w:cantSplit")
    trpr.append(cant)
    if header:
        th = OxmlElement("w:tblHeader")
        trpr.append(th)


def table(headers, rows, widths, font_size=9):
    t = doc.add_table(rows=1, cols=len(headers))
    t.style = "Table Grid"
    t.alignment = WD_TABLE_ALIGNMENT.CENTER
    t.autofit = False
    _no_split(t.rows[0], header=True)
    for i, head in enumerate(headers):
        cell = t.rows[0].cells[i]
        cell.width = Cm(widths[i])
        cell.text = ""
        p = cell.paragraphs[0]
        p.paragraph_format.space_after = Pt(2)
        p.paragraph_format.space_before = Pt(2)
        _set_font(p.add_run(head), "微软雅黑", font_size, bold=True, color=BRAND)
        _shade(cell, HEAD_BG)
    for row in rows:
        tr = t.add_row()
        _no_split(tr)
        cells = tr.cells
        for i, value in enumerate(row):
            cells[i].width = Cm(widths[i])
            cells[i].text = ""
            p = cells[i].paragraphs[0]
            p.paragraph_format.space_after = Pt(2)
            p.paragraph_format.space_before = Pt(2)
            p.paragraph_format.line_spacing = 1.25
            _fill(p, value, font_size)
    doc.add_paragraph().paragraph_format.space_after = Pt(2)
    return t


def callout(text):
    t = doc.add_table(rows=1, cols=1)
    t.autofit = False
    cell = t.rows[0].cells[0]
    cell.width = Cm(16.4)
    _shade(cell, "F3F8F6")
    cell.text = ""
    p = cell.paragraphs[0]
    p.paragraph_format.space_before = Pt(6)
    p.paragraph_format.space_after = Pt(6)
    _fill(p, text, 10.5)
    doc.add_paragraph().paragraph_format.space_after = Pt(2)


# ---------- 标题区 ----------
p = doc.add_paragraph()
p.paragraph_format.space_before = Pt(6)
p.paragraph_format.space_after = Pt(2)
_set_font(p.add_run("大健康项目说明与答辩要点"), "微软雅黑", 20, bold=True, color=BRAND)

p = doc.add_paragraph()
p.paragraph_format.space_after = Pt(10)
_set_font(p.add_run("口语讲稿版　｜　数字口径：仓库实测（代码 / manifest / 验收报告）　｜　按模板 14 个问题编排"), "宋体", 9.5, color=GREY)
_bottom_border(p, BRAND, 8)

callout("**开场一句话：**这个项目说白了就一件事——把「接个大模型直接答」改成「有依据、能追溯、能运维」的医学问答。图谱给结构化事实，文献给语义佐证；两边都答不出，就老老实实回一句「未收录」，不编。")

# ---------- 1 ----------
h1("一、项目背景（1 分钟能说清）")
para("**甲方是干什么的：**一家做医疗健康服务的机构，这套系统是给他们内部员工用的问答工具，名字叫「智能问答系统」。员工碰到「这病忌吃什么」「该挂哪个科」，不用再去翻文件，直接问它就行。")
para("**为什么做**，说白了三个痛点：")
bullets([
    "**知识散，口径还对不上**：甲方手上的指南、论文加起来两百来篇，本期首批入库 25 篇；另外还有一套 4.4 万节点的内部知识图谱。同一个问题，两个人翻不同文件，给出的答案可能就不一样。",
    "**大模型在医疗场景是真的会编**：答错病名其实不可怕，可怕的是它「看着挺像那么回事」地补一个药名、一个剂量、一个科室。员工真拿去用了，这是真实的业务风险，不是体验问题。",
    "**没有观测就不敢上线**：文献增删、图谱有没有漂、回答质量、快慢——这几件事只要缺一样观测手段，系统就只能演示，交不出去。",
])
para("所以这个项目本质上不是「接个大模型 API」，而是**给模型的输出装几道闸门**，顺手把知识库做成一份能运维的资产。")

# ---------- 2 ----------
h1("二、项目架构（2 分钟）")
para("整体是 **DDD + 分层架构 + 端口适配器**。依赖方向是单向的，外层依赖内层，反过来不行。这条不靠大家自觉——写了一个 AST 分层守卫测试，谁 import 反了，CI 直接红。")
table(
    ["层", "干的事", "本项目里具体是什么"],
    [
        ["interfaces", "对外契约", "FastAPI 路由、请求 ID / 限流中间件、统一错误体（严格三字段）、/ask、/meta、/health"],
        ["application", "用例编排", "状态图流水：识别 → 检索 → 依据判定 → 生成 → 依据检查 → 收敛"],
        ["domain", "与框架无关的规则", "Answer 聚合根、Evidence / Intent 值对象、端口 Protocol、18 类意图、10 条关系目录、安全拦截"],
        ["infrastructure", "外部适配", "Neo4j 只读客户端、Milvus Lite、BGE-M3、BM25、Redis、LLM"],
        ["fallback", "降级链", "把任意失败收敛成 6 种明确状态之一，绝不返回空"],
        ["composition", "组合根", "全项目唯一的装配处，换实现只改这里"],
    ],
    [3.0, 4.4, 9.0],
)
para("另外还有一个并行上下文 **ops_console**，就是管理后台，A0 之后加的：鉴权、观测、资料入库、任务、审计。它跟问答域之间只走端口，**不允许反向依赖**。")
para("**为什么是 DDD，不直接上 MVC？**说白了，这个项目最难的地方不在接口怎么写，而在「什么算有依据」这一条判断。这条规则要是写在路由里，很快就会被缓存、检索参数、LLM 的细节一层层污染，最后变成「在 controller 里写一堆 if」。所以它必须待在不依赖任何框架的 domain 层——这也是我后面所有设计的前提。")

# ---------- 3 ----------
h1("三、核心功能与我的职责（3-5 分钟）")
para("核心功能五块：")
bullets([
    "**22 类意图的问答**：18 类固定（疾病—症状 / 病因 / 预防 / 治疗 / 并发症 / 忌吃 / 宜吃 / 药品 / 检查 / 科室……）+ 4 类流程（开放问题、直答、拒绝、未知）。每一类背后对应一条只读的、参数化的 Cypher 模板。",
    "**双来源混合检索**：图谱给结构化事实，文献给向量 / BM25 的语义证据，用 RRF 融合，每条来源打标签。",
    "**依据闸门与守卫**：面向闸门、相关依据闸门、生成后的剪句守卫，三层。",
    "**降级与可观测**：6 种回答状态、4 级可靠性、request_id 全链路、分层缓存。",
    "**员工端 + 管理后台**：前台能问答、能停止生成、有 429 冷却、能点开依据面板；后台做观测、资料入库、配置申请、错误流水。",
])
para("**我负责的是后端**，具体三块：")
bullets([
    "端到端主链路：意图识别 → 实体解析 → 检索 → 依据判定 → 生成 → 守卫 → 降级收敛；",
    "契约与验收：错误码体系、/ask 响应 9 个字段、ACC 36 条对照；",
    "评测：36 条黄金集 + 15 条 smoke，全部跑确定性替身，不依赖外部服务。",
])
para("挑一块展开，**依据判定这条链**：它从「把问题拆成主体 + 问的是什么属性」开始，接着判断「证据里有没有直接说这件事」，然后生成完再把越界的句子剪掉，最后落到 reliability 四级。这条链上每一环都有单测——因为它是这个产品能站住的原因，别的层写错只是不好用，这一层写错就是胡说。")

# ---------- 4 ----------
h1("四、项目亮点（3-5 分钟）")
h2("亮点一：把「不编造」从提示词变成一条能执行的判断")
para("现在大多数 RAG 的做法，是在 prompt 里写一句「不要编造」，然后模型该编还是编。我们把它拆成三层确定性的判断：证据里压根没有用户问的这个「面向」（科室 / 用药 / 并发症……），就不调生成模型，直接回一句确定话术；文献一条都没命中问题锚点，就把整批证据清空；生成完了，再用「数字必须带单位」「实体必须在白名单里」做剪句。")
para("**这个亮点真正值钱的地方，是它可测**。每道闸门都配了一条反向自检用例——把规则删掉，测试必须变红。不然你说它有用，也只是你觉得。")
h2("亮点二：图谱和文献是两条源，按「面向」分工，而不是二选一")
para("图谱能答「某病挂什么科」这种**唯一正确答案**，但答不了「为什么」；文献能答「为什么」，可它一段话里经常同时提到三个病。所以我们不是二选一，而是看问题问的是什么：科室 / 药品 / 检查 / 饮食是闭集，只查图谱；症状 / 并发症是开集，允许文献补充。")
para("**亮点在于这个取舍是从数据形态推出来的，不是拍脑袋定个 top_k。**")
h2("亮点三：把时延当功能做，而不是事后调参")
para("现在是 P50 1.99s、P95 3.44s；同一个问题、同一个版本命中进程内缓存是 27~43ms。做法四件事：证据预算从 6000 字压到 3500、回答硬上限 450 字并按句截断、缓存分两层（L1 进程内 + Redis 熔断）、启动时预热。")
para("**每一项都有对应的取舍记录**——比如砍证据预算，是拿一点召回换确定性时延。不是「调了个参数，变快了」。")

# ---------- 5 ----------
h1("五、开发中遇到的问题（3-5 分钟）")
h2("问题一：Milvus Lite 一个进程独占，入库跟服务必然打架")
para("**背景**：向量库用的是 Milvus Lite，嵌入式，整个库就是一个 DB 文件。部署形态是单机、单 worker。")
para("**问题**：做资料入库的时候发现，服务一跑起来，再去跑 CLI 入库脚本，必报 DataDirLockedError——同一时刻这个文件只能有一个客户端拿着。最开始想的是「那入库单独起个进程吧」，试下来这条路根本不通。")
para("**方案**：最后把入库收进服务进程里执行，而且强制复用同一个 DocumentStore 实例，不许新建 client；进程之间用文件锁互斥，后台任务全部串行，同一时刻只允许一个入库在跑；入库期间对外统一返回 503 加 Retry-After，文案写清楚「知识库更新中」。")
para("**结果**：入库从「偶发失败」变成「要么排队、要么明确拒绝」，用户侧从「莫名报错」变成「稍后重试」。")
para("**代价我也直说**：这套是靠单机部署换来的，一旦要横向扩容，这个假设就不成立了。所以我把它当成硬约束写进文档，而不是藏起来当技巧。")
h2("问题二：召回「沾边不对题」，模型就用常识把答案补圆了")
para("**背景**：检索引擎是按相似度返回 top-k 的，库里有没有答案，它都照返。")
para("**问题**：问「低钙血症看什么科」，召回来的是治疗面的证据，模型非常顺手地补了个「内分泌科」；问「头晕伴恶心」，召回一堆糖尿病文献，回答跟着跑偏。**这其实是业务上没提前想到的场景**——需求方当初只说「能答就行」，没人定义过「答不了的时候怎么办」。")
para("**方案**：加「面向闸门」——先把问题拆成主体 + 所问属性，证据里没有直接陈述这个属性的条目，就不调生成模型，直接回一句确定话术，比如「现有资料未收录该病的就诊科室」。上面再叠一层「相关依据闸门」：文献要是一条都没命中问题锚点，整批证据作废。")
para("**结果**：科室类问题的「编造科室」清零，回答里也不会再出现别的病种的转述。也顺手把产品边界讲明白了：库里没有的，系统就说没有，而不是给个「看着对」的答案。")

# ---------- 6 ----------
h1("六、量化数据")
para("能说几个说几个，不编。")
table(
    ["维度", "数字", "口径"],
    [
        ["图谱覆盖率", "18 / 18 类固定问答真实通过", "每类一条只读 Cypher，实测零写入"],
        ["文献量级", "25 篇 PDF / 617 个 chunk", "manifest.json，含 1 篇重复被跳过"],
        ["图谱规模", "44,112 节点 / 7 标签 / 10 种关系", "甲方图谱实测"],
        ["时延", "P50 1.99s / P95 3.44s；缓存命中 27~43ms", "热态实测，非压测"],
        ["回答长度", "正文硬上限 450 字（超了按句截断）；整条回答实测 447~500 字", "含提示语与依据清单"],
        ["质量", "ACC 36/36；离线评测 51 条全过（36 固定 + 15 smoke）", "确定性替身，可重复"],
        ["回归", "1,371 项通过 / 0 失败 / 0 跳过", "当前冻结基线 tests/baseline.json"],
        ["QPS", "**未做压测**", "单 worker + 嵌入式向量库，不宣称 QPS"],
    ],
    [3.2, 6.8, 6.4],
)
para("**QPS 这条我主动说明**：这个系统的瓶颈不在接口层，而在 LLM 生成和向量库上，单机形态下报一个 QPS 数字是误导。真实约束是「单 worker、入库串行、P95 3.4 秒」——说清楚比编一个数字更有说服力。")
para("**回归的口径也说一句**：1,371 是当前冻结基线；早期只有问答域的时候是 665 项，后台起来以后涨上来的。我们的 Gate 是「基线只增不减、新增失败必须为 0」。")

# ---------- 7 ----------
h1("七、项目数据来源")
h2("知识图谱（结构化事实）")
bullets([
    "来源：甲方提供的医学知识图谱，我们是只读接入，客户端里内置了写语句黑名单；",
    "规模：7 个标签（疾病 / 症状 / 药品 / 食品 / 检查 / 科室 / 生产商）、10 种关系、44,112 个节点；",
    "用途：18 类固定问答的参数化 Cypher。答案里的「科室、药名、检查名」只能从这里来。",
])
h2("向量库（语义佐证）")
bullets([
    "来源：25 篇中文医学文献（指南 + 期刊论文，覆盖高血压、糖尿病、肥胖、肿瘤等）；",
    "规模：617 个 chunk，切片 500 字、重叠 80 字；",
    "可追溯：每条证据都带 source_name + 页码 + chunk_id，前端依据面板能直接回看原文片段；",
    "版本：知识库有内容指纹 kb_version，它同时也是缓存 key 的失效依据。",
])

# ---------- 8 ----------
h1("八、技术选型追问（5 个，一般会连着追）")
h2("① 递归切片到底怎么递归的")
para("用的是 RecursiveCharacterTextSplitter，但做了两步改造：先按页切，页内再递归。递归的机制是「按分隔符优先级逐级往下退」——段落 → 行 → 句号 → 分号 → 逗号 → 空格 → 单字，只有当前这一级切完还是超长，才降到下一级，所以不会把一句话从中间劈开。参数 500 / 80：500 是中文指南里单段信息量的经验值，80 是保证跨 chunk 的句子还有上下文。")
h2("② 多路召回是怎么合的")
para("三路：稠密（BGE-M3 向量）+ 稀疏（BM25，应用层实现、随进程缓存）+ 结构化（图谱 18 类模板）。稠密和稀疏用 RRF（k=60）融合，不做加权求和——两路分数量纲根本不一样，RRF 只看排名，省掉了调权重这件麻烦事。融合完按来源打标签，再进 prompt。")
h2("③ 多跳为什么要做、为什么只做 2 跳")
para("图谱侧走的是子图查询：2 跳，候选上限 5000 → 预筛 150 → 最终给 40 条，标签白名单限定，避免「一跳出去把整个图谱都拉进来」。**边界我主动说**：只做 2 跳。3 跳以上噪声涨得比信息快，做了反而更差。")
h2("④ 事实护栏有几层")
para("三层：生成前（面向闸门 + 相关依据闸门）、生成中（prompt 里只允许用给定事实，点名不许补科室 / 剂量）、生成后（数字带单位守卫 + 实体白名单剪句）。注意是**剪句而不是重写**——多一次 LLM 调用就多一次幻觉机会，还要多吃 3~5 秒。")
h2("⑤ PDF 解析用什么、为什么、局限在哪")
para("PyMuPDF 逐页取文本层，再按中文分隔符递归切。**为什么选它**：中文 PDF 里 pypdf 抽出来的文本顺序经常乱，PyMuPDF 的阅读顺序更稳，速度也快一个量级。**局限主动讲**：没有 OCR——扫描件（没有文本层）直接跳过，并在 manifest 里标 has_text=false，不搞「假装解析成功」。这是有意的产品边界：宁可少一篇，也不给一堆空内容。")

# ---------- 9 ----------
h1("九、DDD 深挖")
para("**限界上下文**：medical_qa（问答域）和 ops_console（运维后台域）。两边共享的契约（错误码、错误体）目前是事实上的 shared kernel，长期应该抽成独立模块——这点我没硬凑，是我知道的欠账。")
para("**聚合根是 Answer**：它是回答的唯一一致性边界，持有正文、状态（6 种）、可靠性（4 级）、提示、免责声明、证据集合。状态只能通过工厂方法变（success / insufficient / no_result / fallback），防止调用方漏设提示。说白了就是：不给你「手动 new 一个半成品 Answer」的机会。")
para("**领域事件：没用，我直说。**单进程、没有外部订阅方、也没有最终一致性需求，硬引入事件总线只会把「同步可读」的流程拆成「异步难查」。我们替代方案是显式的降级链——每一步失败都能收敛成一个确定状态。将来真要做消息队列异步入库，那才是引入领域事件的时候。")
para("**分层怎么保证不腐化**：靠 AST 分层守卫测试，扫描每个 import 的绝对 / 相对 / 别名三种写法，违规即红。这条比「约定」可靠——约定靠人记，测试靠 CI。")

# ---------- 10 ----------
h1("十、边界与异常（怎么处理 / 怎么降级）")
table(
    ["场景", "处理方式"],
    [
        ["加密 PDF", "打开失败就跳过这一篇，不中断整批；结果里明确给 skipped 计数，manifest 不写假数据"],
        ["损坏文件", "同上，异常被捕获成「跳过」，批次继续走"],
        ["扫描件（无文本层）", "判 has_text=false，不做 OCR，直接跳过并在清单里标记；边界是「不支持」，不是「试了没成」"],
        ["超大文件", "按页解析、分批处理：向量化 16 条一批、写入 128 条一批，没有硬性单文件上限；实际上限由内存和单 worker 的时长决定"],
        ["表格跨页", "按页切 + 80 字重叠缓解，不承诺还原表格结构——这是已知限制，写进文档"],
        ["手写体", "不支持（没有 OCR）"],
        ["入库中途失败", "先全量向量化 → 校验条数 → 再删 → 再插：向量化阶段失败零删除，库和 manifest 保持原状；删除后插入失败会记「已删除来源清单」并显性报错"],
        ["外部依赖故障", "降级链收敛：图谱挂了用文献，文献空就 no_result，LLM 挂了走模板回答，全挂返回 503"],
    ],
    [3.6, 12.8],
)

# ---------- 11 ----------
h1("十一、个人贡献边界")
bullets([
    "团队一共 5 个人，做了 5 个月；",
    "我负责后端，跟前端、测试、运维一起干；",
    "我**没有**负责的部分也主动讲清楚：图谱数据是甲方提供的，我没参与构建；模型也没做微调，用的是基座模型 + 检索约束。把边界划清楚，比说「全是我做的」可信。",
])

# ---------- 12 ----------
h1("十二、产品边界认知（这块是加分项，要主动讲）")
para("**能做的**：知识库里有明确事实的问题——症状、并发症、忌吃宜吃、药品、检查、科室，我们都能答，并且给出可追溯的来源；答不出就明确说「未收录」。")
para("**做不到的，我也不假装能做：**")
bullets([
    "不做诊断，不给个体化用药剂量；",
    "不支持扫描件、手写体（没有 OCR）；",
    "图谱是只读的，后台不提供图谱写操作——知识要扩充只能走文献入库；",
    "单机单 worker，不支持横向扩容；",
    "覆盖率受限于已入库的 25 篇文献和图谱现有节点：库里没有的病，答案就是「未收录」。",
])
para("**为什么主动讲**：把边界放到前面说，用户踩坑的概率低，售后成本也低。这是我的产品判断，不是技术妥协。")

# ---------- 13 ----------
h1("十三、一个「踩坑」的反思")
para("**我一开始把「严谨」理解错了**。v5 之前，prompt 要求模型每一段都声明「依据不足、请咨询医生」，结果 450~600 字的回答里，真正有用的信息被免责话术挤掉一半，用户直接反馈「答了等于没答」。")
para("**根因**：我把「合规」当成了「每句都要免责」。实际上免责声明在结尾出现一次就够了，而且应该由系统统一追加，不该交给模型自由发挥。")
para("**怎么改的**：健康边界收敛到 Answer.disclaimer，全局只出现一次，prompt 里禁止模型自己复述；同时允许模型在依据范围内做归纳、合并、排序、对比——这些不产生新事实，但可读性提升很明显。")
para("**结果**：回答字数回到 300~450 的有效区间，合规性没降——因为边界从「靠模型自觉」变成了「靠系统保证」。")
para("**这个教训我一直记着：能用架构保证的事，就别交给提示词。**")

# ---------- 14 ----------
h1("十四、甲方价值闭环")
bullets([
    "**效率**：员工从「翻一堆 PDF」变成「一次提问 + 依据面板回看原文」，分钟级到秒级；",
    "**口径统一**：同一个问题，所有人拿到的是同一份有出处的答案，少了很多「张医生说 A、李医生说 B」；",
    "**风险控制**：药名、剂量、科室这类高风险字段只能来自图谱和文献，答不出就说没有；",
    "**可运维**：后台能看依赖健康、能跑入库任务、能查错误流水、能审配置变更——系统从「能演示」变成「能交给运维」；",
    "**可追溯**：每条依据都带来源和页码，满足医疗资料可追溯的要求。",
])

# ---------- 页脚 ----------
footer_p = sec.footer.paragraphs[0]
footer_p.alignment = WD_ALIGN_PARAGRAPH.CENTER
_set_font(footer_p.add_run("大健康 · 项目说明与答辩要点　｜　数字口径以仓库实测为准"), "宋体", 8.5, color=GREY)

out = r"D:\大健康\项目说明与答辩要点.docx"
alt = r"D:\大健康\项目说明与答辩要点_口语优化版.docx"
try:
    doc.save(out)
except PermissionError:
    # 原文件正被 Word 占用（打开状态）时退化为另存
    doc.save(alt)
    print("locked, saved:", alt)
else:
    print("saved:", out)
