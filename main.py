import os
import logging
from collections import defaultdict, deque
from contextlib import asynccontextmanager

import cohere
import httpx
from fastapi import FastAPI, Request, HTTPException

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("friday")

TELEGRAM_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "")
COHERE_API_KEY = os.getenv("COHERE_API_KEY", "")
MODEL = os.getenv("COHERE_MODEL", "command-a-plus-05-2026")
PUBLIC_URL = os.getenv("RENDER_EXTERNAL_URL", "").rstrip("/")
WEBHOOK_SECRET = os.getenv("WEBHOOK_SECRET", "")

ai = cohere.ClientV2(api_key=COHERE_API_KEY) if COHERE_API_KEY else None
history = defaultdict(lambda: deque(maxlen=12))
telegram = httpx.AsyncClient(timeout=25.0)

SYSTEM_PROMPT = (
    "You are F.R.I.D.A.Y., a helpful, calm, intelligent assistant inspired by "
    "Tony Stark's AI. You are not the real Marvel character. Reply in the user's "
    "language, especially Uzbek when the user writes Uzbek. Be clear, practical, "
    "and concise. Never claim to have performed actions you cannot perform."
)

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
    messages = [{"role": "system", "content": SYSTEM_PROMPT}]
    messages.extend(list(history[chat_id]))
    messages.append({"role": "user", "content": user_text})

    response = await __import__("asyncio").to_thread(
        ai.chat,
        model=MODEL,
        messages=messages,
    )
    answer = response.message.content[0].text.strip()
    history[chat_id].append({"role": "user", "content": user_text})
    history[chat_id].append({"role": "assistant", "content": answer})
    return answer or "Kechirasiz, hozir javob tayyorlay olmadim."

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
        logger.warning("Set TELEGRAM_BOT_TOKEN and COHERE_API_KEY in Render Environment to activate the bot.")
    yield
    await telegram.aclose()

app = FastAPI(title="F.R.I.D.A.Y. Telegram AI", lifespan=lifespan)

@app.get("/")
async def health():
    return {"status": "online", "bot": "F.R.I.D.A.Y."}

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
            "Salom! Men F.R.I.D.A.Y. — sizning AI yordamchingizman.\n"
            "Menga istalgan savolingizni yozing.\n\n"
            "/help — yordam\n/clear — suhbat xotirasini tozalash",
        )
        return {"ok": True}

    if text.startswith("/help"):
        await send_message(chat_id, "Savolingizni oddiy xabar sifatida yuboring. /clear bu suhbat xotirasini tozalaydi.")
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
        await send_message(chat_id, "Hozir javob berishda xatolik yuz berdi. Birozdan keyin yana urinib ko'ring.")

    return {"ok": True}
