"""Font preparation and Korean line layout for the page-plan compositor."""
import functools
import re
import subprocess
from pathlib import Path

import fitz
from fontTools import subset
from fontTools.fontBuilder import FontBuilder
from fontTools.pens.cu2quPen import Cu2QuPen
from fontTools.pens.ttGlyphPen import TTGlyphPen
from fontTools.ttLib import TTFont

TOKEN = re.compile(r"\{\{[A-Za-z0-9_-]+\}\}|[ \t]+|[A-Za-z0-9]+(?:[_.’'/-][A-Za-z0-9]+)*|.", re.DOTALL)
CLOSING = set(".,!?:;)]}%°，。！？、”’〉》」』】")
OPENING = set("([{“‘〈《「『【")


def font_source(path, bold):
    if path:
        filename, sep, index = path.rpartition("#")
        return (filename, int(index)) if sep and index.isdigit() else (path, 0)
    style = "Bold" if bold else "Regular"
    value = subprocess.check_output(["fc-match", "-f", "%{file}\n%{index}",
                                     f"Noto Serif CJK KR:lang=ko:style={style}"], text=True)
    filename, index = value.splitlines()
    return filename, int(index or 0)


def make_font(path, bold, chars, output):
    file, index = font_source(path, bold)
    with TTFont(file, fontNumber=index) as src:
        if "glyf" in src:
            sub = subset.Subsetter()
            sub.populate(unicodes=chars)
            sub.subset(src)
            src.save(output)
        else:
            original = src.getGlyphSet()
            cmap = {u: g for u, g in src.getBestCmap().items() if u in chars}
            order = list(dict.fromkeys([".notdef", *cmap.values()]))
            em = src["head"].unitsPerEm
            font = FontBuilder(em, isTTF=True)
            font.setupGlyphOrder(order)
            font.setupCharacterMap(cmap)
            outlines = {}
            for glyph in order:
                pen = TTGlyphPen(None)
                original[glyph].draw(Cu2QuPen(pen, max_err=1, reverse_direction=True))
                outlines[glyph] = pen.glyph()
            font.setupGlyf(outlines)
            font.setupHorizontalMetrics({g: src["hmtx"][g] for g in order})
            hhea, os2 = src["hhea"], src["OS/2"]
            font.setupHorizontalHeader(ascent=hhea.ascent, descent=hhea.descent)
            face = "Korean PDF Bold" if bold else "Korean PDF Regular"
            font.setupNameTable({"familyName": face, "styleName": "Regular", "fullName": face,
                                 "psName": face.replace(" ", ""), "uniqueFontIdentifier": face})
            font.setupOS2(sTypoAscender=os2.sTypoAscender, sTypoDescender=os2.sTypoDescender,
                          sTypoLineGap=os2.sTypoLineGap, usWinAscent=os2.usWinAscent,
                          usWinDescent=os2.usWinDescent, usWeightClass=os2.usWeightClass)
            font.setupPost()
            font.save(output)
    return fitz.Font(fontfile=str(output))


def rgb(value):
    if not re.fullmatch(r"#[0-9a-fA-F]{6}", value):
        raise ValueError(f"Use a six-digit RGB color: {value}")
    return tuple(int(value[i:i + 2], 16) / 255 for i in (1, 3, 5))


