"""Render the agent's report data. No model-authored code, markup or filesystem paths."""

import math
import re
import unicodedata
from io import BytesIO
from pathlib import Path
from zipfile import ZipFile

from docx import Document
from docx.enum.section import WD_ORIENT
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Cm, Pt, RGBColor
from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from tools import sheets

NAVY = "143B52"
TEAL = "006D79"
RED = "C00000"
FONT = "Microsoft YaHei"


def excel(book, path):
    wb = Workbook()
    wb.remove(wb.active)
    for tab in book["sheets"]:
        ws = wb.create_sheet(tab["name"])
        ws.freeze_panes = "B2"
        widths = [12] * len(tab["columns"])
        for i, row in enumerate([tab["columns"], *tab["data"]], 1):
            for j, value in enumerate(row, 1):
                if isinstance(value, int) and abs(value) >= 10**15:
                    value = str(value)
                if isinstance(value, str) and len(value) > 32767:
                    raise ValueError(f"{tab['name']} 第 {i} 行超过 Excel 单元格长度")
                cell = ws.cell(i, j, value)
                if isinstance(value, str):
                    cell.data_type = "s"  # search terms and IDs must never become formulas
                if i == 1:
                    cell.fill = PatternFill("solid", fgColor=NAVY)
                    cell.font = Font(name=FONT, bold=True, color="FFFFFF")
                cell.alignment = Alignment(vertical="top", wrap_text=True)
                if i <= 100:
                    widths[j - 1] = min(56, max(widths[j - 1], len(str(value)) * 2 + 3))
        for j, width in enumerate(widths, 1):
            ws.column_dimensions[get_column_letter(j)].width = width
        ws.auto_filter.ref = ws.dimensions
    wb.save(path)


def required(value, field):
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field} 需要非空文本")
    return value


def plot(spec, tabs):
    from matplotlib.figure import Figure
    from matplotlib.font_manager import FontProperties
    from matplotlib.ticker import MaxNLocator

    tab = tabs.get(spec.get("sheet"))
    series = spec.get("series")
    if not tab or not isinstance(series, list) or not 1 <= len(series) <= 6:
        raise ValueError("图表必须引用已有工作表和 1–6 个数据列")
    cols = tab["columns"]
    if any(cols.count(k) != 1 for k in [spec.get("x"), *series]) or len(set(series)) != len(series):
        raise ValueError("图表引用的列名缺失或重复")
    kind = spec.get("kind", "line")
    if kind not in ("line", "bar") or not 1 <= len(tab["data"]) <= 120:
        raise ValueError("图表支持 line、bar 及 1–120 个分类")
    labels = [row[cols.index(spec["x"])] for row in tab["data"]]
    if any(x is None or not str(x).strip() for x in labels) or len(set(labels)) != len(labels):
        raise ValueError("图表横轴标签为空或重复")
    marker = spec.get("marker")
    if marker is not None and marker not in labels:
        raise ValueError("异常标记应与横轴的某个值一致")
    x = list(range(len(labels)))
    fig = Figure(figsize=(8.8, 3.2), dpi=170, layout="constrained")
    ax = fig.subplots()
    font = FontProperties(family=FONT, size=9)
    colors = ["#006F88", "#286CCD", "#B85618", "#8362AC", "#28875D", "#B9314A"]
    for i, name in enumerate(series):
        ys = [row[cols.index(name)] for row in tab["data"]]
        if not any(v is not None for v in ys) or any(
            v is not None and (type(v) not in (int, float) or not math.isfinite(v)) for v in ys
        ):
            raise ValueError(f"图表列 {name} 需为数字或 null，且至少有一个数值")
        ys = [math.nan if y is None else y for y in ys]
        if kind == "line":
            ax.plot(x, ys, color=colors[i], marker="o", markersize=3.8, linewidth=1.8, label=name)
        else:
            w = 0.78 / len(series)
            ax.bar([v + (i - (len(series) - 1) / 2) * w for v in x], ys, w, color=colors[i], label=name)
    if marker is not None:
        ax.axvline(labels.index(marker), color="#808D98", ls="--", lw=1, zorder=0)
    ticks = sorted(set(x[:: max(1, math.ceil(len(x) / 9))] + [x[-1]]))
    ax.set_xticks(
        ticks,
        [str(labels[n]) for n in ticks],
        fontproperties=font,
        rotation=30 if max(len(str(v)) for v in labels) > 7 else 0,
    )
    ax.set_ylabel(required(spec.get("unit"), "图表 unit"), fontproperties=font)
    ax.yaxis.set_major_locator(MaxNLocator(nbins=5))
    ax.tick_params(labelsize=9, colors="#395664", length=2)
    ax.set_axisbelow(True)
    ax.grid(axis="y", color="#D9E4EA", lw=0.7)
    ax.spines[:].set_visible(False)
    ax.legend(loc="lower center", bbox_to_anchor=(0.5, 1), frameon=False, prop=font, ncol=min(3, len(series)))
    png = BytesIO()
    fig.savefig(png, format="png")
    png.seek(0)
    return png


def text(p, value, size=10.5, color="233F52", bold=False):
    for i, part in enumerate(re.split(r"\[\[(.+?)\]\]", str(value), flags=re.DOTALL)):
        if part:
            run = p.add_run(part)
            run.font.name = FONT
            run._element.rPr.rFonts.set(qn("w:eastAsia"), FONT)
            run.font.size = Pt(size)
            run.font.bold = bold or bool(i % 2)
            run.font.color.rgb = RGBColor.from_string(RED if i % 2 else color)


