"""Telegram bot: send it an opportunity (link and/or text) and it files it in your existing Notion database."""
import datetime
import json
import logging
import os
import re
import time

import requests
from bs4 import BeautifulSoup
from dotenv import load_dotenv
from telegram import Update
from telegram.ext import (
    ApplicationBuilder,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

load_dotenv(override=True)  # .env always wins over Windows environment variables
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("opportunity-bot")
# Don't print request URLs: they contain your Telegram bot token.
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)

TELEGRAM_BOT_TOKEN = os.environ["TELEGRAM_BOT_TOKEN"]
NOTION_TOKEN = os.environ["NOTION_TOKEN"]


def clean_notion_id(raw: str) -> str:
    """Accept a bare ID, a dashed UUID, or a pasted Notion URL and return the 32-character ID."""
    raw = raw.strip().strip("\"'")
    m = re.search(r"(?<![0-9a-fA-F])[0-9a-fA-F]{32}(?![0-9a-fA-F])", raw)
    if m:
        return m.group(0)
    m = re.search(
        r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}", raw
    )
    return m.group(0).replace("-", "") if m else raw


NOTION_DATABASE_ID = clean_notion_id(os.environ["NOTION_DATABASE_ID"])
ALLOWED_USER_ID = int(os.environ["ALLOWED_TELEGRAM_USER_ID"])

# Any OpenAI-compatible provider works (Gemini, Groq, Ollama, ...). See .env.example.
LLM_BASE_URL = os.environ["LLM_BASE_URL"].rstrip("/")
LLM_API_KEY = os.environ.get("LLM_API_KEY", "ollama")
LLM_MODEL = os.environ["LLM_MODEL"]
# Optional: a second model to try if the first one stays busy.
LLM_FALLBACK_MODEL = os.environ.get("LLM_FALLBACK_MODEL", "").strip()


with open(os.path.join(os.path.dirname(__file__), "profile.json"), encoding="utf-8") as f:
    PROFILE = json.load(f)

NOTION_HEADERS = {
    "Authorization": f"Bearer {NOTION_TOKEN}",
    "Notion-Version": "2022-06-28",
    "Content-Type": "application/json",
}
DB_URL = f"https://api.notion.com/v1/databases/{NOTION_DATABASE_ID}"

URL_RE = re.compile(r"https?://[^\s<>\"')]+")
DATE_RE = re.compile(r"\d{4}-\d{2}-\d{2}")
COLORS = ["blue", "green", "purple", "orange", "pink", "yellow", "red", "gray", "brown"]

# ---------------------------------------------------------------------------
# Notion: the bot reads your database's columns, so it works with your template
# ---------------------------------------------------------------------------
SCHEMA: dict[str, str] = {}  # actual column name -> column type


def load_schema() -> None:
    r = requests.get(DB_URL, headers=NOTION_HEADERS, timeout=30)
    if r.status_code != 200:
        raise RuntimeError(
            f"Cannot read the Notion database ({r.status_code}). Notion says: {r.text[:300]}\n"
            f"ID used: {NOTION_DATABASE_ID}. Check NOTION_DATABASE_ID and that the database is "
            "shared with your integration (... > Connections)."
        )
    SCHEMA.clear()
    for name, prop in r.json()["properties"].items():
        SCHEMA[name] = prop["type"]


def find_prop(*names: str) -> str | None:
    """Find a column by name, ignoring case and stray spaces (e.g. 'Assignment ')."""
    wanted = {n.strip().lower() for n in names}
    for actual in SCHEMA:
        if actual.strip().lower() in wanted:
            return actual
    return None


def title_prop() -> str:
    for name, t in SCHEMA.items():
        if t == "title":
            return name
    raise RuntimeError("The Notion database has no title column.")


def ensure_select(name: str, options: list[str]) -> None:
    """Add a select column (e.g. Group, Priority) if the database doesn't have it yet."""
    if find_prop(name):
        return
    body = {
        "properties": {
            name: {
                "select": {
                    "options": [
                        {"name": o, "color": COLORS[i % len(COLORS)]} for i, o in enumerate(options)
                    ]
                }
            }
        }
    }
    r = requests.patch(DB_URL, headers=NOTION_HEADERS, json=body, timeout=30)
    r.raise_for_status()
    log.info("Added column '%s' to your Notion database", name)
    load_schema()


