"""Talking to WhatsApp: parsing incoming webhooks and sending messages."""
import hashlib
import hmac
import logging
from dataclasses import dataclass

import httpx

log = logging.getLogger("parent_connect.whatsapp")


@dataclass
class Inbound:
    wa_phone: str
    msg_id: str
    text: str | None
    choice: str | None  # id of a tapped list row / button


def parse_inbound(payload: dict) -> list[Inbound]:
    """Pull user messages out of a Meta webhook payload. Delivery/read statuses are ignored."""
    out = []
    for entry in payload.get("entry") or []:
        for change in entry.get("changes") or []:
            for m in (change.get("value") or {}).get("messages") or []:
                kind = m.get("type")
                text = choice = None
                if kind == "text":
                    text = m.get("text", {}).get("body", "")
                elif kind == "interactive":
                    i = m.get("interactive", {})
                    reply = i.get("list_reply") or i.get("button_reply") or {}
                    choice, text = reply.get("id"), reply.get("title")
                elif kind == "button":  # quick-reply button on a template
                    b = m.get("button", {})
                    choice, text = b.get("payload"), b.get("text")
                else:
                    text = ""  # images, voice notes etc. -> just show the menu
                if m.get("from") and m.get("id"):
                    out.append(Inbound(m["from"], m["id"], text, choice))
    return out


def valid_signature(raw_body: bytes, header: str | None, app_secret: str) -> bool:
    if not header or not header.startswith("sha256="):
        return False
    expected = hmac.new(app_secret.encode(), raw_body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, header.removeprefix("sha256="))


def _clip(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 1] + "…"


class BaseSender:
    """Builds WhatsApp Cloud API payloads. Subclasses decide where they go."""

    def deliver(self, payload: dict):
        raise NotImplementedError

    def _base(self, to: str) -> dict:
        return {"messaging_product": "whatsapp", "recipient_type": "individual", "to": to}

    def send_text(self, to: str, body: str):
        self.deliver({**self._base(to), "type": "text", "text": {"body": _clip(body, 4096), "preview_url": False}})

    def send_buttons(self, to: str, body: str, buttons: list[tuple[str, str]]):
        """Up to 3 reply buttons: [(id, title<=20 chars)]."""
        self.deliver({**self._base(to), "type": "interactive", "interactive": {
            "type": "button",
            "body": {"text": _clip(body, 1024)},
            "action": {"buttons": [{"type": "reply", "reply": {"id": i, "title": _clip(t, 20)}}
                                   for i, t in buttons[:3]]},
        }})

    def send_list(self, to: str, body: str, button: str, rows: list[tuple[str, str, str]]):
        """Up to 10 rows: [(id, title<=24, description<=72)]."""
        self.deliver({**self._base(to), "type": "interactive", "interactive": {
            "type": "list",
            "body": {"text": _clip(body, 1024)},
            "action": {"button": _clip(button, 20), "sections": [{
                "title": "Options",
                "rows": [{"id": i, "title": _clip(t, 24), "description": _clip(d, 72)} for i, t, d in rows[:10]],
            }]},
        }})

    def send_template(self, to: str, name: str, lang: str, params: list[str]):
        template = {"name": name, "language": {"code": lang}}
        if params:
            template["components"] = [{"type": "body",
                                       "parameters": [{"type": "text", "text": p} for p in params]}]
        self.deliver({**self._base(to), "type": "template", "template": template})


class MetaSender(BaseSender):
    def __init__(self, access_token: str, phone_number_id: str, api_version: str = "v23.0"):
        if not access_token or not phone_number_id:
            raise ValueError("WA_ACCESS_TOKEN and WA_PHONE_NUMBER_ID must be set (or use DRY_RUN=1)")
        self.url = f"https://graph.facebook.com/{api_version}/{phone_number_id}/messages"
        self.client = httpx.Client(timeout=15, headers={"Authorization": f"Bearer {access_token}"})

    def deliver(self, payload: dict):
        r = self.client.post(self.url, json=payload)
        if r.status_code >= 400:
            log.error("WhatsApp API error %s for %s: %s", r.status_code, payload.get("to"), r.text)
            r.raise_for_status()
        return r.json()


class RecordingSender(BaseSender):
    """Keeps sent messages in memory (tests) and optionally prints them (dry run / simulator)."""

    def __init__(self, echo: bool = False):
        self.sent: list[dict] = []
        self.echo = echo

    def deliver(self, payload: dict):
        self.sent.append(payload)
        if self.echo:
            safe_print(f"\n--> to {payload['to']}\n{render(payload)}")

    def texts_to(self, to: str) -> list[str]:
        return [render(p) for p in self.sent if p["to"] == to]


def safe_print(text: str):
    """print() that won't crash on emoji in an old Windows console."""
    try:
        print(text, flush=True)
    except UnicodeEncodeError:
        print(text.encode("ascii", "replace").decode(), flush=True)


def render(p: dict) -> str:
    """Human-readable version of a payload, for the console."""
    kind = p["type"]
    if kind == "text":
        return p["text"]["body"]
    if kind == "template":
        params = [x["text"] for c in p["template"].get("components", []) for x in c["parameters"]]
        return f"[template {p['template']['name']}] {params}"
    i = p["interactive"]
    lines = [i["body"]["text"]]
    if i["type"] == "button":
        lines += [f"  [{b['reply']['title']}]  (reply: {b['reply']['id']})" for b in i["action"]["buttons"]]
    else:
        lines.append(f"  ☰ {i['action']['button']}")
        for row in i["action"]["sections"][0]["rows"]:
            lines.append(f"    • {row['title']} — {row['description']}  (reply: {row['id']})")
    return "\n".join(lines)


def make_sender(settings) -> BaseSender:
    if settings.dry_run:
        return RecordingSender(echo=True)
    return MetaSender(settings.access_token, settings.phone_number_id, settings.api_version)
