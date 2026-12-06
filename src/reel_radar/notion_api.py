"""Write notion_map rows to Notion with the official REST API (needs NOTION_TOKEN).

Setup (one time, by the owner): notion.so/my-integrations -> new internal integration -> copy token
to .env as NOTION_TOKEN -> in Notion open the "Reel Radar" page -> ... -> Connections -> add it.
Table ids are in .env (NOTION_DS_*), written when the tables were created.
"""
import os

from .notion_map import TYPES

API = "https://api.notion.com/v1"
KEEP_ON_UPDATE = {"Durum", "Kaynak reel"}  # owner-edited or relation columns are not overwritten
MERGE_TABLES = {"izleme", "araclar", "ortak"}  # one row per film/tool; ideas stay one per reel
VERSION = "2025-09-03"  # data-source era API version
TIMEOUT_S = 30
DS_ENV = {"arsiv": "NOTION_DS_ARSIV", "izleme": "NOTION_DS_IZLEME",
          "araclar": "NOTION_DS_ARACLAR", "fikirler": "NOTION_DS_FIKIRLER",
          "ortak": "NOTION_DS_ORTAK",  # optional: the shared list page; skipped until it exists
          "tarihler": "NOTION_DS_TARIHLER"}  # optional: dates not to miss
OPTIONAL_TABLES = {"ortak", "tarihler"}


class NotionError(RuntimeError):
    pass


def _rt(text: str) -> list[dict]:
    return [{"type": "text", "text": {"content": text[i:i + 1900]}} for i in range(0, len(text), 1900)] or []


def property_payload(table: str, props: dict) -> dict:
    """Neutral {column: value} -> Notion API property objects, using notion_map.TYPES."""
    types = TYPES[table]
    out = {}
    for name, value in props.items():
        t = types.get(name)
        if t is None:
            raise NotionError(f"unknown column {name!r} for table {table}")
        if t == "title":
            out[name] = {"title": _rt(str(value))}
        elif t == "text":
            out[name] = {"rich_text": _rt(str(value))}
        elif t == "select":
            out[name] = {"select": {"name": str(value)[:100].replace(",", " ")}}
        elif t == "multi_select":
            out[name] = {"multi_select": [{"name": str(v)[:100].replace(",", " ")} for v in value]}
        elif t == "number":
            out[name] = {"number": value}
        elif t == "url":
            out[name] = {"url": value}
        elif t == "date":
            out[name] = {"date": {"start": value}}
        elif t == "checkbox":
            out[name] = {"checkbox": bool(value)}
        elif t == "relation":
            out[name] = {"relation": [{"id": v} for v in value]}
    return out


def markdown_blocks(md: str) -> list[dict]:
    """Tiny markdown -> blocks: '## ' headings, '- ' bullets, '1. ' numbers, the rest paragraphs."""
    blocks = []
    for line in (md or "").splitlines():
        s = line.strip()
        if not s:
            continue
        if s.startswith("## "):
            blocks.append({"type": "heading_2", "heading_2": {"rich_text": _rt(s[3:])}})
        elif s.startswith("- "):
            blocks.append({"type": "bulleted_list_item", "bulleted_list_item": {"rich_text": _rt(s[2:].replace("**", ""))}})
        elif len(s) > 2 and s.split(".", 1)[0].isdigit() and s.split(".", 1)[1].startswith(" "):
            blocks.append({"type": "numbered_list_item", "numbered_list_item": {"rich_text": _rt(s.split(". ", 1)[1])}})
        else:
            blocks.append({"type": "paragraph", "paragraph": {"rich_text": _rt(s)}})
    return blocks[:100]  # API limit per request


