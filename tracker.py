"""Amazon used-offer tracker: avvisa su Telegram se compare un'offerta
"Usato - Come nuovo" (o "Eccellente") sotto un prezzo massimo.

Variabili d'ambiente:
  ASIN               obbligatoria
  TELEGRAM_TOKEN     obbligatoria (da @BotFather)
  TELEGRAM_CHAT_ID   obbligatoria
  MAX_PRICE          prezzo massimo in euro (default 550)
  AMAZON_DOMAIN      default www.amazon.it
  LOOP_SECONDS       durata del ciclo di controllo (default 270)
  INTERVAL_SECONDS   pausa tra due controlli (default 40)
"""
import os
import random
import re
import time
from datetime import datetime, timezone

import requests
from bs4 import BeautifulSoup

ASIN = os.environ["ASIN"].strip()
DOMAIN = os.environ.get("AMAZON_DOMAIN", "www.amazon.it")
TG_TOKEN = os.environ["TELEGRAM_TOKEN"]
TG_CHAT = os.environ["TELEGRAM_CHAT_ID"]
MAX_PRICE = float(os.environ.get("MAX_PRICE", "550"))
LOOP_SECONDS = int(os.environ.get("LOOP_SECONDS", "270"))
INTERVAL = int(os.environ.get("INTERVAL_SECONDS", "40"))

# Condizioni accettate, confrontate col titolo dell'offerta (minuscolo)
WANTED = re.compile(r"come nuovo|eccellente|like new|excellent")

URL = (
    f"https://{DOMAIN}/gp/product/ajax/aodAjaxMain/ref=dp_aod_ALL_mbc"
    f"?asin={ASIN}&pc=dp&experienceId=aodAjaxMain"
)
# Il link nel messaggio apre direttamente il pannello con tutte le offerte
PRODUCT_URL = f"https://{DOMAIN}/dp/{ASIN}?aod=1"

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "it-IT,it;q=0.9,en;q=0.5",
    "Accept": "text/html,*/*;q=0.8",
    "Referer": f"https://{DOMAIN}/dp/{ASIN}",
}


class Blocked(Exception):
    pass


def parse_price(text: str):
    """'1.159,99 €' o '€1,159.99' -> 1159.99; None se non leggibile."""
    m = re.search(r"\d[\d.,\s\u00a0]*", text)
    if not m:
        return None
    s = m.group(0).replace("\u00a0", "").replace(" ", "").rstrip(".,")
    last = max(s.rfind(","), s.rfind("."))
    if last != -1 and len(s) - last - 1 in (1, 2):
        s = re.sub(r"[.,]", "", s[:last]) + "." + s[last + 1:]
    else:
        s = re.sub(r"[.,]", "", s)
    try:
        return float(s)
    except ValueError:
        return None


def notify(text: str) -> None:
    try:
        requests.post(
            f"https://api.telegram.org/bot{TG_TOKEN}/sendMessage",
            data={
                "chat_id": TG_CHAT,
                "text": text,
                "disable_web_page_preview": "true",
            },
            timeout=15,
        )
    except requests.RequestException as exc:
        print("Telegram error:", exc)


def fetch(session: requests.Session) -> str:
    resp = session.get(URL, headers=HEADERS, timeout=20)
    body = resp.text
    if resp.status_code != 200 or "captcha" in body.lower():
        raise Blocked(f"HTTP {resp.status_code}")
    return body


def parse_offers(html: str) -> list[dict]:
    soup = BeautifulSoup(html, "html.parser")
    offers = []
    for block in soup.select("#aod-pinned-offer, #aod-offer"):
        head = block.select_one("#aod-offer-heading")
        condition = head.get_text(" ", strip=True) if head else ""
        price_el = block.select_one(".a-price .a-offscreen")
        price_text = price_el.get_text(strip=True) if price_el else "?"
        seller = block.select_one("#aod-offer-soldBy a, #aod-offer-soldBy span.a-size-small")
        offers.append(
            {
                "condition": condition,
                "price_text": price_text,
                "price": parse_price(price_text),
                "seller": seller.get_text(strip=True) if seller else "?",
            }
        )
    return offers


def main() -> None:
    session = requests.Session()
    start = time.time()
    seen: set[tuple] = set()
    first = True

    while True:
        now = datetime.now(timezone.utc)
        try:
            offers = parse_offers(fetch(session))
            print(f"{now:%H:%M:%S} offerte lette: {len(offers)}")
            for o in offers:
                print(f"   {o['condition']!r} {o['price_text']} {o['seller']}")

            # Heartbeat giornaliero (~08:00 ora italiana in inverno)
            if first and now.hour == 7 and now.minute < 5:
                notify(f"✅ Tracker attivo. Offerte lette ora: {len(offers)}")

            for o in offers:
                if not WANTED.search(o["condition"].lower()):
                    continue
                # Se il prezzo non è leggibile avvisa comunque, per non perdere l'offerta
                if o["price"] is not None and o["price"] > MAX_PRICE:
                    continue
                key = (o["condition"], o["price_text"], o["seller"])
                if key in seen:
                    continue
                seen.add(key)
                notify(
                    f"🔔 {o['condition']}\n"
                    f"Prezzo: {o['price_text']}\n"
                    f"Venditore: {o['seller']}\n"
                    f"{PRODUCT_URL}"
                )
        except Blocked as exc:
            print(f"{now:%H:%M:%S} bloccato: {exc}")
            # Un solo avviso all'ora, per non intasare la chat
            if first and now.minute < 5:
                notify(f"⚠️ Amazon sta bloccando le richieste ({exc}).")
        except requests.RequestException as exc:
            print(f"{now:%H:%M:%S} errore di rete: {exc}")

        first = False
        if time.time() - start + INTERVAL > LOOP_SECONDS:
            break
        time.sleep(max(5, INTERVAL + random.uniform(-5, 5)))


if __name__ == "__main__":
    main()
