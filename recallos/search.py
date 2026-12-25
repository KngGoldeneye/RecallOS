"""Hybrid search: time range + keywords + meaning, merged by rank."""

import re
from dataclasses import dataclass
from datetime import datetime

from . import timeparse
from .ollama import Ollama, OllamaError

STOPWORDS = set("""
a about all am an and any are as at be been before but by can could did do does find for from had
has have how i in into is it its look looked looking me my of on or read remember remind saw see
seen show some something that the their them then there these they thing this those to was watched
we were what when where which who why will with would you your doing done working went
""".split())


@dataclass
class Hit:
    id: int
    ts: float
    last_ts: float
    app: str
    title: str
    url: str
    url_source: str
    file_path: str
    shot: str
    excerpt: str

    @property
    def when(self) -> str:
        return datetime.fromtimestamp(self.ts).strftime("%a %Y-%m-%d %H:%M")


@dataclass
class Results:
    hits: list[Hit]
    start: float | None
    end: float | None
    note: str = ""  # why semantic search was not used, if it wasn't


def _excerpt(text: str, words: list[str], size: int = 1000) -> str:
    """The part of the text around the first matching word."""
    match = re.search("|".join(map(re.escape, words)), text, re.I) if words else None
    start = max(0, match.start() - size // 4) if match else 0
    return text[start : start + size]


def _relevant(found: list[tuple], model: str) -> list[tuple]:
    """Drop what is only the nearest because nothing nearer exists.

    With nomic-embed-text, good matches have a distance of 0.28 to 0.42, and unrelated texts 0.45
    and more.
    """
    if not found:
        return []
    limit = found[0][2] + 0.12
    if "nomic-embed-text" in model:
        limit = min(limit, 0.5)
    return [row for row in found if row[2] <= limit]


def search(cfg, store, query: str, limit: int = 10, app: str | None = None) -> Results:
    start, end, rest = timeparse.extract(query)
    words = [w for w in re.findall(r"\w+", rest.lower()) if w not in STOPWORDS]
    pool = max(400, limit * 20)  # a page that was open for long has many captures
    note, chunks = "", {}
    if words:
        keyword = store.keyword(words, pool, start, end, app)
        semantic = []
        made_with = store.meta("embed_model")
        if not store.has_vec:
            note = "keyword search only: this Python cannot load sqlite-vec"
        elif made_with is None:
            note = "keyword search only: nothing has been embedded yet"
        elif made_with != cfg.embed_model:
            note = "keyword search only: embed_model changed, run `recallos reindex`"
        else:
            try:
                vector = Ollama(cfg.ollama_url).embed(cfg.embed_model, [rest], query=True)[0]
                semantic = _relevant(
                    store.semantic(vector, pool, start, end, app), cfg.embed_model)
            except OllamaError as e:
                note = f"keyword search only: {e}"
        chunks = {cid: text for cid, text, _ in semantic}
        scores: dict[int, float] = {}
        for ranking in (keyword, [cid for cid, *_ in semantic]):  # reciprocal rank fusion
            for rank, cid in enumerate(ranking):
                scores[cid] = scores.get(cid, 0) + 1 / (60 + rank)
        ids = sorted(scores, key=scores.get, reverse=True)
    else:  # only a time ("what was I doing yesterday?")
        ids = store.recent(pool, start, end, app)

    pages: dict[tuple, list] = {}  # many captures show the same page: give one hit for each
    for cid in ids:
        if row := store.get(cid):
            key = (row["app"], row["url"] or row["file_path"] or row["title"])
            pages.setdefault(key, []).append(row)
    hits = []
    for rows in list(pages.values())[:limit]:
        # The best match, but not one taken while the page was still loading.
        full = max(len(r["text"]) for r in rows)
        row = next(r for r in rows if len(r["text"]) >= full / 2)
        cid = row["id"]
        body = "\n".join(x for x in (row["description"], row["text"]) if x)
        hits.append(Hit(
            **{k: row[k] for k in ("id", "ts", "last_ts", "app", "title", "url", "url_source",
                                   "file_path", "shot")},
            excerpt=chunks.get(cid) or _excerpt(body, words)))
    return Results(hits, start, end, note)
