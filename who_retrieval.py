"""Retrieve cited WHO IMCI passages from the project's Qdrant knowledge base."""

from __future__ import annotations

import os
import re
from functools import lru_cache
from typing import Any

from dotenv import load_dotenv

load_dotenv()


@lru_cache(maxsize=1)
def _client() -> Any:
    from qdrant_client import QdrantClient

    url = os.getenv("QDRANT_URL")
    api_key = os.getenv("QDRANT_API_KEY")
    if not url or not api_key:
        raise RuntimeError("Qdrant is not configured")
    return QdrantClient(url=url, api_key=api_key)


TOPIC_TERMS = {
    "حرارة": "fever temperature febrile", "حمى": "fever temperature febrile",
    "كحة": "cough breathing pneumonia", "سعال": "cough breathing pneumonia",
    "تنفس": "breathing pneumonia respiratory", "إسهال": "diarrhoea diarrhea dehydration",
    "اسهال": "diarrhoea diarrhea dehydration", "جفاف": "dehydration diarrhoea",
    "أذن": "ear problem ear infection", "اذن": "ear problem ear infection",
    "حصبة": "measles rash", "طفح": "rash measles",
}
WHO_IMCI_URL = "https://www.who.int/teams/maternal-newborn-child-adolescent-health-and-ageing/child-health/integrated-management-of-childhood-illness"


def _terms(question: str) -> set[str]:
    expanded = question.lower()
    for arabic, english in TOPIC_TERMS.items():
        if arabic in expanded:
            expanded += " " + english
    return set(re.findall(r"[a-z]{3,}", expanded))


@lru_cache(maxsize=1)
def _passages() -> tuple[dict[str, Any], ...]:
    collection = os.getenv("MOMCARE_QDRANT_COLLECTION", "clinical_hackathon_improved")
    records, offset = [], None
    while True:
        points, offset = _client().scroll(
            collection_name=collection, limit=256, offset=offset, with_payload=True, with_vectors=False,
        )
        records.extend(point.payload or {} for point in points)
        if offset is None:
            return tuple(records)


def retrieve_who_context(question: str, limit: int = 3) -> tuple[str, list[dict[str, str]]]:
    """Return relevant WHO IMCI excerpts plus transparent page citations."""
    query_terms = _terms(question)
    ranked = sorted(
        _passages(),
        key=lambda payload: len(query_terms.intersection(_terms(str(payload.get("text", "")) + " " + str(payload.get("topic", ""))))),
        reverse=True,
    )[:limit]
    excerpts: list[str] = []
    sources: list[dict[str, str]] = []
    for payload in ranked:
        text = str(payload.get("text", "")).strip()
        if not text:
            continue
        document = str(payload.get("document", "WHO IMCI"))
        module = str(payload.get("module", ""))
        page = payload.get("page")
        citation = " — ".join(part for part in (document, module, f"p. {page}" if page else "") if part)
        excerpts.append(f"[{citation}]\n{text}")
        sources.append({"title": citation, "url": WHO_IMCI_URL})

    if not excerpts:
        raise RuntimeError("No WHO reference passages were retrieved")
    unique_sources = list({source["title"]: source for source in sources}.values())
    return "\n\n".join(excerpts), unique_sources
