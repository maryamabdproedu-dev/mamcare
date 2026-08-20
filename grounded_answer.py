"""Optional online, source-grounded answer generation.

Uses OpenAI's source-grounded web search when ``OPENAI_API_KEY`` is present.
When ``GROQ_API_KEY`` and the project WHO Qdrant collection are configured, it
retrieves WHO IMCI passages and asks Groq to answer from those passages.
"""

from __future__ import annotations

import os
from concurrent.futures import ThreadPoolExecutor, TimeoutError
from typing import Any


TRUSTED_MEDICAL_DOMAINS = ["who.int", "nhs.uk", "healthychildren.org", "cdc.gov"]


def online_answer(question: str) -> dict[str, Any] | None:
    api_key = os.getenv("OPENAI_API_KEY")
    if not api_key:
        groq_key = os.getenv("GROQ_API_KEY")
        hf_key = os.getenv("HF_TOKEN")
        preferred_provider = os.getenv("MOMCARE_LLM_PROVIDER", "huggingface").casefold()
        if preferred_provider == "huggingface":
            if hf_key:
                return _huggingface_answer(question, hf_key)
            if groq_key:
                return _groq_answer(question, groq_key)
            return None
        if groq_key:
            try:
                return _groq_answer(question, groq_key)
            except Exception:
                if not hf_key:
                    raise
        if hf_key:
            return _huggingface_answer(question, hf_key)
        return None

    from openai import OpenAI

    language = "Arabic" if any("\u0600" <= char <= "\u06ff" for char in question) else "English"
    instructions = f"""You are Momy Care, a paediatric triage information assistant.
Reply in {language}. Give a tailored answer to the caregiver's actual details;
do not use a canned, topic-level answer. Use current web sources only. The web
search is restricted to WHO, NHS, the American Academy of Pediatrics
(HealthyChildren), and CDC.

Do not diagnose or prescribe a dose. State uncertainty clearly. Ask only the
one or two missing details that would change the advice. For fever, account for
the child's age, exact temperature and measurement method, duration, feeding/
hydration, alertness, breathing, rash, and relevant medical conditions. Put
urgent actions first if indicated. Keep the answer concise and practical.

"""
    response = OpenAI(api_key=api_key).responses.create(
        model=os.getenv("MOMCARE_OPENAI_MODEL", "gpt-5-mini"),
        instructions=instructions,
        input=question,
        tools=[{
            "type": "web_search",
            "filters": {"allowed_domains": TRUSTED_MEDICAL_DOMAINS},
        }],
    )
    sources = _citation_urls(response)
    return {
        "answer": response.output_text,
        "sources": sources or ["Trusted medical web sources: WHO, NHS, AAP, CDC"],
        "danger_signs": [],
        "has_danger_sign": False,
        "topic": "grounded_online_answer",
        "language": language,
    }


def _groq_answer(question: str, api_key: str) -> dict[str, Any]:
    return _provider_answer(question, api_key, "https://api.groq.com/openai/v1", os.getenv("MOMCARE_GROQ_MODEL", "openai/gpt-oss-20b"), "Groq")


def _huggingface_answer(question: str, api_key: str) -> dict[str, Any]:
    """Use Hugging Face Inference Providers when Groq is unavailable."""
    return _provider_answer(question, api_key, "https://router.huggingface.co/v1", os.getenv("MOMCARE_HF_MODEL", "openai/gpt-oss-20b:fastest"), "Hugging Face")


