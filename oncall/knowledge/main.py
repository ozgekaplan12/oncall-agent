"""Knowledge service: runbook search.

Simple keyword scoring for now. Next step: embed runbooks and past incidents
and run similarity search in Postgres/pgvector (RAG).
"""

import re
from contextlib import asynccontextmanager
from pathlib import Path

from pydantic import BaseModel

from oncall.common.config import settings
from oncall.common.service import create_app, setup_logging

log = setup_logging("knowledge")
RUNBOOKS: list[dict] = []
WORD = re.compile(r"\w+")  # Unicode-aware word characters


def tokens(text: str) -> set[str]:
    return {w.lower() for w in WORD.findall(text) if len(w) > 2}


def load_runbooks(directory: Path) -> list[dict]:
    books = []
    for path in sorted(directory.glob("*.md")):
        content = path.read_text(encoding="utf-8")
        title = next((l[2:].strip() for l in content.splitlines() if l.startswith("# ")), path.stem)
        tags = next((l.split(":", 1)[1] for l in content.splitlines() if l.lower().startswith("tags:")), "")
        books.append({
            "id": path.stem,
            "title": title,
            "content": content,
            "_tags": tokens(tags) | tokens(title),
            "_words": tokens(content),
        })
    return books


@asynccontextmanager
async def lifespan(_app):
    RUNBOOKS.extend(load_runbooks(Path(settings.runbooks_dir)))
    log.info("%d runbooks loaded", len(RUNBOOKS))
    yield


app = create_app("knowledge", lifespan=lifespan)


class SearchRequest(BaseModel):
    query: str
    k: int = 3


@app.post("/search")
async def search(req: SearchRequest):
    q = tokens(req.query)
    scored = []
    for rb in RUNBOOKS:
        score = 3 * len(q & rb["_tags"]) + len(q & rb["_words"])
        if score:
            scored.append((score, rb))
    scored.sort(key=lambda x: x[0], reverse=True)
    return [
        {"id": rb["id"], "title": rb["title"], "score": s, "content": rb["content"]}
        for s, rb in scored[: req.k]
    ]


@app.get("/runbooks")
async def list_runbooks():
    return [{"id": rb["id"], "title": rb["title"]} for rb in RUNBOOKS]
