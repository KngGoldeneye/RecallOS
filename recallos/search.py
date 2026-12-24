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
we were what when where which who why will with would you your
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


def search(cfg, store, query: str, limit: int = 10, app: str | None = None) -> Results:
    start, end, rest = timeparse.extract(query)
    words = [w for w in re.findall(r"\w+", rest.lower()) if w not in STOPWORDS]
    pool = max(50, limit * 5)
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
                semantic = store.semantic(vector, pool, start, end, app)
            except OllamaError as e:
                note = f"keyword search only: {e}"
        chunks = dict(semantic)
        scores: dict[int, float] = {}
        for ranking in (keyword, [cid for cid, _ in semantic]):  # reciprocal rank fusion
            for rank, cid in enumerate(ranking):
                scores[cid] = scores.get(cid, 0) + 1 / (60 + rank)
        ids = sorted(scores, key=scores.get, reverse=True)
    else:  # only a time ("what was I doing yesterday?")
        ids = store.recent(pool, start, end, app)

    hits, seen = [], set()
    for cid in ids:
        row = store.get(cid)
        if row is None:
            continue
        # Many captures show the same page: keep the best one of each.
        key = (row["app"], row["url"] or row["file_path"] or row["title"])
        if key in seen:
            continue
        seen.add(key)
        body = "\n".join(x for x in (row["description"], row["text"]) if x)
        hits.append(Hit(
            **{k: row[k] for k in ("id", "ts", "last_ts", "app", "title", "url", "url_source",
                                   "file_path", "shot")},
            excerpt=chunks.get(cid) or _excerpt(body, words)))
        if len(hits) == limit:
            break
    return Results(hits, start, end, note)
