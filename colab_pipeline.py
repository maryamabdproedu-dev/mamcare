"""Production-safe multilingual session logic extracted from the supplied notebooks."""

from __future__ import annotations

import re
from dataclasses import dataclass, field

TOPIC_TERMS = {
    "fever": ("fever", "temperature", "حمى", "حرار", "سخون", "سخن"),
    "cough_or_breathing": ("cough", "breathing", "wheezing", "سعال", "كحة", "تنفس", "نهجان", "صفير"),
    "vomiting_or_diarrhoea": ("vomit", "vomiting", "diarr", "قيء", "ترجيع", "إسهال", "اسهال"),
    "ear_problem": ("earache", "ear pain", "أذن", "ودن"),
    "rash_or_measles": ("rash", "measles", "طفح", "حصبة"),
}

@dataclass
class PatientContext:
    age_months: float | None = None
    temperature_c: float | None = None
    duration: str | None = None
    topics: set[str] = field(default_factory=set)

_sessions: dict[str, PatientContext] = {}
_ARABIC_DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩", "0123456789")

def detect_language(text: str) -> str:
    arabic = sum("\u0600" <= char <= "\u06ff" for char in text)
    latin = sum(char.isascii() and char.isalpha() for char in text)
    if arabic and latin:
        return "Mixed"
    return "Arabic" if arabic else "English"

def detect_topics(text: str) -> set[str]:
    lowered = text.casefold()
    return {topic for topic, terms in TOPIC_TERMS.items() if any(term in lowered for term in terms)}

def enrich_with_session_context(question: str, conversation_id: str) -> tuple[str, dict[str, object]]:
    """Retain clinically relevant details across the conversation without exposing them to the UI."""
    state = _sessions.setdefault(conversation_id, PatientContext())
    normalised = question.translate(_ARABIC_DIGITS)
    lowered = normalised.casefold()
    state.topics.update(detect_topics(question))
    age = re.search(r"(\d+(?:\.\d+)?)\s*(months?|month|شهور|شهر|years?|year|سنوات|سنة)", normalised, re.I)
    if age:
        state.age_months = float(age.group(1)) * (12 if any(unit in age.group(0).casefold() for unit in ("year", "سنة", "سنوات")) else 1)
    elif "شهرين" in lowered or "شهران" in lowered:
        state.age_months = 2
    elif "سنتين" in lowered or "عامين" in lowered:
        state.age_months = 24
    temperature = re.search(r"(3[5-9](?:\.\d+)?|40(?:\.\d+)?)\s*(?:°?\s*[cC]|درجة)?", normalised)
    if temperature and ("fever" in state.topics or "حرار" in lowered or "سخن" in lowered):
        state.temperature_c = float(temperature.group(1))
    duration = re.search(r"(?:منذ|بقاله|لـ|for)\s*(\d+\s*(?:يوم|أيام|days?|ساع(?:ة|ات)|hours?))", lowered, re.I)
    if duration:
        state.duration = duration.group(1)
    context_parts = [question]
    if state.age_months is not None:
        context_parts.append(f"age {state.age_months:g} months")
    if state.temperature_c is not None:
        context_parts.append(f"temperature {state.temperature_c:g} C")
    if state.duration:
        context_parts.append(f"duration {state.duration}")
    return " | ".join(context_parts), {"age_months": state.age_months, "temperature_c": state.temperature_c, "duration": state.duration, "topics": sorted(state.topics), "language": detect_language(question)}