def _provider_answer(question: str, api_key: str, base_url: str, model: str, provider: str) -> dict[str, Any]:
    """Generate from retrieved WHO passages through an OpenAI-compatible provider."""
    from openai import OpenAI
    from who_retrieval import retrieve_who_context

    language = "Arabic" if any("\u0600" <= char <= "\u06ff" for char in question) else "English"
    retrieved_context, sources = retrieve_who_context(question)
    instructions = f"""You are Momy Care, a paediatric triage information assistant.
Reply in {language}. Give tailored, practical guidance based only on the
caregiver's actual details and the supplied WHO IMCI reference passages. Do not
diagnose, prescribe a dose, claim to have browsed the web, or invent sources.
If the passages do not support an answer, say so. State uncertainty clearly and
ask only the one or two missing details that would change the advice. Put urgent
actions first when indicated. Keep the answer concise.

WHO IMCI REFERENCE PASSAGES:
{retrieved_context}"""
    def complete() -> Any:
        return OpenAI(
            api_key=api_key,
            base_url=base_url,
            timeout=float(os.getenv("MOMCARE_PROVIDER_TIMEOUT_SECONDS", "12")),
            max_retries=0,
        ).chat.completions.create(
            model=model,
            messages=[
                {"role": "system", "content": instructions},
                {"role": "user", "content": question},
            ],
            temperature=0.2,
        )

    deadline = float(os.getenv("MOMCARE_PROVIDER_TIMEOUT_SECONDS", "12"))
    executor = ThreadPoolExecutor(max_workers=1)
    future = executor.submit(complete)
    try:
        completion = future.result(timeout=deadline)
    except (TimeoutError, Exception) as error:
        print(f"{provider} answer unavailable: {error}")
        return _who_reference_fallback(question, sources, language)
    finally:
        executor.shutdown(wait=False, cancel_futures=True)
    return {
        "answer": completion.choices[0].message.content or "Unable to generate an answer.",
        "sources": sources,
        "danger_signs": [],
        "has_danger_sign": False,
        "topic": f"who_imci_rag_{provider.lower().replace(' ', '_')}_answer",
        "language": language,
    }


def _who_reference_fallback(question: str, sources: list[dict[str, str]], language: str) -> dict[str, Any]:
    """Keep the chat useful when an external text-generation provider is slow."""
    lowered = question.casefold()
    emergency_terms = ("breath", "cough", "تنفس", "كحة", "سعال")
    if language == "Arabic":
        answer = (
            "تعذر توليد رد تفصيلي مؤقتًا، لكن تم العثور على مراجع WHO IMCI ذات الصلة. "
            "إذا كان الطفل يعاني صعوبة واضحة في التنفس، ازرقاقًا، خمولًا شديدًا، تشنجًا، "
            "أو لا يستطيع الشرب/الرضاعة، توجهي للطوارئ الآن. "
            "اذكري العمر، مدة الأعراض، درجة الحرارة وطريقة قياسها، وهل يشرب ويتبول كالمعتاد."
        )
    elif any(term in lowered for term in emergency_terms):
        answer = (
            "The detailed answer service is temporarily slow, but relevant WHO IMCI references were found. "
            "Seek emergency care now for obvious breathing difficulty, blue colour, severe drowsiness, seizure, "
            "or inability to drink or breastfeed. Please share the child's age, symptom duration, temperature and "
            "measurement method, and whether they are drinking and urinating normally."
        )
    else:
        answer = (
            "The detailed answer service is temporarily slow, but relevant WHO IMCI references were found. "
            "Please share the child's age, main symptom, duration, temperature and measurement method if there is fever, "
            "and whether they are drinking, feeding and urinating normally. Seek urgent care for breathing difficulty, "
            "seizure, marked drowsiness, or inability to drink."
        )
    return {
        "answer": answer,
        "sources": sources,
        "danger_signs": [],
        "has_danger_sign": False,
        "topic": "who_imci_reference_fallback",
        "language": language,
    }


def _citation_urls(response: Any) -> list[str]:
    """Extract URL citations without relying on a specific SDK object version."""
    payload = response.model_dump() if hasattr(response, "model_dump") else response
    urls: list[str] = []

    def visit(value: Any) -> None:
        if isinstance(value, dict):
            url = value.get("url")
            if isinstance(url, str) and url.startswith("https://"):
                urls.append(url)
            for child in value.values():
                visit(child)
        elif isinstance(value, list):
            for child in value:
                visit(child)

    visit(payload)
    return list(dict.fromkeys(urls))[:5]
