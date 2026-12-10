"""Typeset a reviewed page plan into a Korean PDF with one output page per source page."""
import argparse
import collections
import json
import math
import os
import tempfile
from pathlib import Path
from io import BytesIO

from PIL import Image, ImageChops, ImageFilter, ImageOps

import fitz

from pageplan import digest, inventory_page
from typeflow import Typesetter, rgb

TEXT = {"body", "title", "heading", "caption", "footnote", "listing", "label"}
TOL = .15


def read_plans(source, paths, src, excerpt):
    pages = {}
    hash_ = digest(source)
    for file in paths:
        data = json.loads(Path(file).read_text(encoding="utf-8"))
        if (data["schema"], data["sha256"], data["page_count"]) != (1, hash_, len(src)):
            raise ValueError(f"Source version mismatch for {file}")
        for page in data["pages"]:
            n = page["page"]
            if n in pages or not 1 <= n <= len(src):
                raise ValueError(f"Duplicate or invalid source page {n}")
            pages[n] = page
    if not pages or (not excerpt and len(pages) != len(src)):
        raise ValueError("The full source requires a plan for every page. Use --excerpt for an explicitly selected range.")
    return [pages[n] for n in sorted(pages)]


def in_box(small, large):
    return small.x0 >= large.x0-TOL and small.y0 >= large.y0-TOL and small.x1 <= large.x1+TOL and small.y1 <= large.y1+TOL


def entries(page, original):
    if original.rotation:
        raise ValueError("Rotated page: normalize a working copy with remove_rotation() before inventory, or use a custom layout")
    expected, _ = inventory_page(original)
    if page["lines"] != expected:
        raise ValueError("Source line inventory changed; regenerate it from the original and edit only the item assignments")
    if not page["lines"] and not page.get("verified_image_page"):
        raise ValueError("Visually check this textless page; transcribe any scanned text and set verified_image_page")
    bounds = original.rect
    layout = []
    y = 0
    for band in page["bands"]:
        bottom = float(band["end"])
        xs = [0., *map(float, band["cuts"]), bounds.width]
        if not (y < bottom <= bounds.height + TOL) or not all(b > a for a, b in zip(xs, xs[1:])):
            raise ValueError("Invalid band or column boundary")
        layout.append([(fitz.Rect(left, y, right, bottom), []) for left, right in zip(xs, xs[1:])])
        y = bottom
    if abs(y - bounds.height) > TOL:
        raise ValueError("Bands must cover the whole original page")
    refs = []
    for item in page["items"]:
        box = fitz.Rect(item["box"])
        if not all(math.isfinite(v) for v in box) or box.is_empty or not in_box(box, bounds):
            raise ValueError(f"Invalid source box {item['box']}")
        containers = [items for band in layout for lane, items in band if in_box(box, lane)]
        if len(containers) != 1:
            raise ValueError(f"Item crosses a column or band: {item['box']}; inspect the source layout")
        if item["kind"] not in TEXT | {"keep", "table"}:
            raise ValueError(f"Unresolved kind {item['kind']!r} at {item['box']}")
        if item["kind"] in TEXT and not item.get("ko", "").strip():
            raise ValueError(f"Missing translation at {item['box']}")
        if item["kind"] == "keep" and not item.get("reason", "").strip():
            raise ValueError("Give a retention reason for each keep item")
        if not item["refs"] and not item.get("manual", "").strip():
            raise ValueError("Record why an item has no extractable source line IDs in 'manual'")
        for key in item["refs"]:
            if key not in expected:
                raise ValueError(f"Unknown source line {key}")
            line = fitz.Rect(expected[key]["box"])
            center = (line.tl + line.br) / 2
            if center not in box + (-2,-2,2,2) and not item.get("geometry_note", "").strip():
                raise ValueError(f"Source line {key} belongs to a different area; check its box and column")
        refs.extend(item["refs"])
        for inline in item.get("inline", {}).values():
            if fitz.Rect(inline).is_empty or not in_box(fitz.Rect(inline), box):
                raise ValueError("Inline equation crop must be inside its translated source paragraph")
        containers[0].append((box, item))
    if collections.Counter(refs) != collections.Counter(page["lines"].keys()):
        raise ValueError("Source line IDs are missing, duplicated, or unknown; reconcile the ledger")
    for band in layout:
        for lane, seq in band:
            seq.sort(key=lambda pair: (pair[0].y0, pair[0].x0))
            bottom = lane.y0
            for box, _ in seq:
                if box.y0 < bottom-TOL:
                    raise ValueError(f"Overlapping item boxes at y={box.y0}; regroup into rows or independent columns")
                bottom = box.y1
    return layout


