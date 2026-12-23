import os
import re
import logging
import asyncio
from collections import defaultdict, deque
from contextlib import asynccontextmanager

import cohere
import httpx
from ddgs import DDGS
from fastapi import FastAPI, Request, HTTPException

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("friday")
# httpx request logs include the Telegram bot token in the request URL.
logging.getLogger("httpx").setLevel(logging.WARNING)

TELEGRAM_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "")
COHERE_API_KEY = os.getenv("COHERE_API_KEY", "")
MODEL = os.getenv("COHERE_MODEL", "command-a-plus-05-2026")
PUBLIC_URL = os.getenv("RENDER_EXTERNAL_URL", "").rstrip("/")
WEBHOOK_SECRET = os.getenv("WEBHOOK_SECRET", "")

ai = cohere.ClientV2(api_key=COHERE_API_KEY) if COHERE_API_KEY else None
history = defaultdict(lambda: deque(maxlen=8))
telegram = httpx.AsyncClient(timeout=25.0)

SYSTEM_PROMPT = (
    "You are F.R.I.D.A.Y., a helpful, calm, intelligent assistant inspired by "
    "Tony Stark's AI. You are not the real Marvel character. Reply in the user's "
    "language, especially Uzbek when the user writes Uzbek. Be clear, practical, "
    "and concise. The newest user message is always the main request. Use earlier "
    "conversation only when the newest message clearly continues it (for example, "
    "it says 'that', 'it', or asks a direct follow-up). If the newest message is "
    "a standalone question on a different subject, ignore unrelated old context. "
    "Never claim to have searched the internet unless web results are supplied. "
    "When web results are supplied, answer using them, distinguish facts from "
    "uncertainty, and include the provided source URLs. Never claim to have "
    "performed actions you cannot perform. If asked who created you, who made you, "
    "or who your creator is, reply exactly: M.Z INDASTRUES"
)

SEARCH_HINTS = (
    "internetdan qidir", "internetdan top", "webdan qidir", "google dan qidir",
    "qidirib ber", "izlab ber", "manbalarni top", "yangiliklar", "so'nggi",
    "eng so'nggi", "oxirgi yangilik", "bugun", "hozir", "ayni paytda",
    "latest", "recent news", "today", "right now", "current price",
    "current version", "2026"
)


def should_search_web(question: str) -> bool:
    q = question.casefold()
    return any(hint in q for hint in SEARCH_HINTS) or "?" in q and any(
        word in q for word in ("chiqdimi", "qachon chiq", "narxi", "kim hozir", "nechanchi")
    )


def search_web(query: str) -> list[dict]:
    # DDGS provides keyless public web search. Search errors are handled by caller.
    with DDGS() as ddgs:
        return list(ddgs.text(query, max_results=5))


def format_search_results(results: list[dict]) -> str:
    lines = []
    for item in results:
        title = (item.get("title") or "Manba").strip()
        url = (item.get("href") or item.get("url") or "").strip()
        body = (item.get("body") or "").strip()
        if url:
            lines.append(f"- {title}\\n  {body}\\n  URL: {url}")
    return "\\n".join(lines)


async def send_message(chat_id: int, text: str):
    # Telegram message limit is 4096 characters.
    chunks = [text[i:i + 4000] for i in range(0, len(text), 4000)] or [" "]
    for chunk in chunks:
        response = await telegram.post(
            f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendMessage",
            json={"chat_id": chat_id, "text": chunk},
        )
        response.raise_for_status()


