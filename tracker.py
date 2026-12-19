"""Amazon used-offer tracker: avvisa su Telegram se compare un'offerta
"Usato - Come nuovo" (o "Eccellente") per l'ASIN indicato.

Variabili d'ambiente:
  ASIN               obbligatoria
  TELEGRAM_TOKEN     obbligatoria (da @BotFather)
  TELEGRAM_CHAT_ID   obbligatoria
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
LOOP_SECONDS = int(os.environ.get("LOOP_SECONDS", "270"))
INTERVAL = int(os.environ.get("INTERVAL_SECONDS", "40"))

# Condizioni accettate, confrontate col titolo dell'offerta (minuscolo)
WANTED = re.compile(r"come nuovo|eccellente")

URL = (
    f"https://{DOMAIN}/gp/product/ajax/aodAjaxMain/ref=dp_aod_ALL_mbc"
    f"?asin={ASIN}&pc=dp&experienceId=aodAjaxMain"
)
PRODUCT_URL = f"https://{DOMAIN}/dp/{ASIN}"

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "it-IT,it;q=0.9,en;q=0.5",
    "Accept": "text/html,*/*;q=0.8",
    "Referer": PRODUCT_URL,
}


class Blocked(Exception):
    pass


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
        price = block.select_one(".a-price .a-offscreen")
        seller = block.select_one("#aod-offer-soldBy a, #aod-offer-soldBy span.a-size-small")
        offers.append(
            {
                "condition": condition,
                "price": price.get_text(strip=True) if price else "?",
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

            # Heartbeat giornaliero (~08:00 ora italiana in inverno)
            if first and now.hour == 7 and now.minute < 5:
                notify(f"✅ Tracker attivo. Offerte lette ora: {len(offers)}")

            for o in offers:
                key = (o["condition"], o["price"], o["seller"])
                if WANTED.search(o["condition"].lower()) and key not in seen:
                    seen.add(key)
                    notify(
                        f"🔔 {o['condition']}\n"
                        f"Prezzo: {o['price']}\n"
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