def render_image(page, scale):
    pix = page.get_pixmap(matrix=fitz.Matrix(scale, scale), colorspace=fitz.csRGB, alpha=False)
    return Image.frombytes("RGB", (pix.width, pix.height), pix.samples)


class SourceArt:
    def __init__(self, page, dpi, mode):
        self.page = page
        self.scale = dpi / 72
        self.pix = None
        self.vector = None
        self.risk = None
        self.try_vector = mode == "auto"

    def pixels(self):
        if self.pix is None:
            self.pix = render_image(self.page, self.scale)
        return self.pix

    def prepare_vector(self):
        self.try_vector = False
        try:
            svg = self.page.get_svg_image(text_as_path=True).encode()
            with fitz.open("svg", svg) as converted:
                doc = fitz.open("pdf", converted.convert_to_pdf())
            if doc[0].rect != self.page.rect or doc[0].get_text().strip():
                doc.close()
                return
            original = render_image(self.page, 2)
            candidate = render_image(doc[0], 2)
            # Detect even small missing strokes; allow a one-pixel change in antialiasing.
            ink_a, ink_b = [ImageOps.invert(im.convert("L")) for im in (original, candidate)]
            missing = ImageChops.subtract(ink_a, ink_b.filter(ImageFilter.MaxFilter(3)))
            extra = ImageChops.subtract(ink_b, ink_a.filter(ImageFilter.MaxFilter(3)))
            channels = ImageChops.difference(original, candidate).split()
            color = ImageChops.lighter(ImageChops.lighter(channels[0], channels[1]), channels[2])
            structural = ImageChops.lighter(missing, extra).point(lambda v: 255 if v > 85 else 0)
            self.risk = ImageChops.lighter(structural, color.point(lambda v: 255 if v > 155 else 0))
            self.vector = doc
        except (RuntimeError, ValueError, OSError, MemoryError):
            # Unsupported transparencies, blends, or a failed converter use the source rendering.
            self.vector = None

    def __call__(self, page, clip, x, y):
        if clip.width < .08 or clip.height < .08:
            return
        grid = tuple(round(v * self.scale) for v in clip)
        if grid[2] <= grid[0] or grid[3] <= grid[1]:
            return
        image = self.pixels().crop(grid)
        ink = ImageChops.difference(image, Image.new("RGB", image.size, "white")).getbbox()
        if not ink:
            return
        l, t, r, b = ink
        ink = (max(0, l-1), max(0, t-1), min(image.width, r+1), min(image.height, b+1))
        sx, sy = clip.width / image.width, clip.height / image.height
        area = fitz.Rect(x+ink[0]*sx, y+ink[1]*sy, x+ink[2]*sx, y+ink[3]*sy)
        source = area + (clip.x0-x, clip.y0-y, clip.x0-x, clip.y0-y)
        if self.try_vector:
            self.prepare_vector()
        mask_box = (math.floor(2*source.x0), math.floor(2*source.y0),
                    math.ceil(2*source.x1), math.ceil(2*source.y1))
        if self.vector is not None and self.risk.crop(mask_box).getbbox() is None:
            page.show_pdf_page(area, self.vector, 0, clip=source, keep_proportion=False)
        else:
            blob = BytesIO()
            image.crop(ink).save(blob, format="PNG")
            page.insert_image(area, stream=blob.getvalue(), keep_proportion=False)

def rule_indices(setting, count):
    if isinstance(setting, bool):
        return list(range(count)) if setting else []
    if not isinstance(setting, list) or any(type(i) is not int or not 0 <= i < count for i in setting):
        raise ValueError("Table rules must be true, false, or a list of valid boundary indices")
    return sorted(set(setting))


