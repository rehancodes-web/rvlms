"""Webhook server. Run with:  uvicorn app.main:create_app --factory --port 8000"""
import json
import logging

from fastapi import BackgroundTasks, FastAPI, HTTPException, Query, Request
from fastapi.responses import PlainTextResponse

from .bot import Bot
from .config import Settings
from .db import Database
from .whatsapp import make_sender, parse_inbound, valid_signature

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("parent_connect")


def create_app(settings: Settings | None = None, db: Database | None = None, sender=None) -> FastAPI:
    settings = settings or Settings()
    db = db or Database(settings.db_path)
    sender = sender or make_sender(settings)
    bot = Bot(db, sender, settings)

    if not settings.app_secret:
        log.warning("WA_APP_SECRET is not set: webhook signatures are NOT checked. Set it before going live.")
    if settings.dry_run:
        log.warning("DRY_RUN=1: replies are printed here, not sent to WhatsApp.")

    app = FastAPI(title="Parent Connect")
    app.state.bot = bot

    @app.get("/health")
    def health():
        return {"ok": True}

    @app.get("/webhook")
    def verify(mode: str = Query(None, alias="hub.mode"),
               token: str = Query(None, alias="hub.verify_token"),
               challenge: str = Query(None, alias="hub.challenge")):
        """Meta calls this once when you save the webhook URL."""
        if mode == "subscribe" and settings.verify_token and token == settings.verify_token:
            return PlainTextResponse(challenge or "")
        raise HTTPException(status_code=403, detail="Verification failed")

    def process(wa_phone: str, text, choice):
        try:
            bot.handle(wa_phone, text=text, choice=choice)
        except Exception:  # never let one bad message kill the worker
            log.exception("Failed handling message from %s", wa_phone)

    @app.post("/webhook")
    async def receive(request: Request, background: BackgroundTasks):
        raw = await request.body()
        if settings.app_secret and not valid_signature(raw, request.headers.get("X-Hub-Signature-256"),
                                                       settings.app_secret):
            raise HTTPException(status_code=403, detail="Bad signature")
        try:
            payload = json.loads(raw or b"{}")
        except json.JSONDecodeError:
            raise HTTPException(status_code=400, detail="Invalid JSON")

        # Reply 200 fast; Meta retries if we're slow, so do the work in the background.
        for msg in parse_inbound(payload):
            if db.mark_processed(msg.msg_id):
                background.add_task(process, msg.wa_phone, msg.text, msg.choice)
        return {"ok": True}

    return app
