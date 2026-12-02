"""Local PDF/text search with a rebuildable SQLite index and optional embeddings."""
import hashlib
import io
import json
import re
import sqlite3
from contextlib import closing
from pathlib import Path

import local_embeddings
import planner
import study_materials

INDEX = "资料检索.db"
IMPORT_DIR = "检索资料"
EXTENSIONS = {".pdf", ".txt", ".md"}
MAX_BYTES = 64 * 1024 * 1024


class RetrievalError(planner.PlanError):
    pass


def _safe_file(path, root):
    return study_materials._ordinary(path).resolve().is_relative_to(root) and path.is_file()


def _bytes(path):
    if path.stat().st_size > MAX_BYTES:
        raise RetrievalError("The file exceeds 64 MiB.")
    with path.open("rb") as handle:
        raw = handle.read(MAX_BYTES + 1)
    if len(raw) > MAX_BYTES:
        raise RetrievalError("The file exceeds 64 MiB.")
    return raw


def _sources(root, study_root):
    for item in study_materials._read(root)["items"].values():
        path = Path(item["path"])
        if item.get("current", True) and path.suffix.lower() in EXTENSIONS:
            yield item["id"], item["course_key"], path, item["sha256"]
    folder = Path(root) / IMPORT_DIR
    if not folder.exists():
        return
    folder = study_materials._ordinary(folder)
    for path in sorted(folder.iterdir()):
        if path.suffix.lower() in EXTENSIONS and path.is_file():
            yield "local:" + path.name, "", path, None


def _chunks(path, raw):
    if path.suffix.lower() == ".pdf":
        try:
            from pypdf import PdfReader
        except ImportError as exc:
            raise RetrievalError("Install pypdf in the project environment to index PDFs.") from exc
        try:
            reader = PdfReader(io.BytesIO(raw))
            if reader.is_encrypted:
                raise RetrievalError("Skipped an encrypted PDF.")
            pages = [(i, page.extract_text() or "") for i, page in enumerate(reader.pages, 1)]
        except RetrievalError:
            raise
        except Exception as exc:
            raise RetrievalError("Could not extract text from the PDF.") from exc
    else:
        pages = [(None, raw.decode("utf-8-sig"))]
    chunks = []
    for page, text in pages:
        text = " ".join(text.split())
        start = 0
        while start < len(text):
            end = min(start + 650, len(text))
            if end < len(text):
                cut = text.rfind(" ", start + 450, end)
                if cut > start:
                    end = cut
            chunks.append((page, text[start:end]))
            if end == len(text):
                break
            start = end - 80
    if not chunks:
        raise RetrievalError("No indexable text. Scanned PDFs need OCR first.")
    planner.assert_safe_data(chunks)
    return chunks


def _model(semantic):
    if not semantic:
        return "", None
    try:
        result = local_embeddings.configured_model()
    except local_embeddings.EmbeddingError as exc:
        raise RetrievalError(str(exc)) from exc
    if result is None:
        raise RetrievalError("Configure a local semantic model with TUM_RETRIEVAL_MODEL first.")
    return result


def _connect(root, *, read_only=False):
    path = Path(root) / INDEX
    if path.is_symlink() or (path.exists() and not path.is_file()):
        raise RetrievalError("The materials index path is invalid.")
    return sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True) if read_only else sqlite3.connect(path)