def table(item, box, types):
    rows = item.get("rows", [])
    fractions = item.get("fractions", [])
    if not rows or not fractions or any(f <= 0 for f in fractions) or abs(sum(fractions)-1) > .001:
        raise ValueError("Table needs translated rows and positive fractions summing to one")
    widths = [box.width * f for f in fractions]
    minima = item.get("row_heights", [0.] * len(rows))
    if len(minima) != len(rows) or any(not math.isfinite(n) or n < 0 for n in minima):
        raise ValueError("Table row_heights must give one nonnegative height per row")
    alignments = item.get("alignments", ["left"] * len(widths))
    if len(alignments) != len(widths) or any(a not in {"left","center","right"} for a in alignments):
        raise ValueError("Provide one left, center, or right alignment for each table column")
    vertical = item.get("vertical_align", "middle" if "row_heights" in item else "top")
    if vertical not in {"top","middle","bottom"}:
        raise ValueError("Table vertical_align must be top, middle, or bottom")
    pad_x = float(item.get("padding_x", item.get("padding", 3)))
    pad_y = float(item.get("padding_y", item.get("padding", 3)))
    if min(pad_x, pad_y) < 0:
        raise ValueError("Table cell padding cannot be negative")
    cells, edges, y = [], [0.], 0.
    for n, row in enumerate(rows):
        if len(row) != len(widths):
            raise ValueError("Wrong number of table cells; align entries with their original headers")
        x, measured = 0., []
        for w, content, alignment in zip(widths, row, alignments):
            style = {"kind": "label", "size": item["size"], "bold": n < item.get("header_rows", 1), "ko": content,
                     "color": item.get("color", "#000000"), "align": alignment}
            h, ink = types.paragraph(style, w - 2*pad_x)
            measured.append((x+pad_x, h, ink))
            x += w
        row_height = max(minima[n], max([item["size"]] + [h for _, h, _ in measured]) + 2*pad_y)
        for x, h, ink in measured:
            room = max(0., row_height - 2*pad_y - h)
            offset = room if vertical == "bottom" else room / 2 if vertical == "middle" else 0.
            cells.append((x, y+pad_y+offset, ink))
        y += row_height
        edges.append(y)
    return y, (cells, edges, widths)


def content(box, item, types):
    kind = item["kind"]
    if kind == "table":
        h, drawing = table(item, box, types)
        return max(h, box.height), ("table", drawing)
    if kind == "keep":
        if not item.get("ko"):
            return box.height, ("copy", [])
        note = {**item, "kind": "caption", "size": item.get("size", 9), "indent": False}
        h, ink = types.paragraph(note, box.width)
        return box.height + 2 + h, ("note", ink)
    h, ink = types.paragraph(item, box.width)
    return max(h, box.height), ("text", ink)