def column_widths(tab, available):
    """Reserve room for short numeric cells and give wrap space to Chinese labels."""

    def measure(value):
        plain = str(value).replace("[[", "").replace("]]", "")
        return sum(2 if unicodedata.east_asian_width(c) in ("W", "F") else 1 for c in plain)

    widths = [
        max(8, min(28, max(measure(v) for v in column))) for column in zip(tab["columns"], *tab["data"][:100])
    ]
    total = sum(widths)
    minimum = Cm(1.4)
    extra = available - minimum * len(widths)
    return [minimum + round(extra * width / total) for width in widths]


def table(doc, tab):
    columns = tab["columns"]
    if len(columns) > 12:
        raise ValueError("Word 表格最多 12 列，请按共同标识拆为续表")
    page = doc.sections[-1]
    available = page.page_width - page.left_margin - page.right_margin
    grid = doc.add_table(rows=0, cols=len(columns))
    grid.autofit = False
    for col, width in zip(grid.columns, column_widths(tab, available)):
        col.width = width
    size = 8.5 if len(columns) > 10 else 9
    for i, values in enumerate([columns, *tab["data"]]):
        row = grid.add_row()
        props = row._tr.get_or_add_trPr()
        if i == 0:
            props.append(OxmlElement("w:tblHeader"))
        if max(len(str(v)) for v in values) < 240:
            props.append(OxmlElement("w:cantSplit"))
        for cell, value in zip(row.cells, values):
            sh = OxmlElement("w:shd")
            sh.set(qn("w:fill"), NAVY if not i else ("EFF5F8" if i % 2 else "F9FBFC"))
            cell._tc.get_or_add_tcPr().append(sh)
            p = cell.paragraphs[0]
            p.paragraph_format.space_before = p.paragraph_format.space_after = Pt(3)
            p.paragraph_format.keep_with_next = not i
            if isinstance(value, (int, float)):
                p.alignment = WD_ALIGN_PARAGRAPH.RIGHT
            text(p, "—" if value is None else value, size, "FFFFFF" if not i else NAVY, not i)
    doc.add_paragraph().paragraph_format.line_spacing = Pt(4)


def word(book, path):
    doc = Document()
    section = doc.sections[0]
    section.orientation = WD_ORIENT.LANDSCAPE
    section.page_width, section.page_height = Cm(29.7), Cm(21)
    section.left_margin = section.right_margin = Cm(1.5)
    section.top_margin = section.bottom_margin = Cm(1.7)
    section.header_distance = section.footer_distance = Cm(0.8)
    doc.styles["Normal"].paragraph_format.space_after = Pt(6)
    doc.styles["Normal"].paragraph_format.line_spacing = 1.2
    text(section.header.paragraphs[0], "亚马逊广告运营分析", 9, TEAL, True)
    footer = section.footer.paragraphs[0]
    footer.alignment = WD_ALIGN_PARAGRAPH.RIGHT
    field = OxmlElement("w:fldSimple")
    field.set(qn("w:instr"), "PAGE")
    footer._p.append(field)
    spec = book["document"]
    title = required(spec.get("title", book["title"]), "document.title")
    doc.core_properties.title = title
    text(doc.add_paragraph(style="Title"), title, 21, NAVY, True)
    if spec.get("subtitle"):
        text(doc.add_paragraph(), required(spec["subtitle"], "subtitle"), 10, TEAL)
    tabs = {tab["name"]: tab for tab in book["sheets"]}
    sections = spec.get("sections")
    if not isinstance(sections, list) or not sections:
        raise ValueError("document.sections 缺失")
    count = 0
    for s in sections:
        text(doc.add_heading(level=1), required(s.get("heading"), "heading"), 15, NAVY, True)
        blocks = s.get("blocks")
        if not isinstance(blocks, list) or not blocks:
            raise ValueError("每节至少需要一个 blocks 内容块")
        for b in blocks:
            if isinstance(b, str):
                text(doc.add_paragraph(), required(b, "段落"))
            elif not isinstance(b, dict) or len(b) != 1:
                raise ValueError("内容块须为文本或单个 table、chart、subheading")
            elif "subheading" in b:
                text(doc.add_heading(level=2), required(b["subheading"], "小标题"), 12, TEAL, True)
            elif "table" in b:
                tab = b["table"]
                if isinstance(tab, str):
                    if tab not in tabs:
                        raise ValueError("表格引用不存在")
                    tab = tabs[tab]
                else:
                    sheets.validate({"title": "表", "sheets": [dict(name="正文", **tab)]})
                table(doc, tab)
            elif "chart" in b:
                count += 1
                if count > 20:
                    raise ValueError("单文档最多 20 幅图")
                chart = b["chart"]
                image = doc.add_picture(plot(chart, tabs), width=Cm(21))
                image._inline.docPr.set("descr", required(chart.get("caption"), "图注"))
                doc.paragraphs[-1].alignment = WD_ALIGN_PARAGRAPH.CENTER
                doc.paragraphs[-1].paragraph_format.keep_with_next = True
                text(doc.add_paragraph(), f"图 {count}  {chart['caption']}", 9, TEAL)
            else:
                raise ValueError("未知的 Word 内容块")
    doc.save(path)
    return count


def render(book, folder):
    """Build locally before making any network calls."""
    from tempfile import TemporaryDirectory

    with TemporaryDirectory(dir=folder) as tmp:
        root = Path(tmp)
        excel(book, root / "report.xlsx")
        charts = word(book, root / "report.docx") if "document" in book else 0
        for path in root.iterdir():
            with ZipFile(path) as z:
                if z.testzip():
                    raise ValueError("生成文件校验失败")
        for path in root.iterdir():
            path.replace(folder / path.name)
        if "document" not in book:
            (folder / "report.docx").unlink(missing_ok=True)
        return charts