def rebuild(root, study_root, semantic=False):
    if type(semantic) is not bool:
        raise RetrievalError("The semantic index configuration is invalid.")
    model, encode = _model(semantic)
    root, study_root = Path(root), Path(study_root).resolve()
    added, kept, skipped, seen = 0, 0, [], set()
    with planner.planner_lock(root):
        try:
            sources = list(_sources(root, study_root))
        except study_materials.MaterialError as exc:
            raise RetrievalError(str(exc)) from exc
        root.mkdir(parents=True, exist_ok=True)
        try:
            with closing(_connect(root)) as db, db:
                db.execute("CREATE TABLE IF NOT EXISTS docs (id PRIMARY KEY, version, model)")
                db.execute("CREATE VIRTUAL TABLE IF NOT EXISTS chunks USING fts5("
                           "id UNINDEXED, course UNINDEXED, name UNINDEXED, page UNINDEXED, "
                           "body, vector UNINDEXED, tokenize='trigram')")
                previous = {row[0]: (row[1], row[2]) for row in db.execute("SELECT id,version,model FROM docs")}
                for ident, course, path, expected in sources:
                    try:
                        bounds = (root / IMPORT_DIR).resolve() if expected is None else study_root
                        if not _safe_file(path, bounds):
                            raise RetrievalError("The file was moved or is outside the authorized directory.")
                        raw = _bytes(path)
                        version = hashlib.sha256(raw).hexdigest()
                        if expected is not None and version != expected:
                            raise RetrievalError("The file has changed. Update the materials index first.")
                        old = previous.get(ident)
                        # Keyword refreshes can reuse unchanged passages and any existing vectors.
                        if old is not None and old[0] == version and (not semantic or old[1] == model):
                            kept += 1
                            seen.add(ident)
                            continue
                        chunks = _chunks(path, raw)
                    except (UnicodeError, OSError, planner.PlanError, study_materials.MaterialError) as exc:
                        reason = str(exc) if isinstance(exc, RetrievalError) else "The file could not be read or indexed."
                        skipped.append({"name": path.name, "reason": reason})
                        continue
                    vectors = []
                    try:
                        if encode:
                            for offset in range(0, len(chunks), 16):
                                vectors.extend(encode([body for _, body in chunks[offset:offset + 16]], "passage: "))
                    except local_embeddings.EmbeddingError as exc:
                        raise RetrievalError(str(exc)) from exc
                    db.execute("DELETE FROM chunks WHERE id=?", (ident,))
                    db.execute("INSERT OR REPLACE INTO docs VALUES (?, ?, ?)", (ident, version, model))
                    db.executemany("INSERT INTO chunks VALUES (?, ?, ?, ?, ?, ?)",
                                   [(ident, course, path.name, page, body,
                                     json.dumps(vectors[i]) if encode else None)
                                    for i, (page, body) in enumerate(chunks)])
                    seen.add(ident)
                    added += 1
                for stale in previous.keys() - seen:
                    db.execute("DELETE FROM chunks WHERE id=?", (stale,))
                    db.execute("DELETE FROM docs WHERE id=?", (stale,))
        except sqlite3.Error as exc:
            raise RetrievalError("Could not update the local index. Check SQLite FTS5 and the index file.") from exc
    return {"indexed": added, "unchanged": kept, "skipped": skipped}


def search(root, query, course="", mode="keyword"):
    if not isinstance(query, str) or not query.strip() or len(query) > 400:
        raise RetrievalError("Enter a query of 1–400 characters.")
    if not isinstance(course, str) or len(course) > 40 or mode not in ("keyword", "semantic", "hybrid"):
        raise RetrievalError("Invalid search mode or course code.")
    if not (Path(root) / INDEX).exists():
        return {"ready": False, "results": []}
    course = course.strip().upper()
    model, encode = _model(mode != "keyword")
    words = list(dict.fromkeys(re.findall(r"[^\W_]+", query, re.UNICODE)))[:24]
    try:
        with closing(_connect(root, read_only=True)) as db:
            db.execute("BEGIN")  # Keep ranks and returned passages in the same snapshot.
            keyword, semantic = [], []
            if mode != "semantic" and words:
                long = [w for w in words if len(w) >= 3]
                if long:
                    keyword = db.execute(
                        "SELECT rowid FROM chunks WHERE chunks MATCH ? AND (?='' OR upper(course)=?) "
                        "ORDER BY bm25(chunks), rowid LIMIT 20",
                        (" OR ".join('"' + w + '"' for w in long), course, course),
                    ).fetchall()
                if not keyword:
                    word = query.strip().lower()
                    keyword = db.execute(
                        "SELECT rowid FROM chunks WHERE instr(lower(body),?)>0 AND (?='' OR upper(course)=?) "
                        "ORDER BY rowid LIMIT 20", (word, course, course),
                    ).fetchall()
            if encode:
                query_vector, = encode([query.strip()], "query: ")
                scores = []
                for rowid, vector in db.execute(
                    "SELECT chunks.rowid, chunks.vector FROM chunks JOIN docs ON chunks.id=docs.id "
                    "WHERE docs.model=? AND vector IS NOT NULL AND (?='' OR upper(course)=?)",
                    (model, course, course),
                ):
                    values = json.loads(vector)
                    if len(values) == len(query_vector):
                        scores.append((sum(x * y for x, y in zip(query_vector, values)), rowid))
                semantic = [(rowid,) for _, rowid in sorted(scores, key=lambda x: (-x[0], x[1]))[:20]]
            ranks = {}
            for hits in (keyword, semantic):
                for i, (rowid,) in enumerate(hits, 1):
                    ranks[rowid] = ranks.get(rowid, 0) + 1 / (60 + i)
            hits = []
            for rowid in sorted(ranks, key=lambda k: (-ranks[k], k)):
                row = db.execute("SELECT id,course,name,page,body FROM chunks WHERE rowid=?", (rowid,)).fetchone()
                if row:
                    hits.append(dict(zip(("source", "course", "file", "page", "text"), row)))
                if len(hits) == 5:
                    break
            return {"ready": True, "results": hits,
                    "semantic_indexed": bool(semantic) if encode else None}
    except (sqlite3.Error, ValueError) as exc:
        raise RetrievalError("Could not search the local index. Check the model files or rebuild the index.") from exc
