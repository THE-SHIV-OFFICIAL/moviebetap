# AMAMAA9 Standalone API & Streaming Server

Ye service **sirf REST API delivery, player (`/w/{id}`), aur direct download (`/{id}`)** chalati hai.
Main Bot (`amamaa9-bot`) band bhi rahe to bhi ye API 24/7 ONLINE rahegi.

## Deploy on Railway / VPS
Start command: `python3 api_server.py` (already set in `railway.json`, `Procfile`, `start.sh`).

## Required Environment Variables
- `API_ID`, `API_HASH` (Telegram API credentials)
- `API_BOT_TOKEN` *(Recommended)*: `@BotFather` se ek alag helper bot token bana kar isse `LOG_CHANNEL` me Admin bana do. Isse API aur Bot ke beech kabhi session conflict nahi hoga. (Agar set nahi karoge to `BOT_TOKEN` use hoga `no_updates=True, in_memory=True` ke saath.)
- `BOT_TOKEN` (Fallback agar `API_BOT_TOKEN` set nahi hai)
- `LOG_CHANNEL` (Same channel jaha Bot indexed files copy/stream karta hai)
- `DATABASE_URI`, `DATABASE_URI2`, `DATABASE_NAME` (Same MongoDB jo main Bot use karta hai)
- `TMDB_API_KEY` (Spelling autocorrect & metadata ke liye)
- `API_FREE_MODE=True` (Public/free data mode; `False` karoge to API key required hogi)
- `API_ALLOW_QUERY_KEY=True` (`?api_key=...` allow karne ke liye)
- `MULTI_TOKEN1`, `MULTI_TOKEN2`, ... *(Optional)*: Extra helper bot tokens for faster parallel streaming & lower TTFB.
