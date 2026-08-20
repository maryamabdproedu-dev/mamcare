"""FastAPI entry point for Momy Care.

The browser talks only to this service.  Messages are saved in SQLite and the
clinical answer engine can be replaced without changing the frontend contract.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import secrets
import sqlite3
import uuid
from urllib.parse import urlencode
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
import re

from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from starlette.middleware.sessions import SessionMiddleware
from starlette.responses import HTMLResponse, RedirectResponse
from authlib.integrations.starlette_client import OAuth
from pydantic import BaseModel, Field
from colab_pipeline import enrich_with_session_context
from grounded_answer import online_answer

BASE_DIR = Path(__file__).resolve().parent
DATABASE_PATH = Path(os.getenv("MOMCARE_DATABASE_PATH", BASE_DIR / "momcare.db"))
ALLOWED_ORIGINS = [
    origin.strip()
    for origin in os.getenv(
        "MOMCARE_ALLOWED_ORIGINS", "http://127.0.0.1:5500,http://localhost:5500"
    ).split(",")
    if origin.strip()
]
APP_URL = os.getenv("MOMCARE_APP_URL", ALLOWED_ORIGINS[0]).rstrip("/")
OAUTH_BASE_URL = os.getenv("MOMCARE_OAUTH_BASE_URL", "http://127.0.0.1:8000").rstrip("/")
SESSION_SECRET = os.getenv("MOMCARE_SESSION_SECRET", "")


def oauth_callback_url(provider: str) -> str:
    return f"{OAUTH_BASE_URL}/api/auth/oauth/{provider}/callback"


oauth = OAuth()
oauth.register(
    name="google",
    client_id=os.getenv("MOMCARE_GOOGLE_CLIENT_ID"),
    client_secret=os.getenv("MOMCARE_GOOGLE_CLIENT_SECRET"),
    # Keep the authorization step independent of a metadata download.  The
    # previous discovery-based setup returned a 500 whenever this server could
    # not reach Google's metadata endpoint, so the sign-in button never even
    # opened Google's account picker.
    authorize_url="https://accounts.google.com/o/oauth2/v2/auth",
    access_token_url="https://oauth2.googleapis.com/token",
    jwks_uri="https://www.googleapis.com/oauth2/v3/certs",
    client_kwargs={"scope": "openid email profile"},
)
oauth.register(
    name="facebook",
    client_id=os.getenv("MOMCARE_FACEBOOK_CLIENT_ID"),
    client_secret=os.getenv("MOMCARE_FACEBOOK_CLIENT_SECRET"),
    authorize_url="https://www.facebook.com/dialog/oauth",
    access_token_url="https://graph.facebook.com/oauth/access_token",
    api_base_url="https://graph.facebook.com/",
    client_kwargs={"scope": "email,public_profile"},
)
oauth.register(
    name="apple",
    client_id=os.getenv("MOMCARE_APPLE_CLIENT_ID"),
    client_secret=os.getenv("MOMCARE_APPLE_CLIENT_SECRET"),
    authorize_url="https://appleid.apple.com/auth/authorize",
    access_token_url="https://appleid.apple.com/auth/token",
    jwks_uri="https://appleid.apple.com/auth/keys",
    client_kwargs={"scope": "name email"},
)


def repair_text(value: Any) -> Any:
    """Repair legacy UTF-8 text that was accidentally decoded as Windows-1252.

    Older versions of this project saved Arabic response templates in that
    broken form.  Keep this at the API boundary as well, so existing database
    rows and conversation history display correctly without a destructive
    database migration.
    """
    if not isinstance(value, str) or not any(marker in value for marker in ("Ø", "Ù", "Â", "â")):
        return value
    for encoding in ("cp1252", "latin-1"):
        try:
            return value.encode(encoding).decode("utf-8")
        except (UnicodeEncodeError, UnicodeDecodeError):
            continue
    return value

OFFICIAL_SOURCE_URLS = {
    "WHO IMCI": "https://www.who.int/teams/maternal-newborn-child-adolescent-health-and-ageing/child-health/integrated-management-of-childhood-illness",
    "NHS: High temperature (fever) in children": "https://www.nhs.uk/symptoms/fever-in-children/",
    "AAP: Fever and Your Baby": "https://www.healthychildren.org/English/health-issues/conditions/fever/Pages/Fever-and-Your-Baby.aspx",
    "Momy Care knowledge base": "https://www.nhs.uk/baby/babys-development/teething/baby-teething-symptoms/",
}


class ChatRequest(BaseModel):
    question: str = Field(min_length=1, max_length=4000)
    conversation_id: str | None = Field(default=None, max_length=128)

class RegisterRequest(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    email: str = Field(min_length=5, max_length=254)
    password: str = Field(min_length=8, max_length=128)

class LoginRequest(BaseModel):
    email: str = Field(min_length=5, max_length=254)
    password: str = Field(min_length=1, max_length=128)

class ResetRequest(BaseModel):
    email: str = Field(min_length=5, max_length=254)
    password: str = Field(min_length=8, max_length=128)


KNOWLEDGE_ENTRIES = (
    {
        "topic": "urgent_triage",
        "keywords": "unable to drink|unable to breastfeed|vomits everything|convulsion|seizure|unconscious|very sleepy|مش قادر يرضع|لا يرضع|بيرجع كل|تشنج|مش واعي|فاقد الوعي",
        "answer_en": "This may be a danger sign. Go to the nearest emergency department or call your local emergency service now; do not wait for advice in the app.",
        "answer_ar": "هذه علامة خطر محتملة. توجهي الآن إلى أقرب طوارئ أو اتصلي بالإسعاف، ولا تنتظري الرد عبر التطبيق. إذا كان الطفل غير واعٍ أو يتشنج أو يواجه صعوبة تنفس، اطلبي المساعدة الإسعافية فورًا.",
        "source": "WHO IMCI: general danger signs",
        "priority": 100,
    },
    {
        "topic": "fever",
        "keywords": "fever|حمى|حرارة|سخونية",
        "answer_en": "For fever, the child’s age, measured temperature, method of measurement, and duration matter. Offer frequent fluids or feeds and watch activity and breathing. Seek urgent assessment for a baby younger than 3 months or for marked sleepiness, breathing difficulty, or refusal to feed.",
        "answer_ar": "الحمى تحتاج معرفة عمر الطفل ودرجة الحرارة وطريقة القياس ومدة الأعراض. قدّمي سوائل أو رضعات متكررة وراقبي النشاط والتنفس. اطلبي تقييماً طبياً عاجلاً إذا كان العمر أقل من 3 أشهر، أو ظهر خمول شديد أو صعوبة تنفس أو رفض للرضاعة.",
        "source": "WHO IMCI: fever assessment",
        "priority": 80,
    },
    {
        "topic": "cough",
        "keywords": "cough|breath|breathing|سعال|كحة|تنفس|نهجان",
        "answer_en": "Watch the child’s breathing now. Seek urgent care for obvious breathing difficulty, blue colour, marked sleepiness, or inability to feed. Share the child’s age, cough duration, and whether there is fever or wheezing.",
        "answer_ar": "راقبي تنفس الطفل الآن. اطلبي رعاية عاجلة إذا كانت هناك صعوبة واضحة في التنفس أو ازرقاق أو خمول أو عدم القدرة على الرضاعة. اذكري العمر ومدة السعال وهل توجد حرارة أو صفير.",
        "source": "WHO IMCI: cough and difficult breathing",
        "priority": 70,
    },
    {
        "topic": "diarrhoea_or_vomiting",
        "keywords": "diarrhea|diarrhoea|vomit|diarr|إسهال|اسهال|قيء|ترجيع|يرجع",
        "answer_en": "With diarrhoea or vomiting, offer age-appropriate feeds or fluids in small, frequent amounts and monitor urine output and activity. Seek urgent assessment if the child cannot keep fluids down, becomes unusually sleepy, has signs of dehydration, or blood appears in the stool.",
        "answer_ar": "مع الإسهال أو القيء، قدّمي رضعات أو سوائل مناسبة للعمر بكميات صغيرة ومتكررة، وراقبي البول والنشاط. اطلبي تقييماً عاجلاً إذا لم يستطع الطفل الاحتفاظ بالسوائل، أو أصبح خاملًا، أو ظهرت علامات جفاف أو دم في البراز.",
        "source": "WHO IMCI: diarrhoea assessment",
        "priority": 70,
    },
    {
        "topic": "teething",
        "keywords": "teething|التسنين|التسنين",
        "answer_en": "Teething can cause sore or swollen gums and increased drooling. Offer a clean, cool teething ring and gentle gum pressure. Fever, persistent diarrhoea, breathing difficulty, or marked sleepiness should not be assumed to be from teething and needs medical assessment.",
        "answer_ar": "قد يسبب التسنين ألماً أو تورماً في اللثة وزيادة اللعاب. قدّمي عضاضة نظيفة وباردة مع تدليك لطيف للثة. لا تنسبي الحمى أو الإسهال المستمر أو صعوبة التنفس أو الخمول الشديد للتسنين وحده، واطلبي تقييماً طبياً.",
        "source": "Momy Care knowledge base",
        "priority": 60,
    },
)


@contextmanager
def connection():
    db = sqlite3.connect(DATABASE_PATH)
    db.row_factory = sqlite3.Row
    try:
        yield db
        db.commit()
    finally:
        db.close()


def initialise_database() -> None:
    with connection() as db:
        db.execute(
            """
            CREATE TABLE IF NOT EXISTS messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                conversation_id TEXT NOT NULL,
                role TEXT NOT NULL CHECK(role IN ('user', 'assistant')),
                content TEXT NOT NULL,
                metadata TEXT NOT NULL DEFAULT '{}',
                created_at TEXT NOT NULL
            )
            """
        )
        db.execute(
            "CREATE TABLE IF NOT EXISTS users ("
            "id INTEGER PRIMARY KEY, name TEXT NOT NULL, first_name TEXT NOT NULL DEFAULT '', "
            "last_name TEXT NOT NULL DEFAULT '', email TEXT NOT NULL UNIQUE COLLATE NOCASE, "
            "password_hash TEXT NOT NULL, signup_provider TEXT NOT NULL DEFAULT 'email', "
            "created_at TEXT NOT NULL, last_login_at TEXT)"
        )
        # Keep existing local accounts intact while adding the new profile fields.
        existing_user_columns = {row["name"] for row in db.execute("PRAGMA table_info(users)").fetchall()}
        for column, definition in (
            ("first_name", "TEXT NOT NULL DEFAULT ''"),
            ("last_name", "TEXT NOT NULL DEFAULT ''"),
            ("signup_provider", "TEXT NOT NULL DEFAULT 'email'"),
            ("last_login_at", "TEXT"),
        ):
            if column not in existing_user_columns:
                db.execute(f"ALTER TABLE users ADD COLUMN {column} {definition}")
        db.execute("CREATE TABLE IF NOT EXISTS sessions (token TEXT PRIMARY KEY, user_id INTEGER NOT NULL, expires_at TEXT NOT NULL)")
        db.execute(
            "CREATE TABLE IF NOT EXISTS auth_events ("
            "id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL, event_type TEXT NOT NULL, "
            "provider TEXT NOT NULL, occurred_at TEXT NOT NULL)"
        )
        db.execute(
            "CREATE TABLE IF NOT EXISTS oauth_accounts ("
            "provider TEXT NOT NULL, provider_user_id TEXT NOT NULL, user_id INTEGER NOT NULL, "
            "PRIMARY KEY(provider, provider_user_id))"
        )
        db.execute(
            "CREATE TABLE IF NOT EXISTS knowledge_base ("
            "id INTEGER PRIMARY KEY AUTOINCREMENT, topic TEXT NOT NULL UNIQUE, "
            "keywords TEXT NOT NULL, answer_en TEXT NOT NULL, answer_ar TEXT NOT NULL, "
            "source TEXT NOT NULL, priority INTEGER NOT NULL DEFAULT 0)"
        )
        db.executemany(
            "INSERT OR IGNORE INTO knowledge_base "
            "(topic, keywords, answer_en, answer_ar, source, priority) VALUES (?, ?, ?, ?, ?, ?)",
            [
                (
                    entry["topic"],
                    entry["keywords"],
                    entry["answer_en"],
                    entry["answer_ar"],
                    entry["source"],
                    entry["priority"],
                )
                for entry in KNOWLEDGE_ENTRIES
            ],
        )
        db.execute(
            "CREATE INDEX IF NOT EXISTS idx_messages_conversation "
            "ON messages(conversation_id, id)"
        )
        db.execute("CREATE INDEX IF NOT EXISTS idx_auth_events_user ON auth_events(user_id, id DESC)")


def database_answer(question: str) -> dict[str, Any] | None:
    normalized_question = question.casefold()
    try:
        with connection() as db:
            rows = db.execute(
                "SELECT topic, keywords, answer_en, answer_ar, source "
                "FROM knowledge_base ORDER BY priority DESC, id"
            ).fetchall()
    except sqlite3.OperationalError:
        return None

    for row in rows:
        keywords = str(repair_text(row["keywords"])).split("|")
        if any(keyword.casefold() in normalized_question for keyword in keywords):
            arabic = is_arabic(question)
            return {
                "answer": repair_text(row["answer_ar"] if arabic else row["answer_en"]),
                "sources": [repair_text(row["source"])],
                "danger_signs": [],
                "has_danger_sign": row["topic"] == "urgent_triage",
                "topic": row["topic"],
                "language": "Arabic" if arabic else "English",
            }
    return None


def has_danger_sign(question: str) -> bool:
    """Keep emergency routing independent of the answer-generation service."""
    normalized = question.casefold()
    danger_terms = (
        "unable to drink", "unable to breastfeed", "vomits everything", "convulsion",
        "seizure", "unconscious", "very sleepy", "difficulty breathing",
        "مش قادر يرضع", "لا يرضع", "يرجع كل", "تشنج", "فاقد الوعي",
        "مش واعي", "صعوبة تنفس", "لا يستطيع الرضاعة",
    )
    return any(str(repair_text(term)).casefold() in normalized for term in danger_terms)


def is_fever_question(question: str) -> bool:
    normalized = question.casefold()
    return any(str(repair_text(term)).casefold() in normalized for term in (
        "fever", "temperature", "حمى", "حرارة", "حرارته", "حرارتها",
        "سخونية", "سخونة", "سخن",
    ))


def local_fever_answer(question: str) -> dict[str, Any]:
    """A state-aware fallback; deliberately replaces the former canned fever text."""
    arabic = is_arabic(question)
    normalised_digits = question.translate(str.maketrans("٠١٢٣٤٥٦٧٨٩", "0123456789"))
    age_match = re.search(r"(\d+(?:\.\d+)?)\s*(?:months?|month|شهور|شهر|سنوات|سنة|years?|year)", normalised_digits, re.I)
    temp_match = re.search(r"(3[5-9](?:\.\d+)?|40(?:\.\d+)?)\s*(?:°?\s*[cC]|درجة)?", normalised_digits)
    age_months: float | None = None
    if age_match:
        age_months = float(age_match.group(1))
        if any(unit in age_match.group(0).casefold() for unit in ("year", "سنة", "سنوات")):
            age_months *= 12
    elif "شهرين" in normalised_digits or "شهران" in normalised_digits:
        age_months = 2
    elif "سنتين" in normalised_digits or "عامين" in normalised_digits:
        age_months = 24
    temperature = float(temp_match.group(1)) if temp_match else None

    # The legacy expression above contains corrupted Arabic literals.  Parse
    # Arabic age expressions explicitly so clinical fever guidance remains
    # tailored when the caregiver writes in Arabic.
    if age_months is None:
        arabic_age = re.search(r"(\d+(?:\.\d+)?)\s*(شهور|شهر|سنوات|سنة)", normalised_digits)
        if arabic_age:
            age_months = float(arabic_age.group(1))
            if arabic_age.group(2) in ("سنة", "سنوات"):
                age_months *= 12

    if age_months is None or temperature is None:
        answer = (
            "حتى تكون النصيحة مناسبة لحالة طفلك، اذكري في رسالة واحدة: **العمر**، **درجة الحرارة الرقمية وطريقة القياس** (تحت الإبط/الأذن/الفم/الشرج)، **منذ متى بدأت الحمى**، وهل يرضع أو يشرب ويتبول كالمعتاد، وهل يوجد سعال أو قيء أو إسهال أو طفح. لا يكفي القول إن الطفل «سخن» لأن طريقة القياس والعمر تغيّران القرار."
            if arabic else
            "To tailor the advice, please send the child's **age**, the **number and method of temperature measurement** (armpit/ear/mouth/rectal), **how long the fever has lasted**, whether they are feeding, drinking and urinating normally, and any cough, vomiting, diarrhoea or rash. Feeling warm alone is not enough to guide safe advice."
        )
    elif age_months < 3 and temperature >= 38:
        answer = (
            f"عمر الطفل نحو {age_months:g} شهر ودرجة الحرارة {temperature:g}°م. لأن العمر أقل من 3 أشهر والحرارة 38°م أو أعلى، يحتاج الطفل إلى **تقييم طبي عاجل الآن** حتى لو بدا بحالة جيدة. لا تنتظري تحسن الحرارة في المنزل."
            if arabic else
            f"The child is about {age_months:g} months old with a temperature of {temperature:g}°C. Because they are younger than 3 months and the temperature is 38°C or higher, they need **urgent medical assessment now**, even if they otherwise appear well."
        )
    elif 3 <= age_months <= 6 and temperature >= 39:
        answer = (
            f"عمر الطفل نحو {age_months:g} شهر ودرجة الحرارة {temperature:g}°م. في عمر 3–6 أشهر، حرارة 39°م أو أعلى تحتاج **تواصلاً طبيًا عاجلاً اليوم**. راقبي الرضاعة/الشرب، التبول، اليقظة والتنفس أثناء ترتيب التقييم."
            if arabic else
            f"The child is about {age_months:g} months old with a temperature of {temperature:g}°C. At 3–6 months, a temperature of 39°C or above needs **urgent same-day medical advice**. Monitor feeding/drinking, urine output, alertness and breathing while arranging assessment."
        )
    else:
        answer = (
            f"عمر الطفل نحو {age_months:g} شهر ودرجة الحرارة {temperature:g}°م. الرقم وحده لا يحدد شدة الحالة: قدّمي الرضاعة أو السوائل المعتادة وراقبي النشاط والتنفس والتبول. اطلبي رعاية عاجلة إذا ظهر صعوبة تنفس، خمول أو صعوبة إيقاظ، تشنج، طفح لا يختفي بالضغط، جفاف واضح أو رفض مستمر للشرب. أخبريني بطريقة القياس ومدة الحمى والأعراض الأخرى لتوجيه أدق."
            if arabic else
            f"The child is about {age_months:g} months old with a temperature of {temperature:g}°C. The number alone does not determine severity: offer usual feeds or fluids and monitor activity, breathing and urine output. Seek urgent care for breathing difficulty, unusual drowsiness or trouble waking, seizure, a non-blanching rash, clear dehydration, or persistent refusal to drink. Tell me the measurement method, fever duration and other symptoms for more specific guidance."
        )
    return {
        "answer": repair_text(answer),
        "sources": ["WHO IMCI", "NHS: High temperature (fever) in children", "AAP: Fever and Your Baby"],
        "danger_signs": [], "has_danger_sign": False, "topic": "fever_assessment",
        "language": "Arabic" if arabic else "English",
    }


def local_safe_answer(question: str) -> dict[str, Any]:
    """Give safe, useful guidance if the online clinical service is unreachable."""
    arabic = is_arabic(question)
    answer = (
        "تعذر الوصول مؤقتًا إلى خدمة الإجابات الطبية المتصلة. اذكري عمر الطفل، مدة الأعراض، "
        "الحرارة وطريقة قياسها إن وجدت، الرضاعة أو الشرب والتبول، وأي سعال أو قيء أو إسهال أو طفح. "
        "اطلبي رعاية عاجلة الآن عند صعوبة التنفس، الخمول الشديد أو صعوبة الإيقاظ، التشنج، "
        "عدم القدرة على الشرب أو الرضاعة، أو علامات جفاف واضحة."
        if arabic else
        "The online clinical-answer service is temporarily unavailable. Please share the child's age, "
        "symptom duration, measured temperature and method if relevant, feeding or drinking and urine output, "
        "and any cough, vomiting, diarrhoea or rash. Seek urgent care now for breathing difficulty, marked "
        "sleepiness or trouble waking, seizure, inability to drink or feed, or clear signs of dehydration."
    )
    return {
        "answer": answer,
        "sources": ["WHO IMCI: general danger signs"],
        "danger_signs": [],
        "has_danger_sign": False,
        "topic": "offline_safe_guidance",
        "language": "Arabic" if arabic else "English",
    }


def save_message(conversation_id: str, role: str, content: str, metadata: str = "{}") -> None:
    with connection() as db:
        db.execute(
            "INSERT INTO messages (conversation_id, role, content, metadata, created_at) "
            "VALUES (?, ?, ?, ?, ?)",
            (conversation_id, role, content, metadata, datetime.now(timezone.utc).isoformat()),
        )


def linked_sources(sources: list[Any]) -> list[dict[str, str]]:
    """Return UI-safe source labels with a destination for every known source."""
    linked: list[dict[str, str]] = []
    for source in sources:
        if isinstance(source, dict) and source.get("url"):
            linked.append({"title": str(source.get("title") or source["url"]), "url": str(source["url"])})
            continue
        title = str(repair_text(str(source)))
        if title.startswith("http://") or title.startswith("https://"):
            linked.append({"title": title, "url": title})
        elif title.startswith("WHO IMCI"):
            linked.append({"title": title, "url": OFFICIAL_SOURCE_URLS["WHO IMCI"]})
        elif title in OFFICIAL_SOURCE_URLS:
            linked.append({"title": title, "url": OFFICIAL_SOURCE_URLS[title]})
        else:
            linked.append({"title": title, "url": ""})
    return linked

def password_hash(password: str, salt: bytes | None = None) -> str:
    salt = salt or secrets.token_bytes(16)
    return f"{salt.hex()}${hashlib.scrypt(password.encode(), salt=salt, n=16384, r=8, p=1).hex()}"

def password_ok(password: str, saved: str) -> bool:
    salt, digest = saved.split("$", 1)
    return hmac.compare_digest(password_hash(password, bytes.fromhex(salt)).split("$", 1)[1], digest)


def is_arabic(text: str) -> bool:
    return any("\u0600" <= character <= "\u06ff" for character in text)

def session_for(user_id: int) -> str:
    token = secrets.token_urlsafe(32)
    with connection() as db:
        db.execute("INSERT INTO sessions VALUES (?, ?, datetime('now', '+7 days'))", (token, user_id))
    return token


def record_auth_event(user_id: int, event_type: str, provider: str) -> None:
    now = datetime.now(timezone.utc).isoformat()
    with connection() as db:
        db.execute("UPDATE users SET last_login_at=? WHERE id=?", (now, user_id))
        db.execute(
            "INSERT INTO auth_events(user_id,event_type,provider,occurred_at) VALUES(?,?,?,?)",
            (user_id, event_type, provider, now),
        )


def oauth_user(provider: str, provider_user_id: str, email: str, name: str) -> tuple[int, str, str]:
    """Find or create the local account attached to a verified provider identity."""
    normalized_email = email.strip().lower()
    if not normalized_email:
        raise HTTPException(400, "Your social provider did not share an email address.")
    with connection() as db:
        identity = db.execute(
            "SELECT user_id FROM oauth_accounts WHERE provider=? AND provider_user_id=?",
            (provider, provider_user_id),
        ).fetchone()
        if identity:
            user = db.execute("SELECT id, name, email FROM users WHERE id=?", (identity["user_id"],)).fetchone()
            if user:
                return int(user["id"]), str(user["name"]), str(user["email"])

        user = db.execute("SELECT id, name, email FROM users WHERE email=?", (normalized_email,)).fetchone()
        if user:
            user_id = int(user["id"])
        else:
            display_name = name.strip() or normalized_email.split("@", 1)[0]
            name_parts = display_name.split(maxsplit=1)
            user_id = db.execute(
                "INSERT INTO users(name,first_name,last_name,email,password_hash,signup_provider,created_at) VALUES(?,?,?,?,?,?,?)",
                (display_name, name_parts[0], name_parts[1] if len(name_parts) > 1 else "", normalized_email,
                 password_hash(secrets.token_urlsafe(48)), provider, datetime.now(timezone.utc).isoformat()),
            ).lastrowid
            user = {"name": display_name, "email": normalized_email}
        db.execute(
            "INSERT OR REPLACE INTO oauth_accounts(provider,provider_user_id,user_id) VALUES(?,?,?)",
            (provider, provider_user_id, user_id),
        )
        return user_id, str(user["name"]), str(user["email"])

def signed_in_user(authorization: str | None) -> sqlite3.Row | None:
    if not authorization or not authorization.startswith("Bearer "): return None
    with connection() as db:
        return db.execute("SELECT u.id,u.name,u.email FROM sessions s JOIN users u ON u.id=s.user_id WHERE s.token=? AND s.expires_at>datetime('now')", (authorization[7:],)).fetchone()


def get_engine_answer(question: str, conversation_id: str) -> dict[str, Any]:
    """Use the built-in safe triage engine, or a configured production engine."""
    # Notebook-derived memory allows a caregiver to provide age, temperature
    # and duration across separate messages rather than repeating everything.
    enriched_question, patient_context = enrich_with_session_context(question, conversation_id)
    # Danger signs must be routed to emergency advice before document retrieval.
    if has_danger_sign(question):
        if is_arabic(question):
            return {
                "answer": "هذه علامة خطر محتملة. توجهي الآن إلى أقرب طوارئ أو اتصلي بالإسعاف المحلي، ولا تنتظري الرد عبر التطبيق.",
                "sources": ["WHO IMCI: general danger signs"], "danger_signs": [],
                "has_danger_sign": True, "topic": "urgent_triage", "language": "Arabic",
            }
        return {
            "answer": "This may be a danger sign. Go to the nearest emergency department or call your local emergency service now; do not wait for advice in the app.",
            "sources": ["WHO IMCI: general danger signs"], "danger_signs": [],
            "has_danger_sign": True, "topic": "urgent_triage", "language": "English",
        }

    # Prefer a fresh server answer from restricted official sources.
    try:
        current_answer = online_answer(enriched_question)
        if current_answer:
            current_answer["patient_context"] = patient_context
            return current_answer
    except Exception as error:
        print(f"Online grounded answer unavailable: {error}")

    # A network outage must not turn a caregiver question into an opaque 503.
    # These responses are deliberately conservative and keep urgent routing
    # above independent of any external model or vector database.
    fallback = local_fever_answer(enriched_question) if is_fever_question(enriched_question) else database_answer(enriched_question)
    fallback = fallback or local_safe_answer(enriched_question)
    fallback["patient_context"] = patient_context
    return fallback


app = FastAPI(title="Momy Care API", version="1.0.0")
app.add_middleware(
    SessionMiddleware,
    secret_key=SESSION_SECRET or secrets.token_urlsafe(32),
    same_site="lax",
    https_only=OAUTH_BASE_URL.startswith("https://"),
)
app.add_middleware(
    CORSMiddleware,
    allow_origins=ALLOWED_ORIGINS,
    allow_credentials=False,
    allow_methods=["GET", "POST", "OPTIONS"],
    allow_headers=["Content-Type", "Authorization"],
)


@app.on_event("startup")
def on_startup() -> None:
    initialise_database()


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "healthy", "service": "momy-care-backend"}

@app.post("/api/auth/register")
def register(payload: RegisterRequest) -> dict[str, str]:
    email = payload.email.strip().lower()
    full_name = payload.name.strip()
    name_parts = full_name.split(maxsplit=1)
    first_name = name_parts[0]
    last_name = name_parts[1] if len(name_parts) > 1 else ""
    try:
        with connection() as db:
            user_id = db.execute(
                "INSERT INTO users(name,first_name,last_name,email,password_hash,signup_provider,created_at,last_login_at) VALUES(?,?,?,?,?,?,?,?)",
                (full_name, first_name, last_name, email, password_hash(payload.password), "email",
                 datetime.now(timezone.utc).isoformat(), datetime.now(timezone.utc).isoformat()),
            ).lastrowid
    except sqlite3.IntegrityError as error:
        raise HTTPException(409, "An account already exists for this email.") from error
    with connection() as db:
        db.execute("INSERT INTO auth_events(user_id,event_type,provider,occurred_at) VALUES(?,?,?,?)", (user_id, "signup", "email", datetime.now(timezone.utc).isoformat()))
    return {"token": session_for(user_id), "name": full_name, "email": email}

@app.post("/api/auth/login")
def login(payload: LoginRequest) -> dict[str, str]:
    with connection() as db:
        user = db.execute("SELECT * FROM users WHERE email=?", (payload.email.strip().lower(),)).fetchone()
    if not user or not password_ok(payload.password, user["password_hash"]):
        raise HTTPException(401, "Incorrect email or password.")
    record_auth_event(int(user["id"]), "login", "email")
    return {"token": session_for(user["id"]), "name": user["name"], "email": user["email"]}

@app.post("/api/auth/reset-password")
def reset_password(payload: ResetRequest) -> dict[str, str]:
    with connection() as db:
        user = db.execute("SELECT id FROM users WHERE email=?", (payload.email.strip().lower(),)).fetchone()
        if not user: raise HTTPException(404, "No account found for this email.")
        db.execute("UPDATE users SET password_hash=? WHERE id=?", (password_hash(payload.password), user["id"]))
    return {"message": "Password changed. Please sign in."}


def oauth_ready(provider: str) -> bool:
    required = {
        "google": ("MOMCARE_GOOGLE_CLIENT_ID", "MOMCARE_GOOGLE_CLIENT_SECRET"),
        "facebook": ("MOMCARE_FACEBOOK_CLIENT_ID", "MOMCARE_FACEBOOK_CLIENT_SECRET"),
        "apple": ("MOMCARE_APPLE_CLIENT_ID", "MOMCARE_APPLE_CLIENT_SECRET"),
    }
    return provider in required and all(os.getenv(key) for key in required[provider]) and bool(SESSION_SECRET)


def oauth_frontend_redirect(**params: str) -> RedirectResponse:
    # A fragment is not sent back to the static frontend server or leaked in Referer headers.
    return RedirectResponse(f"{APP_URL}/#{urlencode(params)}")


def oauth_popup_result(request: Request, **params: str) -> HTMLResponse | RedirectResponse:
    """Deliver the OAuth result to the opening app window, then close the popup."""
    if not request.session.pop("oauth_popup", False):
        return oauth_frontend_redirect(**params)
    payload = json.dumps({"type": "momycare-oauth-result", **params})
    target = json.dumps(APP_URL)
    fallback = json.dumps(f"{APP_URL}/#{urlencode(params)}")
    return HTMLResponse(
        f"<!doctype html><title>Completing sign-in</title><script>"
        f"if (window.opener) {{ window.opener.postMessage({payload}, {target}); window.close(); }} "
        f"else {{ window.location.replace({fallback}); }}"
        f"</script><p>Completing sign-in…</p>"
    )


@app.get("/api/auth/oauth/{provider}/start")
async def start_oauth(provider: str, request: Request) -> RedirectResponse:
    if request.query_params.get("popup") == "1":
        request.session["oauth_popup"] = True
    if not oauth_ready(provider):
        return oauth_popup_result(request, auth_error="social_not_configured", provider=provider)
    client = oauth.create_client(provider)
    if client is None:
        raise HTTPException(503, f"{provider.title()} sign-in client is unavailable.")
    options: dict[str, str] = {}
    if provider == "apple":
        options["response_mode"] = "form_post"
    return await client.authorize_redirect(request, oauth_callback_url(provider), **options)


@app.api_route("/api/auth/oauth/{provider}/callback", methods=["GET", "POST"])
async def finish_oauth(provider: str, request: Request) -> RedirectResponse:
    if not oauth_ready(provider):
        return oauth_popup_result(request, auth_error=f"{provider.title()} sign-in is not configured.")
    if provider not in {"google", "facebook", "apple"}:
        return oauth_popup_result(request, auth_error="Unsupported sign-in provider.")
    try:
        client = oauth.create_client(provider)
        if client is None:
            raise RuntimeError("OAuth client is unavailable")
        token = await client.authorize_access_token(request)
        if provider == "facebook":
            profile_response = await client.get("me?fields=id,name,email", token=token)
            profile = profile_response.json()
            provider_user_id = str(profile["id"])
            email = str(profile.get("email") or "")
            name = str(profile.get("name") or "")
        elif provider == "apple":
            profile = await client.parse_id_token(request, token)
            provider_user_id = str(profile["sub"])
            email = str(profile.get("email") or "")
            name = str(profile.get("name") or "")
        else:
            profile = token.get("userinfo") or await client.userinfo(token=token)
            provider_user_id = str(profile["sub"])
            email = str(profile.get("email") or "")
            name = str(profile.get("name") or "")
        user_id, display_name, _ = oauth_user(provider, provider_user_id, email, name)
        record_auth_event(user_id, "login", provider)
        return oauth_popup_result(request, auth_token=session_for(user_id), auth_name=display_name)
    except Exception as error:
        # Do not expose provider response details or secrets to the browser.
        print(f"OAuth {provider} callback failed: {error}")
        return oauth_popup_result(request, auth_error="Social sign-in could not be completed. Please try again.")


@app.get("/api/auth/me")
def account_details(authorization: str | None = Header(default=None)) -> dict[str, Any]:
    user = signed_in_user(authorization)
    if not user:
        raise HTTPException(401, "Please sign in first.")
    with connection() as db:
        profile = db.execute(
            "SELECT name,first_name,last_name,email,signup_provider,created_at,last_login_at FROM users WHERE id=?",
            (user["id"],),
        ).fetchone()
    return dict(profile)


@app.post("/api/chat")
def chat(payload: ChatRequest) -> dict[str, Any]:
    question = payload.question.strip()
    if not question:
        raise HTTPException(status_code=422, detail="question cannot be blank")

    conversation_id = payload.conversation_id or f"conv_{uuid.uuid4().hex}"
    save_message(conversation_id, "user", question)
    result = get_engine_answer(question, conversation_id)
    answer = str(repair_text(str(result["answer"])))
    save_message(conversation_id, "assistant", answer)

    return {
        "status": "success",
        "conversation_id": conversation_id,
        "answer": answer,
        "sources": linked_sources(result.get("sources", [])),
        "danger_signs": result.get("danger_signs", []),
        "has_danger_sign": result.get("has_danger_sign", False),
        "topic": result.get("topic"),
        "language": result.get("language"),
        "arabic_style": result.get("arabic_style"),
    }


@app.get("/api/conversations/{conversation_id}")
def conversation_history(conversation_id: str) -> dict[str, Any]:
    with connection() as db:
        rows = db.execute(
            "SELECT role, content, created_at FROM messages WHERE conversation_id = ? ORDER BY id",
            (conversation_id,),
        ).fetchall()
    return {
        "conversation_id": conversation_id,
        "messages": [
            {**dict(row), "content": repair_text(row["content"])} for row in rows
        ],
    }


@app.get("/api/conversations")
def conversations() -> dict[str, Any]:
    with connection() as db:
        rows = db.execute(
            """
            SELECT m.conversation_id, m.content AS preview, m.created_at
            FROM messages AS m
            INNER JOIN (
                SELECT conversation_id, MAX(id) AS last_id
                FROM messages GROUP BY conversation_id
            ) AS latest ON latest.last_id = m.id
            ORDER BY m.id DESC
            """
        ).fetchall()
    return {
        "conversations": [
            {**dict(row), "preview": repair_text(row["preview"])} for row in rows
        ]
    }
