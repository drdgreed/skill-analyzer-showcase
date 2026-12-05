"""A small, dependency-free .docx writer for made-up sample reports.

Why hand-written: the samples need tracked changes, comments (open and resolved), a Track Changes switch, hidden text, a header field,
footnotes and document properties, all placed exactly. Writing the package directly keeps every byte under control, so a rebuild
gives the same file, and the builder needs nothing beyond the Python standard library. Only the parts a Word reader needs are written.

Paragraph content is a string or a list of pieces:
    "plain text"
    ("b", text)  ("i", text)  ("hl", text)            bold, italic, yellow highlight
    ("ins", text[, author])  ("del", text[, author])  tracked insertion / deletion (author defaults to the doc's reviewer)
    ("hide", text)                                    hidden text (vanish)
    ("cs", id) ("ce", id)                             comment range start / end (the reference mark is added at "ce")
    ("fn", id)                                        footnote reference
"""
from __future__ import annotations

import hashlib
import io
import zipfile
from xml.sax.saxutils import escape as _esc

FIXED_TIME = (2026, 10, 14, 9, 30, 0)
NS = ('xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" '
      'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" '
      'xmlns:wp="http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing" '
      'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
      'xmlns:pic="http://schemas.openxmlformats.org/drawingml/2006/picture" '
      'xmlns:w14="http://schemas.microsoft.com/office/word/2010/wordml" '
      'xmlns:w15="http://schemas.microsoft.com/office/word/2012/wordml"')
DECL = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'


def esc(s: str) -> str:
    return _esc(s, {'"': "&quot;"})


def _t(text: str, tag: str = "w:t") -> str:
    return f'<{tag} xml:space="preserve">{esc(text)}</{tag}>'


def _png_size(png: bytes) -> tuple[int, int]:
    return int.from_bytes(png[16:20], "big"), int.from_bytes(png[20:24], "big")