def compose_page(doc, original, page, types, dpi, mode):
    layout = entries(page, original)
    art = SourceArt(original, dpi, mode)
    tasks, start = [], 0.
    for band in layout:
        ends = []
        for lane, seq in band:
            prev, top = lane.y0, start
            def copy_area(x0, y0, x1, y1, dest):
                if x1>x0 and y1>y0:
                    tasks.append(("copy", fitz.Rect(x0,y0,x1,y1), x0, dest))
            for box, item in seq:
                copy_area(lane.x0, prev, lane.x1, box.y0, top)
                top += max(0., box.y0-prev)
                h, (kind, ink) = content(box, item, types)
                if kind in {"copy", "note"}:
                    copy_area(lane.x0, box.y0, lane.x1, box.y1, top)
                else:
                    copy_area(lane.x0, box.y0, box.x0, box.y1, top)
                    copy_area(box.x1, box.y0, lane.x1, box.y1, top)
                    if item.get("background"):
                        tasks.append(("background", fitz.Rect(box.x0,top,box.x1,top+h), rgb(item["background"])))
                if kind in {"text", "note"}:
                    tasks.append(("ink", box.x0, top + (box.height + 2 if kind == "note" else 0), ink))
                if kind == "table":
                    cells, edges, widths = ink
                    for dx, dy, ops in cells:
                        tasks.append(("ink", box.x0+dx, top+dy, ops))
                    line_width = item.get("line_width", .45)
                    line_color = rgb(item.get("line_color", "#333333"))
                    for index in rule_indices(item.get("horizontal_rules", True), len(edges)):
                        dy = edges[index]
                        tasks.append(("rule", (box.x0,top+dy), (box.x1,top+dy), line_width, line_color))
                    xs = [box.x0]
                    for w in widths:
                        xs.append(xs[-1]+w)
                    for index in rule_indices(item.get("vertical_rules", False), len(xs)):
                        x = xs[index]
                        tasks.append(("rule", (x,top), (x,top+edges[-1]), line_width, line_color))
                if item.get("translator_note"):
                    size = max(6, min(9, item.get("size", 10)*.87))
                    style = {"kind":"footnote", "ko":"옮긴이 주  " + item["translator_note"],
                             "size":size, "color":"#384653"}
                    nh, ops = types.paragraph(style, box.width-7)
                    tasks.append(("rule", (box.x0,top+h+3), (box.x0,top+h+3+nh), .7, (.52,.56,.6)))
                    tasks.append(("ink", box.x0+6, top+h+3, ops))
                    h += nh+6
                top += h
                prev = box.y1
            copy_area(lane.x0, prev, lane.x1, lane.y1, top)
            ends.append(top + max(0., lane.y1-prev))
        start = max(ends)
    marker = {"kind":"label", "size":8, "ko":f"원문 PDF {page['page']}쪽", "align":"right", "color":"#515151"}
    h, ink = types.paragraph(marker, original.rect.width-24)
    footer_gap = h + 6
    bottom_clear = min(lane.y1 - (seq[-1][0].y1 if seq else lane.y0) for lane, seq in layout[-1]) >= footer_gap
    if bottom_clear:
        foot = fitz.Rect(0, original.rect.height-footer_gap, original.rect.width, original.rect.height)
        strip = original.get_pixmap(matrix=fitz.Matrix(2, 2), clip=foot, alpha=False, colorspace=fitz.csGRAY)
        bottom_clear = strip.samples.count(255) == len(strip.samples)
    height = start if bottom_clear else start + footer_gap
    out = doc.new_page(width=original.rect.width, height=height)
    for kind, *args in tasks:
        if kind == "copy":
            art(out, *args)
        elif kind == "ink":
            types.ink(out, *args, art)
        elif kind == "background":
            out.draw_rect(args[0], color=None, fill=args[1])
        elif kind == "rule":
            out.draw_line(args[0], args[1], width=args[2], color=args[3])
    types.ink(out, 12, height-h-3, ink, art)
    out.clean_contents(sanitize=False)


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("source")
    ap.add_argument("output")
    ap.add_argument("plans", nargs="+")
    ap.add_argument("--excerpt", action="store_true")
    ap.add_argument("--dpi", type=int, default=320, help="Resolution of source art and original equation clips")
    ap.add_argument("--art", choices=["auto", "raster"], default="auto", help="Auto preserves visually matched vector clips; raster always uses the original rendering")
    ap.add_argument("--font", help="Korean font file; append #index for collections")
    ap.add_argument("--bold-font")
    args = ap.parse_args()
    if args.dpi < 150:
        ap.error("Use at least 150 dpi for preserved visual material")
    dest = Path(args.output)
    if dest.resolve() == Path(args.source).resolve():
        ap.error("The output must differ from the original")
    with fitz.open(args.source) as src, fitz.open() as out, tempfile.TemporaryDirectory(dir=str(dest.parent)) as tmp:
        pages = read_plans(args.source, args.plans, src, args.excerpt)
        types = Typesetter(pages, tmp, args.font, args.bold_font)
        positions = {}
        for index, page in enumerate(pages, 1):
            n = page["page"]
            try:
                compose_page(out, src[n-1], page, types, args.dpi, args.art)
            except (ValueError, KeyError, RuntimeError) as e:
                raise ValueError(f"Source PDF page {n}: {e}") from e
            positions[n] = index
        # Only include internal destinations from the delivered page set, retaining a valid hierarchy.
        toc = []
        prev = 0
        for level, title, original in src.get_toc():
            if original in positions:
                level = min(prev+1, level)
                toc.append([level, title, positions[original]])
                prev = level
        if toc:
            out.set_toc(toc)
        out.save(Path(tmp) / "finished.pdf", garbage=4, deflate=True)
        os.replace(Path(tmp) / "finished.pdf", dest)
    print(f"{len(pages)} pages: {dest}")


if __name__ == "__main__":
    main()