def prepare_notion() -> None:
    load_schema()
    if not find_prop("assignment format", "group"):
        ensure_select("Group", PROFILE["groups"])
    ensure_select("Priority", ["High", "Medium", "Low"])
    countdown = find_prop("countdown")
    if not countdown:
        log.warning("No 'Countdown' column found. Add a Formula column called Countdown if you want one.")
    elif SCHEMA[countdown] != "formula":
        log.warning("'Countdown' is not a formula column, so it will not update by itself.")


def rich(text: str | None) -> list:
    text = (text or "")[:1990]
    return [{"type": "text", "text": {"content": text}}] if text else []


def put(props: dict, candidates: tuple, value) -> None:
    """Set a column by (possible) names, using the right format for its type."""
    if value in (None, ""):
        return
    name = find_prop(*candidates)
    if not name:
        return
    t = SCHEMA[name]
    if t == "rich_text":
        props[name] = {"rich_text": rich(value)}
    elif t == "url":
        props[name] = {"url": value}
    elif t == "date":
        props[name] = {"date": {"start": value}}
    elif t == "select":
        props[name] = {"select": {"name": value}}
    elif t == "multi_select":
        props[name] = {"multi_select": [{"name": value}]}


def add_to_notion(d: dict) -> str:
    props: dict = {title_prop(): {"title": rich(d.get("title") or "Untitled opportunity")}}
    link = d.get("link")
    if link and link.startswith("http"):
        put(props, ("link", "url", "website"), link)
    put(props, ("details", "description"), d.get("description"))
    put(props, ("eligibility", "eligibility criteria", "requirements"), d.get("eligibility"))
    deadline = d.get("deadline")
    if deadline and DATE_RE.fullmatch(str(deadline)):
        put(props, ("deadlines", "deadline", "due date"), deadline)
    put(props, ("assignment format", "group"), d.get("group"))  # your category column
    put(props, ("priority",), d.get("priority"))
    # Status, Countdown, Acceptance and Assignment format are left alone:
    # Status keeps its default ("Not started") and Countdown is your formula.

    r = requests.post(
        "https://api.notion.com/v1/pages",
        headers=NOTION_HEADERS,
        json={"parent": {"database_id": NOTION_DATABASE_ID}, "properties": props},
        timeout=30,
    )
    if r.status_code != 200:
        raise RuntimeError(f"Notion refused it ({r.status_code}): {r.text[:300]}")
    return r.json().get("url", "")


# ---------------------------------------------------------------------------
# Reading the message / link and asking the AI
# ---------------------------------------------------------------------------
def fetch_page_text(url: str, limit: int = 9000) -> str:
    """Download a page and return its visible text (best effort)."""
    try:
        r = requests.get(
            url,
            timeout=15,
            headers={"User-Agent": "Mozilla/5.0 (compatible; OpportunityBot/1.0)"},
        )
        r.raise_for_status()
        soup = BeautifulSoup(r.text, "html.parser")
        for tag in soup(["script", "style", "noscript", "svg", "nav", "footer"]):
            tag.decompose()
        text = re.sub(r"\s+", " ", soup.get_text(" ")).strip()
        return text[:limit]
    except Exception as e:  # noqa: BLE001
        log.warning("Could not fetch %s: %s", url, e)
        return ""


class BusyError(Exception):
    """The AI service is temporarily overloaded (worth retrying)."""


class RateLimitError(BusyError):
    """Free-tier quota hit. Retrying the same model only burns more quota, so don't."""


RETRY_WAITS = (3, 8, 20)  # seconds to wait between retries when the AI service is busy