class Doc:
    def __init__(self, *, title: str, author: str = "R. Okafor", reviewer: str = "A. Fontaine", created: str = "2026-10-14T09:30:00Z",
                 track_on: bool = False, header_text: str | None = "Example Research | Made-up sample", header_field: bool = False,
                 header_field_name: str = "rpt_assn_WordHeader", keywords: str = "", description: str = "", font: str = "Arial"):
        self.title_prop, self.author, self.reviewer, self.created = title, author, reviewer, created
        self.track_on, self.header_text, self.header_field, self.header_field_name = track_on, header_text, header_field, header_field_name
        self.keywords, self.description, self.font = keywords, description, font
        self.body: list[str] = []
        self.comments: list[dict] = []
        self.footnotes: list[str] = []
        self.media: list[tuple[str, bytes]] = []
        self._rev = 100
        self._doc_pr = 0
        self._para = 0

    # ---------------------------------------------------------------- run-level markup
    def _rev_attrs(self, author: str | None) -> str:
        self._rev += 1
        return f'w:id="{self._rev}" w:author="{esc(author or self.reviewer)}" w:date="{self.created}"'

    def runs(self, content) -> str:
        if isinstance(content, str):
            content = [content]
        out = []
        for piece in content:
            if isinstance(piece, str):
                out.append(f"<w:r>{_t(piece)}</w:r>")
                continue
            kind, *rest = piece
            if kind == "b":
                out.append(f"<w:r><w:rPr><w:b/></w:rPr>{_t(rest[0])}</w:r>")
            elif kind == "i":
                out.append(f"<w:r><w:rPr><w:i/></w:rPr>{_t(rest[0])}</w:r>")
            elif kind == "hl":
                out.append(f'<w:r><w:rPr><w:highlight w:val="yellow"/></w:rPr>{_t(rest[0])}</w:r>')
            elif kind == "hide":
                out.append(f"<w:r><w:rPr><w:vanish/></w:rPr>{_t(rest[0])}</w:r>")
            elif kind == "ins":
                out.append(f'<w:ins {self._rev_attrs(rest[1] if len(rest) > 1 else None)}><w:r>{_t(rest[0])}</w:r></w:ins>')
            elif kind == "del":
                out.append(f'<w:del {self._rev_attrs(rest[1] if len(rest) > 1 else None)}><w:r>{_t(rest[0], "w:delText")}</w:r></w:del>')
            elif kind == "cs":
                out.append(f'<w:commentRangeStart w:id="{rest[0]}"/>')
            elif kind == "ce":
                out.append(f'<w:commentRangeEnd w:id="{rest[0]}"/><w:r><w:rPr><w:rStyle w:val="CommentReference"/></w:rPr>'
                           f'<w:commentReference w:id="{rest[0]}"/></w:r>')
            elif kind == "fn":
                out.append(f'<w:r><w:rPr><w:rStyle w:val="FootnoteReference"/></w:rPr><w:footnoteReference w:id="{rest[0] + 1}"/></w:r>')
            else:
                raise ValueError(f"unknown piece {kind!r}")
        return "".join(out)

    # ---------------------------------------------------------------- blocks
    def _pid(self) -> str:
        self._para += 1
        return f"{0x10000000 + self._para * 0x111:08X}"

    def para(self, content="", style: str | None = None, align: str | None = None) -> None:
        ppr = ""
        if style or align:
            ppr = "<w:pPr>" + (f'<w:pStyle w:val="{style}"/>' if style else "") + (f'<w:jc w:val="{align}"/>' if align else "") + "</w:pPr>"
        self.body.append(f'<w:p w14:paraId="{self._pid()}">{ppr}{self.runs(content)}</w:p>')

    def title(self, content) -> None:
        self.para(content, "rptHEADINGLEVEL1")

    def heading(self, content, style: str = "rptHEADINGLEVEL3") -> None:
        self.para(content, style)

    def source(self, text: str) -> None:
        self.para(text, "SourceNote")

    def table(self, rows: list[list[str]], *, header_rows: int = 1, widths: list[int] | None = None, borders: bool = True,
              first_col_left: bool = True) -> None:
        ncol = max(len(r) for r in rows)
        widths = widths or [int(9360 / ncol)] * ncol
        b = ('<w:tblBorders>' + "".join(f'<w:{s} w:val="single" w:sz="4" w:space="0" w:color="808080"/>'
                                         for s in ("top", "left", "bottom", "right", "insideH", "insideV")) + "</w:tblBorders>") if borders else ""
        x = [f'<w:tbl><w:tblPr><w:tblW w:w="{sum(widths)}" w:type="dxa"/>{b}<w:tblLayout w:type="fixed"/></w:tblPr>'
             "<w:tblGrid>" + "".join(f'<w:gridCol w:w="{w}"/>' for w in widths) + "</w:tblGrid>"]
        for ri, row in enumerate(rows):
            hdr = ri < header_rows
            x.append("<w:tr>" + ("<w:trPr><w:tblHeader/></w:trPr>" if hdr else ""))
            for ci in range(ncol):
                cell = row[ci] if ci < len(row) else ""
                algn = "left" if (ci == 0 and first_col_left) or hdr else "right"
                shade = '<w:shd w:val="clear" w:color="auto" w:fill="E7ECF3"/>' if hdr else ""
                content = [("b", cell)] if (hdr and isinstance(cell, str)) else cell
                x.append(f'<w:tc><w:tcPr><w:tcW w:w="{widths[ci]}" w:type="dxa"/>{shade}</w:tcPr>'
                         f'<w:p w14:paraId="{self._pid()}"><w:pPr><w:pStyle w:val="TableText"/><w:jc w:val="{algn}"/></w:pPr>'
                         f'{self.runs(content)}</w:p></w:tc>')
            x.append("</w:tr>")
        x.append("</w:tbl>")
        self.body.append("".join(x))
        self.para("", "TableText")          # a paragraph after a table keeps Word happy

    def image(self, png: bytes, alt: str, width_in: float = 5.6, tracked: tuple[str, str] | None = None, name: str | None = None) -> None:
        """Insert a PNG. `tracked` = ("ins"|"del", author) wraps the picture in an unaccepted tracked change."""
        idx = len(self.media) + 1
        fname = name or f"image{idx}.png"
        self.media.append((fname, png))
        self._doc_pr += 1
        w, h = _png_size(png)
        cx = int(width_in * 914400)
        cy = int(cx * h / w)
        pr = self._doc_pr
        drawing = (f'<w:drawing><wp:inline distT="0" distB="0" distL="0" distR="0"><wp:extent cx="{cx}" cy="{cy}"/>'
                   f'<wp:docPr id="{pr}" name="Picture {pr}" descr="{esc(alt)}"/>'
                   '<wp:cNvGraphicFramePr><a:graphicFrameLocks noChangeAspect="1"/></wp:cNvGraphicFramePr>'
                   '<a:graphic><a:graphicData uri="http://schemas.openxmlformats.org/drawingml/2006/picture"><pic:pic>'
                   f'<pic:nvPicPr><pic:cNvPr id="{pr}" name="{fname}" descr="{esc(alt)}"/><pic:cNvPicPr/></pic:nvPicPr>'
                   f'<pic:blipFill><a:blip r:embed="rIdImg{idx}"/><a:stretch><a:fillRect/></a:stretch></pic:blipFill>'
                   f'<pic:spPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="{cx}" cy="{cy}"/></a:xfrm><a:prstGeom prst="rect"><a:avLst/></a:prstGeom></pic:spPr>'
                   '</pic:pic></a:graphicData></a:graphic></wp:inline></w:drawing>')
        run = f"<w:r>{drawing}</w:r>"
        if tracked:
            tag = "w:ins" if tracked[0] == "ins" else "w:del"
            run = f"<{tag} {self._rev_attrs(tracked[1])}>{run}</{tag}>"
        self.body.append(f'<w:p w14:paraId="{self._pid()}"><w:pPr><w:pStyle w:val="rptImage"/></w:pPr>{run}</w:p>')

    def comment(self, author: str, text: str, *, resolved: bool = False, initials: str | None = None) -> int:
        cid = len(self.comments)
        self.comments.append({"id": cid, "author": author, "text": text, "resolved": resolved,
                              "initials": initials or "".join(w[0] for w in author.split() if w[:1].isalpha())[:3],
                              "pid": f"{0x20000000 + cid * 0x1111:08X}"})
        return cid

    def footnote(self, text: str) -> int:
        self.footnotes.append(text)
        return len(self.footnotes)

    # ---------------------------------------------------------------- parts
    def _styles(self) -> str:
        f = self.font

        def para_style(sid, name, based="Normal", rpr="", ppr="", nxt="Normal"):
            return (f'<w:style w:type="paragraph" w:styleId="{sid}"><w:name w:val="{name}"/><w:basedOn w:val="{based}"/><w:next w:val="{nxt}"/>'
                    f'<w:qFormat/><w:pPr>{ppr}</w:pPr><w:rPr>{rpr}</w:rPr></w:style>')

        return (DECL + f'<w:styles {NS}><w:docDefaults><w:rPrDefault><w:rPr><w:rFonts w:ascii="{f}" w:hAnsi="{f}" w:cs="{f}"/><w:sz w:val="20"/>'
                '</w:rPr></w:rPrDefault><w:pPrDefault><w:pPr><w:spacing w:after="120" w:line="264" w:lineRule="auto"/></w:pPr></w:pPrDefault></w:docDefaults>'
                '<w:style w:type="paragraph" w:default="1" w:styleId="Normal"><w:name w:val="Normal"/><w:qFormat/></w:style>'
                + para_style("rptHEADINGLEVEL1", "rpt HEADING LEVEL 1", rpr='<w:b/><w:color w:val="1F3A5F"/><w:sz w:val="36"/>',
                             ppr='<w:keepNext/><w:spacing w:before="0" w:after="200"/><w:outlineLvl w:val="0"/>')
                + para_style("rptHEADINGLEVEL2", "rpt HEADING LEVEL 2", rpr='<w:b/><w:color w:val="1F3A5F"/><w:sz w:val="28"/>',
                             ppr='<w:keepNext/><w:spacing w:before="240" w:after="120"/><w:outlineLvl w:val="1"/>')
                + para_style("rptHEADINGLEVEL3", "rpt HEADING LEVEL 3", rpr='<w:b/><w:color w:val="1F3A5F"/><w:sz w:val="24"/>',
                             ppr='<w:keepNext/><w:spacing w:before="240" w:after="80"/><w:outlineLvl w:val="2"/>')
                + para_style("RptGreyHeader", "Rpt Grey Header", rpr='<w:b/><w:color w:val="595959"/><w:sz w:val="24"/>',
                             ppr='<w:keepNext/><w:spacing w:before="240" w:after="80"/>')
                + para_style("rptImage", "rpt Image", ppr='<w:keepNext/><w:jc w:val="center"/><w:spacing w:before="120" w:after="60"/>')
                + para_style("SourceNote", "Source Note", rpr='<w:i/><w:sz w:val="16"/><w:color w:val="595959"/>', ppr='<w:spacing w:after="160"/>')
                + para_style("TableText", "Table Text", rpr='<w:sz w:val="18"/>', ppr='<w:spacing w:before="20" w:after="20" w:line="240" w:lineRule="auto"/>')
                + para_style("CommentText", "annotation text", rpr='<w:sz w:val="20"/>')
                + para_style("FootnoteText", "footnote text", rpr='<w:sz w:val="16"/>', ppr='<w:spacing w:after="0"/>')
                + '<w:style w:type="character" w:styleId="CommentReference"><w:name w:val="annotation reference"/><w:rPr><w:sz w:val="16"/></w:rPr></w:style>'
                '<w:style w:type="character" w:styleId="FootnoteReference"><w:name w:val="footnote reference"/><w:rPr><w:vertAlign w:val="superscript"/></w:rPr></w:style>'
                '</w:styles>')

    def _settings(self) -> str:
        fn = ('<w:footnotePr><w:footnote w:id="0"/><w:footnote w:id="1"/></w:footnotePr>' if self.footnotes else "")
        return (DECL + f'<w:settings {NS}>' + ("<w:trackRevisions/>" if self.track_on else "") +
                '<w:defaultTabStop w:val="720"/><w:compat/>' + fn + "</w:settings>")

    def _header(self) -> str:
        if self.header_field:
            shown = self.header_text or ""
            res = f'<w:r>{_t(shown)}</w:r>' if shown else ""
            inner = ('<w:r><w:fldChar w:fldCharType="begin"/></w:r>'
                     f'<w:r><w:instrText xml:space="preserve"> DOCVARIABLE {self.header_field_name} </w:instrText></w:r>'
                     '<w:r><w:fldChar w:fldCharType="separate"/></w:r>' + res + '<w:r><w:fldChar w:fldCharType="end"/></w:r>')
        else:
            inner = f"<w:r>{_t(self.header_text or '')}</w:r>"
        return DECL + f'<w:hdr {NS}><w:p w14:paraId="30000001"><w:pPr><w:jc w:val="right"/></w:pPr>{inner}</w:p></w:hdr>'

    def _footer(self) -> str:
        return (DECL + f'<w:ftr {NS}><w:p w14:paraId="30000002"><w:pPr><w:jc w:val="center"/></w:pPr>'
                '<w:r><w:fldChar w:fldCharType="begin"/></w:r><w:r><w:instrText xml:space="preserve"> PAGE </w:instrText></w:r>'
                '<w:r><w:fldChar w:fldCharType="separate"/></w:r><w:r><w:t>1</w:t></w:r><w:r><w:fldChar w:fldCharType="end"/></w:r></w:p></w:ftr>')

    def _comments(self) -> tuple[str, str]:
        cx, ex = [], []
        for c in self.comments:
            cx.append(f'<w:comment w:id="{c["id"]}" w:author="{esc(c["author"])}" w:date="{self.created}" w:initials="{esc(c["initials"])}">'
                      f'<w:p w14:paraId="{c["pid"]}"><w:pPr><w:pStyle w:val="CommentText"/></w:pPr>'
                      f'<w:r><w:rPr><w:rStyle w:val="CommentReference"/></w:rPr><w:annotationRef/></w:r>{self.runs(c["text"])}</w:p></w:comment>')
            ex.append(f'<w15:commentEx w15:paraId="{c["pid"]}" w15:done="{1 if c["resolved"] else 0}"/>')
        return (DECL + f'<w:comments {NS}>' + "".join(cx) + "</w:comments>",
                DECL + f'<w15:commentsEx {NS}>' + "".join(ex) + "</w15:commentsEx>")

    def _footnotes(self) -> str:
        sep = ('<w:footnote w:type="separator" w:id="0"><w:p><w:r><w:separator/></w:r></w:p></w:footnote>'
               '<w:footnote w:type="continuationSeparator" w:id="1"><w:p><w:r><w:continuationSeparator/></w:r></w:p></w:footnote>')
        notes = "".join(f'<w:footnote w:id="{i + 1}"><w:p w14:paraId="4000000{i}"><w:pPr><w:pStyle w:val="FootnoteText"/></w:pPr>'
                        f'<w:r><w:rPr><w:rStyle w:val="FootnoteReference"/></w:rPr><w:footnoteRef/></w:r>{self.runs(" " + t)}</w:p></w:footnote>'
                        for i, t in enumerate(self.footnotes, 1))
        return DECL + f'<w:footnotes {NS}>' + sep + notes + "</w:footnotes>"

    def _document(self) -> str:
        sect = ('<w:sectPr><w:headerReference w:type="default" r:id="rIdHdr"/><w:footerReference w:type="default" r:id="rIdFtr"/>'
                '<w:pgSz w:w="12240" w:h="15840"/><w:pgMar w:top="1300" w:right="1440" w:bottom="1200" w:left="1440" w:header="600" w:footer="500" w:gutter="0"/></w:sectPr>')
        return DECL + f'<w:document {NS}><w:body>' + "".join(self.body) + sect + "</w:body></w:document>"

    def _core(self) -> str:
        kw = f"<cp:keywords>{esc(self.keywords)}</cp:keywords>" if self.keywords else ""
        ds = f"<dc:description>{esc(self.description)}</dc:description>" if self.description else ""
        return (DECL + '<cp:coreProperties xmlns:cp="http://schemas.openxmlformats.org/package/2006/metadata/core-properties" '
                'xmlns:dc="http://purl.org/dc/elements/1.1/" xmlns:dcterms="http://purl.org/dc/terms/" xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">'
                f'<dc:title>{esc(self.title_prop)}</dc:title><dc:creator>{esc(self.author)}</dc:creator>{kw}{ds}'
                f'<cp:lastModifiedBy>{esc(self.reviewer)}</cp:lastModifiedBy>'
                f'<dcterms:created xsi:type="dcterms:W3CDTF">{self.created}</dcterms:created>'
                f'<dcterms:modified xsi:type="dcterms:W3CDTF">{self.created}</dcterms:modified></cp:coreProperties>')

    def build(self) -> bytes:
        has_c, has_f = bool(self.comments), bool(self.footnotes)
        ct = (DECL + '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
              '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
              '<Default Extension="xml" ContentType="application/xml"/><Default Extension="png" ContentType="image/png"/>'
              '<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
              '<Override PartName="/word/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.styles+xml"/>'
              '<Override PartName="/word/settings.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.settings+xml"/>'
              '<Override PartName="/word/header1.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.header+xml"/>'
              '<Override PartName="/word/footer1.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.footer+xml"/>'
              + ('<Override PartName="/word/comments.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.comments+xml"/>'
                 '<Override PartName="/word/commentsExtended.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.commentsExtended+xml"/>' if has_c else "")
              + ('<Override PartName="/word/footnotes.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.footnotes+xml"/>' if has_f else "")
              + '<Override PartName="/docProps/core.xml" ContentType="application/vnd.openxmlformats-package.core-properties+xml"/>'
              '<Override PartName="/docProps/app.xml" ContentType="application/vnd.openxmlformats-officedocument.extended-properties+xml"/></Types>')
        root_rels = (DECL + '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                     '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/>'
                     '<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/package/2006/relationships/metadata/core-properties" Target="docProps/core.xml"/>'
                     '<Relationship Id="rId3" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/extended-properties" Target="docProps/app.xml"/></Relationships>')
        R = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
        rels = [("rIdSty", "styles", "styles.xml"), ("rIdSet", "settings", "settings.xml"), ("rIdHdr", "header", "header1.xml"), ("rIdFtr", "footer", "footer1.xml")]
        if has_c:
            rels += [("rIdCom", "comments", "comments.xml")]
        if has_f:
            rels += [("rIdFn", "footnotes", "footnotes.xml")]
        xml_rels = "".join(f'<Relationship Id="{i}" Type="{R}/{t}" Target="{g}"/>' for i, t, g in rels)
        xml_rels += "".join(f'<Relationship Id="rIdImg{n}" Type="{R}/image" Target="media/{fn}"/>' for n, (fn, _) in enumerate(self.media, 1))
        if has_c:
            xml_rels += '<Relationship Id="rIdComEx" Type="http://schemas.microsoft.com/office/2011/relationships/commentsExtended" Target="commentsExtended.xml"/>'
        doc_rels = DECL + '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">' + xml_rels + "</Relationships>"
        parts: list[tuple[str, bytes | str]] = [
            ("[Content_Types].xml", ct), ("_rels/.rels", root_rels), ("word/document.xml", self._document()),
            ("word/_rels/document.xml.rels", doc_rels), ("word/styles.xml", self._styles()), ("word/settings.xml", self._settings()),
            ("word/header1.xml", self._header()), ("word/footer1.xml", self._footer()),
            ("docProps/core.xml", self._core()),
            ("docProps/app.xml", DECL + '<Properties xmlns="http://schemas.openxmlformats.org/officeDocument/2006/extended-properties"><Application>Made-up sample builder</Application></Properties>'),
        ]
        if has_c:
            c, e = self._comments()
            parts += [("word/comments.xml", c), ("word/commentsExtended.xml", e)]
        if has_f:
            parts.append(("word/footnotes.xml", self._footnotes()))
        parts += [(f"word/media/{fn}", data) for fn, data in self.media]
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as z:
            for name, data in parts:
                zi = zipfile.ZipInfo(name, FIXED_TIME)
                zi.compress_type = zipfile.ZIP_DEFLATED
                zi.external_attr = 0o600 << 16
                z.writestr(zi, data.encode("utf-8") if isinstance(data, str) else data)
        return buf.getvalue()

    def save(self, path) -> str:
        data = self.build()
        with open(path, "wb") as f:
            f.write(data)
        return hashlib.sha256(data).hexdigest()
