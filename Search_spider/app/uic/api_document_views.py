"""Render reviewed Markdown using a common parser for HTML and Word."""
from io import BytesIO
from urllib.parse import quote

from aiohttp import web

from .api_documents import FIELDS, latest
from .service import UICError


def _parser():
    from markdown_it import MarkdownIt
    # Documentation is inert. No raw HTML, embeds, external links or automatic URL fetching.
    return MarkdownIt("commonmark", {"html": False}).enable("table").disable(["link", "image", "autolink"])


def _inline(paragraph, token):
    bold = italic = False
    for item in token.children or ():
        if item.type.startswith("strong_"):
            bold = item.type == "strong_open"
        elif item.type.startswith("em_"):
            italic = item.type == "em_open"
        elif item.type in ("softbreak", "hardbreak"):
            paragraph.add_run().add_break()
        else:
            run = paragraph.add_run(item.content)
            if bold:
                run.bold = True
            if italic:
                run.italic = True
            if item.type == "code_inline":
                run.font.name = "Consolas"


def _word(row):
    from docx import Document
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn
    from docx.shared import Cm, Pt, RGBColor
    doc = Document()
    doc.core_properties.author = "ReconFlow"
    doc.core_properties.comments = ""
    doc.core_properties.title = row["title"]
    section = doc.sections[0]
    section.left_margin = section.right_margin = Cm(2)
    for name in ("Normal", "Title", "Heading 1", "Heading 2", "Heading 3"):
        style = doc.styles[name]
        style.font.name = "Calibri"
        style.element.get_or_add_rPr().rFonts.set(qn("w:eastAsia"), "Microsoft YaHei")
    doc.styles["Normal"].font.size = Pt(10.5)
    doc.add_heading(row["title"] + " API 调用说明", 0)
    doc.add_paragraph(f'{row["version_label"]}    更新于 {row["updated_at"][:10]}')
    tokens = _parser().parse(row["body"])
    table = None
    lists = []
    for idx, token in enumerate(tokens):
        kind = token.type
        if kind == "table_open":
            table = doc.add_table(rows=0, cols=0)
            table.style = "Table Grid"
        elif kind == "table_close":
            table = None
            doc.add_paragraph().paragraph_format.space_after = Pt(0)
        elif kind == "tr_open":
            tr = table.add_row()
            col = 0
            if tokens[idx+1].type == "th_open":
                tr._tr.get_or_add_trPr().append(OxmlElement("w:tblHeader"))
        elif kind in ("td_open", "th_open"):
            if col >= len(table.columns):
                table.add_column(Cm(3))
            cell = tr.cells[col]
            col += 1
            para = cell.paragraphs[0]
            if kind == "th_open":
                shade = OxmlElement("w:shd")
                shade.set(qn("w:fill"), "E7EFFB")
                cell._tc.get_or_add_tcPr().append(shade)
        elif kind in ("ordered_list_open", "bullet_list_open"):
            lists.append("List Number" if kind == "ordered_list_open" else "List Bullet")
        elif kind in ("ordered_list_close", "bullet_list_close"):
            lists.pop()
        elif kind == "heading_open":
            para = doc.add_heading(level=max(1, int(token.tag[1]) - 1))
        elif kind == "paragraph_open":
            para = doc.add_paragraph(style=lists[-1] if lists else None)
        elif kind == "inline":
            _inline(para, token)
        elif kind in ("code_block", "fence"):
            code = doc.add_paragraph()
            shade = OxmlElement("w:shd")
            shade.set(qn("w:fill"), "F2F6FA")
            code._p.get_or_add_pPr().append(shade)
            run = code.add_run(token.content.rstrip("\n"))
            run.font.name = "Consolas"
            run.font.size = Pt(9)
            run.font.color.rgb = RGBColor.from_string("153662")
    result = BytesIO()
    doc.save(result)
    return result.getvalue()


def _meta(row):
    return {field: row[field] for field in FIELDS}


def _response(repo, slug, fmt):
    headers = {"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"}
    if slug is None:
        data = {"documents": [_meta(row) for row in latest(repo)]}
    else:
        row = next(latest(repo, slug), None)
        if row is None or slug != row["slug"]:
            raise UICError(status=404, code="DOCUMENT_NOT_FOUND", message="文档未发布或已下架")
        if fmt is None:
            data = {**_meta(row), "html": _parser().render(row["body"])}
        else:
            if fmt not in ("md", "docx"):
                raise UICError(status=400, code="INVALID_FORMAT", message="仅支持 Markdown 和 Word")
            name = f'UIC_{slug}_{row["version_label"]}.{fmt}'
            display = quote(f'UIC_{row["title"]}_{row["version_label"]}.{fmt}', safe="")
            headers["Content-Disposition"] = f"attachment; filename=\"{name}\"; filename*=UTF-8''{display}"
            if fmt == "md":
                body = f'# {row["title"]} API 调用说明\n\n{row["version_label"]}　更新于 {row["updated_at"][:10]}\n\n{row["body"]}'
                return web.Response(text=body, content_type="text/markdown", headers=headers)
            return web.Response(body=_word(row), headers=headers,
                                content_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document")
    return web.json_response({"success": True, "data": data}, headers=headers)


def register_api_document_routes(app):
    from .api import uic_endpoint, _read_service_response

    @uic_endpoint
    async def handle(request):
        slug = request.match_info.get("slug")
        fmt = request.query.get("format", "md") if request.match_info.get("action") else None

        def read(repo, actor):
            if set(request.query) - ({"format"} if fmt is not None else set()):
                raise UICError(status=400, code="INVALID_PARAMETER", message="仅提供最新发布版本")
            return _response(repo, slug, fmt)

        return await _read_service_response(request, "uic_repository", read)

    root = "/api/uic/api-documents"
    app.router.add_get(root, handle)
    app.router.add_get(root + "/{slug}", handle)
    app.router.add_get(root + "/{slug}/{action:download}", handle)
