"""Print selected PDF pages with physical page numbers for evidence tracking."""
import argparse

from pypdf import PdfReader


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("file")
    parser.add_argument("--first", type=int, default=1)
    parser.add_argument("--last", type=int)
    args = parser.parse_args()
    reader = PdfReader(args.file)
    last = len(reader.pages) if args.last is None else args.last
    if not 1 <= args.first <= last <= len(reader.pages):
        parser.error(f"choose pages between 1 and {len(reader.pages)}")
    for number in range(args.first, last + 1):
        text = (reader.pages[number - 1].extract_text() or "").strip()
        print(f"\n[PDF p. {number}]\n{text or '[텍스트 없음 · 페이지 이미지 확인 필요]'}")


if __name__ == "__main__":
    main()
