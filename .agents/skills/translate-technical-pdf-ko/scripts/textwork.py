"""Exchange paragraph translations without sending the layout plan to the model."""

import argparse
from bisect import bisect_right
from collections import Counter
from contextlib import contextmanager, nullcontext
import hashlib
import json
import os
from pathlib import Path
import re
import sys
import tempfile

from compose import TEXT
from pageplan import numbers

MARKER = re.compile(r"\{\{[A-Za-z0-9_-]+\}\}")


def read_plan(path):
    plan = json.loads(path.read_text(encoding="utf-8-sig"))
    if plan["schema"] != 1:
        raise ValueError("Expected a schema 1 page plan")
    return plan


def item_text(item, lines):
    if "source_text" in item:
        return item["source_text"]
    if item.get("inline") or not item["refs"]:
        return ""
    original = [lines[ref]["text"] for ref in item["refs"]]
    if item["kind"] == "listing":
        return "\n".join(original)
    return " ".join(line.strip() for line in original)


def markers(item):
    return sorted("{{" + marker + "}}" for marker in item.get("inline", {}))


def reading_position(page, item):
    x0, y0, x1, y1 = item["box"]
    bands = page["bands"]
    band = bisect_right([entry["end"] for entry in bands], (y0 + y1) / 2)
    lane = bisect_right(bands[band]["cuts"], (x0 + x1) / 2)
    return band, lane, y0, x0


def records(plan, page, skipped):
    for index, item in enumerate(page["items"], 1):
        kind = item["kind"]
        if kind not in TEXT:
            if kind != "keep":
                skipped[kind] += 1
            continue
        source = item_text(item, page["lines"])
        inline = markers(item)
        if not source.strip() or sorted(MARKER.findall(source)) != inline:
            skipped["needs source_text or inline markers"] += 1
            continue
        # Changing the original, grouping, or math anchors invalidates an old patch.
        key = [plan["sha256"], page["page"], index, kind, item["refs"], source, inline]
        fingerprint = hashlib.sha256(json.dumps(key).encode("utf-8")).hexdigest()[:16]
        item_id = f"{page['page']}.{index}.{fingerprint}"
        yield {"id": item_id, "kind": kind, "en": source}, item


def export(args):
    plan = read_plan(args.plan)
    by_page = {page["page"]: page for page in plan["pages"]}
    selected = numbers(args.pages, plan["page_count"]) if args.pages else sorted(by_page)
    missing = [number for number in selected if number not in by_page]
    if missing:
        raise ValueError(f"Pages absent from this plan: {', '.join(map(str, missing))}")
    if args.output is not None:
        if args.output.resolve() == args.plan.resolve():
            raise ValueError("The export must use a different file from the plan")
        destination = args.output.open("w", encoding="utf-8", newline="\n")
    else:
        sys.stdout.reconfigure(encoding="utf-8")
        destination = nullcontext(sys.stdout)
    with destination as handle:
        for number in selected:
            page = by_page[number]
            skipped = Counter()
            work = sorted(records(plan, page, skipped), key=lambda pair: reading_position(page, pair[1]))
            for record, item in work:
                if item.get("ko", "").strip():
                    if not args.include_translated:
                        continue
                    record["ko"] = item["ko"]
                print(json.dumps(record, ensure_ascii=False, separators=(",", ":")), file=handle)
            if skipped:
                summary = ", ".join(f"{count} {kind}" for kind, count in sorted(skipped.items()))
                print(f"Page {number}: handle separately ({summary})", file=sys.stderr)


@contextmanager
def lock_plan(path):
    # Keep the lock file beside the plan so concurrent merges use the same OS lock.
    with path.with_name(path.name + ".lock").open("a+b") as handle:
        if os.name == "nt":
            import msvcrt

            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_LOCK, 1)
        else:
            from fcntl import LOCK_EX, flock

            flock(handle, LOCK_EX)
        yield


def read_patch(path):
    seen = set()
    with path.open(encoding="utf-8-sig") as handle:
        for number, line in enumerate(handle, 1):
            if not line.strip():
                continue
            try:
                entry = json.loads(line)
                if not isinstance(entry, dict) or entry.keys() != {"id", "ko"}:
                    raise ValueError("Expected an object containing only id and ko")
                item_id, korean = entry["id"], entry["ko"]
                if not isinstance(item_id, str) or not isinstance(korean, str) or not korean.strip():
                    raise ValueError("Expected a string ID and nonempty Korean text")
                if item_id in seen:
                    raise ValueError(f"Duplicate item ID {item_id}")
            except ValueError as error:
                raise ValueError(f"Patch line {number}: {error}") from error
            seen.add(item_id)
            yield item_id, korean


def save_plan(plan, path):
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent,
                                         prefix=path.name + ".", delete=False) as handle:
            temporary = Path(handle.name)
            json.dump(plan, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
        os.replace(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def merge(args):
    path = args.plan.resolve()
    with lock_plan(path):
        plan = read_plan(path)
        items = {}
        for page in plan["pages"]:
            for record, item in records(plan, page, Counter()):
                items[record["id"]] = item
        changed = 0
        for item_id, korean in read_patch(args.patch):
            if item_id not in items:
                raise ValueError(f"Unknown or outdated item ID {item_id}; export the current plan")
            item = items[item_id]
            if sorted(MARKER.findall(korean)) != markers(item):
                raise ValueError(f"{item_id}: each inline marker must appear exactly once")
            current = item.get("ko", "")
            if korean != current:
                if current.strip() and not args.replace:
                    raise ValueError(f"{item_id}: translation already exists; use --replace for a correction")
                item["ko"] = korean
                changed += 1
        if changed:
            save_plan(plan, path)
    print(f"Updated {changed} text items")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    extract = sub.add_parser("export", help="Export compact source records as UTF-8 JSONL")
    extract.add_argument("plan", type=Path)
    extract.add_argument("--pages", help="One-based PDF page numbers, e.g. 1-3,5")
    extract.add_argument("--output", type=Path, help="Write to a file instead of standard output")
    extract.add_argument("--include-translated", action="store_true")
    extract.set_defaults(run=export)
    apply = sub.add_parser("merge", help="Merge a UTF-8 JSONL translation patch into the plan")
    apply.add_argument("plan", type=Path)
    apply.add_argument("patch", type=Path)
    apply.add_argument("--replace", action="store_true", help="Permit targeted translation corrections")
    apply.set_defaults(run=merge)
    args = parser.parse_args()
    try:
        args.run(args)
    except (OSError, ValueError, KeyError) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