def _call_once(prompt: str, model: str) -> str:
    url = f"{LLM_BASE_URL}/chat/completions"

    headers = {
        "Authorization": f"Bearer {LLM_API_KEY}",
        "Content-Type": "application/json",
    }

    body = {
        "model": model,
        "messages": [
            {
                "role": "user",
                "content": prompt,
            }
        ],
        "temperature": 0.2,

        # Ask the model/API for valid JSON.
        "response_format": {
            "type": "json_object"
        },
    }

    r = requests.post(
        url,
        headers=headers,
        json=body,
        timeout=120,
    )

    if r.status_code == 400:
        # Some models/providers do not support JSON mode.
        # Retry without response_format.
        body.pop("response_format", None)

        r = requests.post(
            url,
            headers=headers,
            json=body,
            timeout=120,
        )

    if r.status_code == 429:
        raise RateLimitError(f"429: {r.text[:200]}")

    if r.status_code in (500, 502, 503, 504):
        raise BusyError(
            f"{r.status_code}: {r.text[:200]}"
        )

    if r.status_code == 404:
        raise RuntimeError(
            f"The AI service returned 404 for model '{model}' at {url}\n"
            f"It says: {r.text[:400]}\n"
            "Run `python list_models.py` to see the model names your key can use."
        )

    if r.status_code != 200:
        raise RuntimeError(
            f"AI request failed ({r.status_code}): "
            f"{r.text[:300]}"
        )

    try:
        response_json = r.json()
    except Exception as e:
        raise RuntimeError(
            f"AI service returned invalid HTTP JSON: {r.text[:500]}"
        ) from e

    try:
        content = response_json["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError) as e:
        raise RuntimeError(
            f"Unexpected AI response format:\n{response_json}"
        ) from e

    if not isinstance(content, str):
        raise RuntimeError(
            f"AI returned non-string content:\n{content!r}"
        )

    return content.strip()

def call_llm(prompt: str) -> str:
    """Call the AI; retry when it is busy, then try the fallback model if one is set."""
    models = [LLM_MODEL] + ([LLM_FALLBACK_MODEL] if LLM_FALLBACK_MODEL else [])
    last_error: Exception | None = None
    for model in models:
        for attempt in range(len(RETRY_WAITS) + 1):
            try:
                return _call_once(prompt, model)
            except RateLimitError as e:
                last_error = e
                log.warning("Rate limit on %s: %s", model, e)
                break  # go straight to the fallback model (it has its own quota)
            except BusyError as e:
                last_error = e
                if attempt < len(RETRY_WAITS):
                    log.warning("AI busy (%s), retrying in %ss: %s", model, RETRY_WAITS[attempt], e)
                    time.sleep(RETRY_WAITS[attempt])
        log.warning("Giving up on model %s for now", model)
    if isinstance(last_error, RateLimitError):
        raise RuntimeError(
            "The free AI limit was reached (free tiers allow only a few requests per minute "
            "and per day). Wait a minute and send it again."
        ) from last_error
    raise RuntimeError("The free AI is busy right now. Try again in a minute.") from last_error


MAX_ITEMS_PER_MESSAGE = 15


def parse_opportunities(raw: str) -> list[dict]:
    """Pull every opportunity out of the AI's reply, however it is wrapped.

    Handles: {"opportunities": [...]}, a bare list, one object, several objects one after
    another, and extra text or ```json fences around them.
    """
    decoder = json.JSONDecoder()
    found: list = []
    i = 0
    while i < len(raw):
        if raw[i] in "{[":
            try:
                obj, end = decoder.raw_decode(raw, i)
                found.append(obj)
                i = end
                continue
            except ValueError:
                pass
        i += 1

    items: list = []
    for obj in found:
        if isinstance(obj, dict) and isinstance(obj.get("opportunities"), list):
            items.extend(obj["opportunities"])
        elif isinstance(obj, dict):
            items.append(obj)
        elif isinstance(obj, list):
            items.extend(obj)

    clean, seen = [], set()
    for it in items:
        if isinstance(it, dict) and it.get("title"):
            key = str(it["title"]).strip().lower()
            if key not in seen:
                seen.add(key)
                clean.append(it)
    return clean


def analyze(message: str) -> list[dict]:
    """Return one dict per opportunity found in the message (one or several)."""
    urls = URL_RE.findall(message)
    # With exactly one link, also read the page (eligibility is often only there).
    link = urls[0] if len(urls) == 1 else None
    page_text = fetch_page_text(link) if link else ""
    today = datetime.date.today().isoformat()

    prompt = f"""You file student opportunities (competitions, scholarships, internships, hackathons, programs, events) into a Notion database.

Today's date: {today}

ABOUT THE PERSON (use this to decide priority):
{json.dumps(PROFILE["about_me"], indent=2, ensure_ascii=False)}

PRIORITY RULES from the person:
{PROFILE["priority_rules"]}

ALLOWED GROUPS (choose exactly one): {", ".join(PROFILE["groups"])}

MESSAGE THE PERSON SENT (it may contain ONE or SEVERAL separate opportunities; make one entry per distinct opportunity, never merge different ones and never split one into several):
\"\"\"{message}\"\"\"

CONTENT OF THE LINK ({link or "not fetched"}) - may be empty if the message already has the details:
\"\"\"{page_text or "not fetched"}\"\"\"

Return ONLY a JSON object of the form {{"opportunities": [ ... ]}} where each item has these keys:
- "title": short clear name of the opportunity
- "description": 2-3 sentences: what it is and what you get
- "eligibility": ALL eligibility criteria and requirements as short lines starting with "- " (for example age, grade or year of study, country or residency, field or major, skills, team size, fees, documents or tests required, language). Use only what is stated. If nothing is stated, use null.
- "deadline": registration/application deadline as YYYY-MM-DD, or null if not stated. If the year is missing, use the next occurrence on or after today.
- "group": one of the allowed groups
- "priority": "High", "Medium" or "Low", judged by fit with the person's profile AND how soon the deadline is. If the person clearly does not meet a stated eligibility requirement, use "Low" and say why in priority_reason.
- "priority_reason": one short sentence explaining the priority
- "link": the URL that belongs to THIS opportunity, or null

Trust the message first; use the link content to fill gaps such as eligibility and the deadline.
Do not invent facts. If something is not stated, use null (or say it is unclear in the description)."""

    raw = call_llm(prompt)
    items = parse_opportunities(raw)
    if not items and "{" not in raw:
        # The model answered with no JSON at all; ask once more.
        log.warning("AI reply had no JSON, retrying once: %r", raw[:200])
        items = parse_opportunities(call_llm(prompt))
    if not items and "{" in raw:
        log.warning("Could not read the AI reply: %r", raw[:500])
        raise RuntimeError("The AI's answer was in a format I couldn't read. Please send it again.")
    for d in items:
        if not d.get("link"):
            d["link"] = link
        if d.get("group") not in PROFILE["groups"]:
            d["group"] = PROFILE["groups"][-1]
        if d.get("priority") not in ("High", "Medium", "Low"):
            d["priority"] = "Medium"
    return items[:MAX_ITEMS_PER_MESSAGE]


# ---------------------------------------------------------------------------
# Telegram
# ---------------------------------------------------------------------------
def allowed(update: Update) -> bool:
    return update.effective_user is not None and update.effective_user.id == ALLOWED_USER_ID


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not allowed(update):
        await update.message.reply_text(f"Private bot. Your Telegram ID is {update.effective_user.id}.")
        return
    await update.message.reply_text(
        "Send me one or several opportunities (links, text, or both) and I'll add each to Notion."
    )


async def handle(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not allowed(update):
        return
    text = update.message.text or update.message.caption or ""
    if not text.strip():
        return
    status = await update.message.reply_text("Reading it...")
    try:
        items = analyze(text)
    except Exception as e:  # noqa: BLE001
        log.exception("Failed")
        await status.edit_text(f"Something went wrong: {e}")
        return
    if not items:
        await status.edit_text("I couldn't find an opportunity in that message.")
        return

    lines, added = [], 0
    for d in items:
        try:
            add_to_notion(d)
            added += 1
            lines.append(
                f"Added: {d['title']}\n"
                f"  {d['group']} | {d['priority']} ({d.get('priority_reason', '')})\n"
                f"  Deadline: {d.get('deadline') or 'not stated'}"
            )
        except Exception as e:  # noqa: BLE001
            log.exception("Failed to add %s", d.get("title"))
            lines.append(f"Failed: {d.get('title', '?')} ({e})")
    summary = f"{added} of {len(items)} added to Notion\n\n" + "\n\n".join(lines)
    await status.edit_text(summary[:4000])


def main() -> None:
    prepare_notion()
    app = ApplicationBuilder().token(TELEGRAM_BOT_TOKEN).build()
    app.add_handler(CommandHandler("start", start))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle))
    log.info("Bot running... AI model: %s", LLM_MODEL)
    app.run_polling()


if __name__ == "__main__":
    main()