class Typesetter:
    def __init__(self, plans, folder, regular, bold):
        contents = "원문 PDF 0123456789쪽 옮긴이 주 "
        for page in plans:
            for item in page["items"]:
                contents += " " + item.get("ko", "") + " " + item.get("translator_note", "")
                for row in item.get("rows", []):
                    contents += " " + " ".join(row)
        self.files = [Path(folder) / "regular.ttf", Path(folder) / "bold.ttf"]
        chars = set(map(ord, contents))
        self.fonts = [make_font(path, i, chars, self.files[i]) for i, path in enumerate((regular, bold))]

    @functools.lru_cache(maxsize=65536)
    def width(self, token, size, bold):
        font = self.fonts[bold]
        if any(not font.has_glyph(ord(c)) for c in token):
            raise ValueError(f"Font lacks a character in {token!r}; choose a font or preserve its original glyph")
        return font.text_length(token, fontsize=size)

    def paragraph(self, item, width):
        size = item["size"]
        if width < size or size <= 0:
            raise ValueError("Text box too narrow, or font size invalid")
        bold = bool(item.get("bold"))
        color = rgb(item.get("color", "#000000"))
        inline = {f"{{{{{k}}}}}": fitz.Rect(box) for k, box in item.get("inline", {}).items()}
        found = re.findall(r"\{\{[A-Za-z0-9_-]+\}\}", item["ko"])
        if sorted(found) != sorted(inline):
            raise ValueError("Each inline key must occur once in the translation")
        lead = float(item.get("leading", size * 1.5))
        if lead < size:
            raise ValueError("Leading is smaller than the type size")
        result = []
        y = 0
        for par_no, par in enumerate(item["ko"].split("\n")):
            line, used = [], 0
            indent = size if item.get("indent", item["kind"] == "body") and (par_no > 0 or not item.get("continued")) else 0
            def finish(last):
                nonlocal y, line, used, indent
                while line and line[-1][0].isspace():
                    used -= line.pop()[1]
                align = item.get("align", "justify" if item["kind"] == "body" else "left")
                spare = max(0, width - indent - used)
                x = indent + (spare if align == "right" else spare / 2 if align == "center" else 0)
                spaces = sum(t == " " for t, _ in line)
                justify = align == "justify" and not last
                gap = min(spare / spaces, size * 0.55) if justify and spaces else 0
                joins = [j for j in range(len(line) - 1) if any("가" <= c <= "힣" for c in (line[j][0][-1], line[j+1][0][0])) and not line[j][0].isspace() and not line[j+1][0].isspace()]
                track = max(0, spare - gap * spaces) / len(joins) if justify and joins else 0
                ascent = max([0.91 * size] + [inline[t].height * .8 for t, _ in line if t in inline])
                descent = max([0.24 * size] + [inline[t].height * .2 for t, _ in line if t in inline])
                line_h = max(lead, ascent + descent + .1 * size)
                baseline = y + (line_h - ascent - descent) / 2 + ascent
                buffer, start = "", x
                for j, (t, advance) in enumerate(line):
                    if not buffer:
                        start = x
                    if t in inline:
                        if buffer:
                            result.append(("text", start, baseline, buffer, size, bold, color))
                        buffer = ""
                        result.append(("math", x, baseline - inline[t].height * .8, inline[t]))
                    else:
                        buffer += t
                    delta = gap if t == " " else track if j in joins else 0
                    x += advance + delta
                    if delta > 0.00001 and buffer:
                        result.append(("text", start, baseline, buffer, size, bold, color))
                        buffer = ""
                if buffer:
                    result.append(("text", start, baseline, buffer, size, bold, color))
                y += line_h
                line, used, indent = [], 0, 0
            tokens = TOKEN.findall(par.strip())
            for token in tokens:
                t = " " if token.isspace() else token
                if not line and t == " ":
                    continue
                advance = inline[t].width if t in inline else self.width(t, size, bold)
                if used + advance + indent > width + 0.001:
                    if t == " ":
                        finish(False)
                        continue
                    carry = []
                    if line and (t in CLOSING or line[-1][0] in OPENING) and len(line) > 1 and not line[-1][0].isspace():
                        carry.append(line.pop())
                        used -= carry[0][1]
                    if line:
                        finish(False)
                    if carry:
                        line.extend(carry)
                        used += carry[0][1]
                if used + advance + indent > width + 0.001:
                    raise ValueError(f"Unbreakable token too wide: {t!r}; adjust the box or break the token explicitly")
                line.append((t, advance))
                used += advance
            if line:
                finish(True)
        return y, result

    def ink(self, page, x, y, ops, copy):
        for op in ops:
            tag, dx, dy, value, *style = op
            if tag == "math":
                copy(page, value, x + dx, y + dy)
            else:
                size, bold, color = style
                page.insert_text((x + dx, y + dy), value, fontsize=size, fontname="KRb" if bold else "KRr",
                                 fontfile=str(self.files[bold]), color=color)