class NotionClient:
    def __init__(self, token: str | None = None, http=None):
        self.token = token or os.getenv("NOTION_TOKEN")
        if not self.token:
            raise NotionError("NOTION_TOKEN is not set (see notion_api.py docstring)")
        if http is None:
            import httpx as http
        self.http = http

    def _headers(self):
        return {"Authorization": f"Bearer {self.token}", "Notion-Version": VERSION,
                "Content-Type": "application/json"}

    def _post(self, path: str, body: dict) -> dict:
        r = self.http.post(f"{API}{path}", headers=self._headers(), json=body, timeout=TIMEOUT_S)
        if r.status_code != 200:
            raise NotionError(f"Notion {path} HTTP {r.status_code}: {r.text[:300]}")
        return r.json()

    def _request(self, method: str, path: str, body: dict | None = None) -> dict:
        r = getattr(self.http, method)(f"{API}{path}", headers=self._headers(), timeout=TIMEOUT_S,
                                       **({"json": body} if body is not None else {}))
        if r.status_code != 200:
            raise NotionError(f"Notion {method.upper()} {path} HTTP {r.status_code}: {r.text[:300]}")
        return r.json()

    def replace_body(self, page_id: str, md: str) -> None:
        """Delete the page's blocks and write the new body (used when a reel/film is re-enriched)."""
        cursor = None
        while True:
            q = f"?page_size=100&start_cursor={cursor}" if cursor else "?page_size=100"
            res = self._request("get", f"/blocks/{page_id}/children{q}")
            for b in res.get("results", []):
                if b.get("type") != "child_database":   # never delete embedded tables
                    self._request("delete", f"/blocks/{b['id']}")
            if not res.get("has_more"):
                break
            cursor = res.get("next_cursor")
        blocks = markdown_blocks(md)
        if blocks:
            self._request("patch", f"/blocks/{page_id}/children", {"children": blocks})

    def update(self, table: str, page_id: str, row: dict) -> None:
        """Refresh our columns and body; keep what the owner edits (Durum, own score, watched...)."""
        props = {k: v for k, v in row["props"].items() if k not in KEEP_ON_UPDATE}
        self._request("patch", f"/pages/{page_id}", {"properties": property_payload(table, props)})
        self.replace_body(page_id, row.get("body", ""))

    def link_source(self, page_id: str, reel_page: str | None, audience: list[str] | None = None) -> None:
        """Add one more source reel (and its "Kime" names) to an existing row instead of a duplicate row."""
        page = self._request("get", f"/pages/{page_id}")
        props = page["properties"]
        patch = {}
        if reel_page and "Kaynak reel" in props:
            current = [r["id"] for r in props["Kaynak reel"].get("relation", [])]
            if reel_page.replace("-", "") not in {c.replace("-", "") for c in current}:
                patch["Kaynak reel"] = {"relation": [{"id": i} for i in current + [reel_page]]}
        if audience and "Kime" in props:
            have = [o["name"] for o in props["Kime"].get("multi_select", [])]
            names = list(dict.fromkeys(have + list(audience)))  # union: Deniz's film stays Buğra's too
            if names != have:
                patch["Kime"] = {"multi_select": [{"name": n} for n in names]}
        if patch:
            self._request("patch", f"/pages/{page_id}", {"properties": patch})

    def find_by_title_or_code(self, table: str, column: str, value: str) -> str | None:
        ds = os.environ[DS_ENV[table]]
        kind = "title" if TYPES[table][column] == "title" else "rich_text"
        res = self._post(f"/data_sources/{ds}/query",
                         {"filter": {"property": column, kind: {"equals": value}}, "page_size": 1})
        hits = res.get("results", [])
        return hits[0]["id"] if hits else None

    def dates_between(self, start, end) -> list[dict]:
        """Rows of the Tarihler table dated start..end: [{id, what, date, status}] (for reminders)."""
        ds, out, cursor = os.environ[DS_ENV["tarihler"]], [], None
        while True:
            body = {"filter": {"and": [{"property": "Tarih", "date": {"on_or_after": start.isoformat()}},
                                       {"property": "Tarih", "date": {"on_or_before": end.isoformat()}}]},
                    "page_size": 100, **({"start_cursor": cursor} if cursor else {})}
            res = self._post(f"/data_sources/{ds}/query", body)
            for pg in res.get("results", []):
                pr = pg.get("properties", {})
                out.append({"id": pg["id"],
                            "what": "".join(t.get("plain_text", "") for t in pr.get("Ad", {}).get("title", [])),
                            "date": ((pr.get("Tarih") or {}).get("date") or {}).get("start"),
                            "status": ((pr.get("Durum") or {}).get("select") or {}).get("name")})
            if not res.get("has_more"):
                return out
            cursor = res.get("next_cursor")

    def create(self, table: str, row: dict, relation_to: str | None = None) -> str:
        props = dict(row["props"])
        if relation_to and "Kaynak reel" in TYPES[table]:
            props["Kaynak reel"] = [relation_to]
        body = {"parent": {"type": "data_source_id", "data_source_id": os.environ[DS_ENV[table]]},
                "properties": property_payload(table, props),
                "children": markdown_blocks(row.get("body", ""))}
        return self._post("/pages", body)["id"]

    def write_reel(self, rows: dict, refresh: bool = False) -> str:
        """Create the archive page (skip if this reel code exists), then linked film/tool/idea pages."""
        code = rows["arsiv"]["props"]["Kod"]
        existing = self.find_by_title_or_code("arsiv", "Kod", code)
        if existing and not refresh:
            return existing
        if existing:
            self.update("arsiv", existing, rows["arsiv"])
            page = existing
        else:
            page = self.create("arsiv", rows["arsiv"])
        for table in ("izleme", "araclar", "fikirler", "ortak", "tarihler"):
            if table in OPTIONAL_TABLES and not os.environ.get(DS_ENV[table]):
                continue  # table not set up yet
            for row in rows.get(table, []):
                same = (self.find_by_title_or_code(table, "Ad", row["props"]["Ad"])
                        if (table in MERGE_TABLES or existing) and row["props"].get("Ad") else None)
                if same:
                    if refresh and table != "ortak":  # the shared list is edited by both people: never overwrite
                        self.update(table, same, {**row, "props": {k: v for k, v in row["props"].items()
                                                                     if k != "Kime"}})
                    # same repo/film from another reel -> one row, more sources and readers
                    self.link_source(same, None if table == "ortak" else page, row["props"].get("Kime"))
                else:
                    self.create(table, row, relation_to=None if table == "ortak" else page)
        return page
