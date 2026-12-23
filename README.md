# F.R.I.D.A.Y. — Telegram AI Assistant

A Telegram chatbot powered by Cohere Command A+ and deployed as a Render web service.

## Features
- Uzbek and multilingual chat
- Short conversation context per Telegram chat
- `/start`, `/help`, and `/clear` commands
- API keys stored as environment variables

## Render deployment
- Runtime: Python
- Build command: `pip install -r requirements.txt`
- Start command: `uvicorn main:app --host 0.0.0.0 --port $PORT`
- Required environment variables:
  - `TELEGRAM_BOT_TOKEN` — token from BotFather
  - `COHERE_API_KEY` — key from Cohere
- Optional:
  - `COHERE_MODEL` — defaults to `command-a-plus-05-2026`
  - `WEBHOOK_SECRET` — random secret for webhook verification

Render provides `RENDER_EXTERNAL_URL`; the app uses it to register the Telegram webhook on startup after the required keys are configured.

## Notes
Conversation context is held in process memory and resets when the service restarts. Never commit API keys or bot tokens.
