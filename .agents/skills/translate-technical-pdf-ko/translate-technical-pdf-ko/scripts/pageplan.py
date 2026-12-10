"""Inventory and proof academic PDFs. All page numbers on the command line are one-based."""
import argparse
import hashlib
import json
import re
from pathlib import Path

import fitz


def digest(path):
    with open(path, "rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest() if hasattr(hashlib, "file_digest") else stream_digest(stream)


def stream_digest(stream):
    hash_ = hashlib.sha256()
    for chunk in iter(lambda: stream.read(1024 * 1024), b""):
        hash_.update(chunk)
    return hash_.hexdigest()


def numbers(spec, count):
    if spec is None:
        return list(range(1, count + 1))
    result = []
    for token in spec.split(","):
        if not re.fullmatch(r"[1-9]\d*(?:-[1-9]\d*)?", token):
            raise ValueError(f"Invalid page range {token!r}")
        a, *b = map(int, token.split("-"))
        end = b[0] if b else a
        if not a <= end <= count:
            raise ValueError(f"Page range outside document: {token}")
        result.extend(range(a, end + 1))
    if len(set(result)) != len(result) or result != sorted(result):
        raise ValueError("List unique source pages in ascending order")
    return result


def coords(box):
    return [round(v, 2) for v in box]


def inventory_page(page):
    lines, items = {}, []
    blocks = page.get_text("dict", flags=fitz.TEXTFLAGS_DICT & ~fitz.TEXT_PRESERVE_IMAGES)["blocks"]
    for bi, block in enumerate(blocks, 1):
        if block["type"] != 0:
            continue
        refs, spans = [], []
        for li, line in enumerate(block["lines"], 1):
            content = "".join(s["text"] for s in line["spans"])
            if not content.strip():
                continue
            key = f"{bi}.{li}"
            refs.append(key)
            spans.extend(s for s in line["spans"] if s["text"].strip())
            lines[key] = {"text": content, "box": coords(line["bbox"])}
        if not refs:
            continue
        main = max(spans, key=lambda s: len(s["text"].strip()))
        rect = fitz.Rect(lines[refs[0]]["box"])
        for key in refs[1:]:
            rect |= fitz.Rect(lines[key]["box"])
        items.append({"kind": "pending", "box": coords(rect), "refs": refs,
                      "size": round(main["size"], 2), "bold": bool(main["flags"] & 16),
                      "color": f"#{main['color']:06x}", "ko": ""})
    return lines, items


def inventory(args):
    if Path(args.source).resolve() == Path(args.output).resolve():
        raise ValueError("The plan must use a different file from the source")
    with fitz.open(args.source) as src:
        result = {"schema": 1, "sha256": digest(args.source), "page_count": len(src), "pages": []}
        for ordinal in numbers(args.pages, len(src)):
            page = src[ordinal - 1]
            lines, items = inventory_page(page)
            result["pages"].append({"page": ordinal, "label": page.get_label(), "width": page.rect.width,
                                    "height": page.rect.height, "rotation": page.rotation, "lines": lines,
                                    "bands": [{"end": page.rect.height, "cuts": []}], "items": items})
        Path(args.output).write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")


def proof(args):
    from PIL import Image, ImageDraw

    folder = Path(args.folder)
    folder.mkdir(parents=True, exist_ok=True)
    issues = []
    sheets = []
    with fitz.open(args.source) as src, fitz.open(args.translation) as ko:
        pages = numbers(args.pages, len(src))
        if len(ko) != len(pages):
            issues.append(f"Page count: expected {len(pages)}, found {len(ko)}")
        for i, (source, output) in enumerate(zip(pages, ko)):
            first = src[source - 1]
            marker = f"원문 PDF {source}쪽"
            txt = output.get_text()
            if abs(first.rect.width - output.rect.width) > 0.2:
                issues.append(f"{source}: changed width")
            if output.rect.height + 0.2 < first.rect.height:
                issues.append(f"{source}: reduced height")
            if marker.replace(" ", "") not in re.sub(r"\s+", "", txt):
                issues.append(f"{source}: check source-page marker or text extraction")
            if re.search(r"[\uFFFD]|\{\{[^{}]+\}\}|\bTODO\b", txt):
                issues.append(f"{source}: possible unrendered character or placeholder")
            for label, page in (("source", first), ("ko", output)):
                pix = page.get_pixmap(dpi=args.dpi, colorspace=fitz.csRGB, alpha=False)
                file = folder / f"{source:04d}-{label}.png"
                pix.save(file)
                im = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
                im.thumbnail((220, 300))
                if label == "source":
                    tile = Image.new("RGB", (460, 328), "#eeeeee")
                    ImageDraw.Draw(tile).text((5, 4), f"PDF {source}  |  source / KO", fill="black")
                tile.paste(im, (4 if label == "source" else 234, 24))
            sheets.append(tile)
            if len(sheets) == 6 or i + 1 == min(len(ko), len(pages)):
                sheet = Image.new("RGB", (920, 328 * ((len(sheets) + 1) // 2)), "white")
                for j, tile in enumerate(sheets):
                    sheet.paste(tile, (460 * (j % 2), 328 * (j // 2)))
                sheet.save(folder / f"sheet-ending-{source:04d}.jpg", quality=90)
                sheets.clear()
        report = {"source_pages": len(src), "expected_translation_pages": len(pages),
                  "translation_pages": len(ko), "rendered_pairs": min(len(pages), len(ko)),
                  "dpi": args.dpi, "issues": issues}
    (folder / "proof.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False))
    return bool(issues)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="cmd", required=True)
    inv = sub.add_parser("prepare")
    inv.add_argument("source")
    inv.add_argument("output")
    inv.add_argument("--pages", help="e.g. 1-3,5")
    inv.set_defaults(run=inventory)
    qa = sub.add_parser("proof")
    qa.add_argument("source")
    qa.add_argument("translation")
    qa.add_argument("folder")
    qa.add_argument("--pages", help="Original ordinals when proofing a requested excerpt")
    qa.add_argument("--dpi", type=int, default=144)
    qa.set_defaults(run=proof)
    args = parser.parse_args()
    if hasattr(args, "dpi") and args.dpi < 72:
        parser.error("Use a proof resolution of at least 72 dpi")
    raise SystemExit(1 if args.run(args) else 0)


if __name__ == "__main__":
    main()
