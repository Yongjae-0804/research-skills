"""Read-only Crossref and arXiv tools, exposed by the official MCP Python SDK."""
import json
import re
import threading
import time
from typing import Annotated
from urllib.error import HTTPError
from urllib.parse import quote, urlencode
from urllib.request import Request, urlopen
from xml.etree import ElementTree

from mcp.server.fastmcp import FastMCP
from pydantic import Field

mcp = FastMCP("Research papers")
Rows = Annotated[int, Field(ge=1, le=25)]
Year = Annotated[int, Field(ge=1000, le=9999)]
CROSSREF = "https://api.crossref.org/works"
ARXIV = "https://export.arxiv.org/api/query"
ATOM = {"a": "http://www.w3.org/2005/Atom", "x": "http://arxiv.org/schemas/atom"}
arxiv_lock = threading.Lock()
last_arxiv_request = 0.0


def fetch(url):
    request = Request(url, headers={"User-Agent": "ResearchLabKo/1.0 (research metadata client)"})
    try:
        with urlopen(request, timeout=25) as response:
            return response.read()
    except HTTPError as exc:
        delay = exc.headers.get("Retry-After")
        hint = f" Retry-After: {delay}" if delay else ""
        raise ValueError(f"Source returned HTTP {exc.code}.{hint}") from exc


def clean(text):
    return " ".join((text or "").split())


def record(work):
    date = work.get("published", {}).get("date-parts", [[]])[0]
    authors = [clean(" ".join(filter(None, [a.get("given"), a.get("family")])) or a.get("name"))
               for a in work.get("author", [])]
    doi = work.get("DOI", "")
    return {"title": clean(next(iter(work.get("title", [])), "")), "authors": authors,
            "year": date[0] if date else None, "venue": next(iter(work.get("container-title", [])), None),
            "type": work.get("type"), "doi": doi, "url": f"https://doi.org/{doi}",
            "source": "Crossref"}


@mcp.tool()
def crossref_search(query: str, limit: Rows = 10, from_year: Year | None = None,
                    until_year: Year | None = None) -> list[dict]:
    """Find publications by keywords, title or author. Years are inclusive."""
    if not query.strip():
        raise ValueError("Enter a bibliographic search query.")
    if from_year and until_year and until_year < from_year:
        raise ValueError("until_year must be greater than or equal to from_year.")
    fields = {"query.bibliographic": query.strip(), "rows": limit}
    filters = []
    if from_year:
        filters.append(f"from-pub-date:{from_year}-01-01")
    if until_year:
        filters.append(f"until-pub-date:{until_year}-12-31")
    if filters:
        fields["filter"] = ",".join(filters)
    response = json.loads(fetch(CROSSREF + "?" + urlencode(fields)))
    return [record(w) for w in response["message"]["items"]]


@mcp.tool()
def doi_lookup(doi: str) -> dict:
    """Resolve a DOI or doi.org URL to publisher-deposited bibliographic metadata."""
    value = re.sub(r"^(?:https?://(?:dx\.)?doi\.org/|doi:\s*)", "", doi.strip(), flags=re.I)
    if not re.fullmatch(r"10\.\d{4,9}/\S+", value, flags=re.I):
        raise ValueError("Enter a DOI such as 10.1109/IROS.2012.6386109.")
    return record(json.loads(fetch(CROSSREF + "/" + quote(value, safe="")))["message"])


@mcp.tool()
def arxiv_search(expression: str, limit: Rows = 10) -> list[dict]:
    """Search arXiv using native syntax, e.g. cat:cs.RO AND ti:manipulation."""
    if not expression.strip():
        raise ValueError("Enter an arXiv search expression.")
    params = {"search_query": expression.strip(), "max_results": limit, "start": 0,
              "sortBy": "relevance", "sortOrder": "descending"}
    global last_arxiv_request
    with arxiv_lock:
        time.sleep(max(0, 3 - (time.monotonic() - last_arxiv_request)))
        try:
            feed = ElementTree.fromstring(fetch(ARXIV + "?" + urlencode(params)))
        finally:
            last_arxiv_request = time.monotonic()
    entries = []
    for entry in feed.findall("a:entry", ATOM):
        url = clean(entry.findtext("a:id", namespaces=ATOM)).replace("http://arxiv.org/", "https://arxiv.org/")
        if "arxiv.org/api/errors" in url:
            raise ValueError(clean(entry.findtext("a:summary", namespaces=ATOM)))
        entries.append({"title": clean(entry.findtext("a:title", namespaces=ATOM)),
                        "authors": [clean(a.text) for a in entry.findall("a:author/a:name", ATOM)],
                        "url": url, "published": entry.findtext("a:published", namespaces=ATOM),
                        "updated": entry.findtext("a:updated", namespaces=ATOM),
                        "doi": entry.findtext("x:doi", namespaces=ATOM),
                        "abstract": clean(entry.findtext("a:summary", namespaces=ATOM)),
                        "source": "arXiv"})
    return entries


if __name__ == "__main__":
    mcp.run()
