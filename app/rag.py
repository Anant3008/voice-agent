import os
import re
from functools import lru_cache

import chromadb
from langsmith import traceable
from sentence_transformers import SentenceTransformer

FAQ = {
    "inspection": (
        "What is the inspection fee? visit charge inspection fee जांच शुल्क",
        "The inspection fee is ₹299.",
    ),
    "payment": ("Can I pay by UPI or cash? भुगतान कैसे करूं", "We accept cash and UPI after the visit."),
    "parts": (
        "Are spare parts included in the visit fee?",
        "Spare parts are quoted separately after inspection.",
    ),
}


@lru_cache
def encoder():
    return SentenceTransformer(
        "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2",
        revision="e8f8c211226b894fcb81acc59f3b34ba3efd5f42",
        device="cpu",
    )


@lru_cache
def collection():
    return chromadb.HttpClient(
        host=os.getenv("CHROMA_HOST", "localhost"), port=int(os.getenv("CHROMA_PORT", "8000"))
    ).get_or_create_collection("shramii_faq_v1", metadata={"hnsw:space": "cosine"})


def index_faq():
    docs = [v[0] for v in FAQ.values()]
    collection().upsert(ids=list(FAQ), documents=docs, embeddings=encoder().encode(docs).tolist())


def answer(question):
    if re.search(r"repair cost|repair.*(?:price|kitna)|कुल खर्च", question, re.I):
        return None
    hits = collection().query(query_embeddings=encoder().encode([question]).tolist(), n_results=1)
    if not hits["ids"][0] or hits["distances"][0][0] > 0.28:
        return None
    key = hits["ids"][0][0]
    return key, FAQ[key][1]


class KnowledgeGap(Exception):
    pass


@traceable(name="Retrieve published FAQ answer", run_type="retriever")
def require_answer(question):
    evidence = answer(question)
    if evidence is None:
        raise KnowledgeGap("No supported answer in the published FAQ and price list")
    return evidence