async def ask_cohere(chat_id: int, user_text: str) -> str:
    if ai is None:
        return "Bot hali sozlanmagan. Render Environment bo‘limiga COHERE_API_KEY qo‘shing."

    web_results = []
    if should_search_web(user_text):
        try:
            web_results = await asyncio.to_thread(search_web, user_text)
            if not web_results:
                logger.info("Web search returned no results.")
        except Exception:
            logger.exception("Web search failed")

    messages = [{"role": "system", "content": SYSTEM_PROMPT}]
    # Keep only the most recent exchanges; the latest request always comes last.
    messages.extend(list(history[chat_id])[-6:])

    current_content = user_text
    if web_results:
        current_content += (
            "\\n\\nWEB SEARCH RESULTS (use these sources and cite their URLs):\\n"
            + format_search_results(web_results)
        )
    messages.append({"role": "user", "content": current_content})

    response = await asyncio.to_thread(
        ai.chat,
        model=MODEL,
        messages=messages,
    )

    # Cohere may return thinking or other non-text content before the text.
    content = getattr(getattr(response, "message", None), "content", None) or []
    text_parts = []
    for item in content:
        item_text = getattr(item, "text", None)
        if isinstance(item_text, str) and item_text.strip():
            text_parts.append(item_text.strip())

    answer = "\\n".join(text_parts).strip()
    if not answer:
        raise ValueError("Cohere returned no text response")

    if web_results:
        source_lines = []
        seen = set()
        for item in web_results:
            url = (item.get("href") or item.get("url") or "").strip()
            title = (item.get("title") or "Manba").strip()
            if url and url not in seen:
                seen.add(url)
                source_lines.append(f"• {title}: {url}")
        if source_lines:
            answer += "\\n\\nManbalar:\\n" + "\\n".join(source_lines[:5])

    history[chat_id].append({"role": "user", "content": user_text})
    history[chat_id].append({"role": "assistant", "content": answer})
    return answer


@asynccontextmanager
async def lifespan(app: FastAPI):
    if PUBLIC_URL and TELEGRAM_TOKEN:
        payload = {"url": f"{PUBLIC_URL}/telegram/webhook"}
        if WEBHOOK_SECRET:
            payload["secret_token"] = WEBHOOK_SECRET
        result = await telegram.post(
            f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/setWebhook",
            json=payload,
        )
        result.raise_for_status()
        logger.info("Telegram webhook configured.")
    else:
        logger.warning(
            "Set TELEGRAM_BOT_TOKEN and COHERE_API_KEY in Render Environment to activate the bot."
        )
    yield
    await telegram.aclose()


app = FastAPI(title="F.R.I.D.A.Y. Telegram AI", lifespan=lifespan)


@app.get("/")
async def health():
    return {"status": "online", "bot": "F.R.I.D.A.Y.", "web_search": "enabled"}


@app.post("/telegram/webhook")
async def telegram_webhook(request: Request):
    if WEBHOOK_SECRET:
        supplied = request.headers.get("X-Telegram-Bot-Api-Secret-Token", "")
        if supplied != WEBHOOK_SECRET:
            raise HTTPException(status_code=403, detail="Invalid webhook secret")

    update = await request.json()
    message = update.get("message") or update.get("edited_message")
    if not message or not message.get("text"):
        return {"ok": True}

    chat_id = message["chat"]["id"]
    text = message["text"].strip()

    if text.startswith("/start"):
        await send_message(
            chat_id,
            "Salom! Men F.R.I.D.A.Y. — sizning AI yordamchingizman.\\n"
            "Menga istalgan savolingizni yozing. Kerak bo‘lsa internetdan ham qidiraman.\\n\\n"
            "/help — yordam\\n/clear — suhbat xotirasini tozalash",
        )
        return {"ok": True}

    if text.startswith("/help"):
        await send_message(
            chat_id,
            "Savolingizni oddiy xabar sifatida yuboring. Yangilik yoki internet qidiruvi kerak bo‘lsa, "
            "'internetdan qidir' deb yozing. /clear suhbat xotirasini tozalaydi.",
        )
        return {"ok": True}

    if text.startswith("/clear"):
        history.pop(chat_id, None)
        await send_message(chat_id, "Suhbat xotirasi tozalandi.")
        return {"ok": True}

    try:
        answer = await ask_cohere(chat_id, text)
        await send_message(chat_id, answer)
    except Exception:
        logger.exception("Message processing failed")
        await send_message(
            chat_id,
            "Hozir javob berishda xatolik yuz berdi. Birozdan keyin yana urinib ko'ring.",
        )

    return {"ok": True}
