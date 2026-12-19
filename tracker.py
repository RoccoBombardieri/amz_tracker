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

USER_AGENTS = [
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 "
    "(KHTML, like Gecko) Version/17.4 Safari/605.1.15",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:125.0) Gecko/20100101 Firefox/125.0",
]

SELLER_LABELS = {"venditore", "venduto da", "sold by", "spedito da", "dispatches from"}
PRICE_IN_TEXT = re.compile(r"\d[\d.\s\u00a0]*,\d{2}\s*€|€\s*\d[\d.,\s\u00a0]*")


class Blocked(Exception):
    pass


def clean(text: str) -> str:
    """Comprime spazi, tab e a capo in un singolo spazio."""
    return " ".join(text.split())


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


def find_price(block) -> str:
    # 1) testo nascosto "a-offscreen" che contiene un importo in euro
    for el in block.select(".a-offscreen"):
        t = clean(el.get_text())
        if "€" in t or "EUR" in t:
            return t
    # 2) parte intera + decimali
    whole = block.select_one(".a-price-whole")
    if whole:
        frac = block.select_one(".a-price-fraction")
        w = clean(whole.get_text()).rstrip(",.")
        return f"{w},{clean(frac.get_text())} €" if frac else f"{w} €"
    # 3) ultima risorsa: cerca un importo nel testo del blocco
    m = PRICE_IN_TEXT.search(clean(block.get_text(" ")))
    return clean(m.group(0)) if m else ""


def find_seller(block) -> str:
    sold = block.select_one("#aod-offer-soldBy")
    if not sold:
        return "?"
    link = sold.select_one("a")
    if link and clean(link.get_text()):
        return clean(link.get_text())
    lines = [clean(x) for x in sold.get_text("\n").split("\n")]
    lines = [x for x in lines if x and x.lower() not in SELLER_LABELS]
    return lines[0] if lines else "?"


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


def new_session() -> requests.Session:
    s = requests.Session()
    s.headers.update(
        {
            "User-Agent": random.choice(USER_AGENTS),
            "Accept-Language": "it-IT,it;q=0.9,en;q=0.5",
            "Accept": "text/html,*/*;q=0.8",
        }
    )
    return s


def warm_up(session: requests.Session) -> None:
    """Visita la pagina prodotto come farebbe un browser, per ottenere i cookie."""
    try:
        r = session.get(f"https://{DOMAIN}/dp/{ASIN}", timeout=20)
        print(f"   warm-up pagina prodotto: HTTP {r.status_code}")
    except requests.RequestException as exc:
        print(f"   warm-up fallito: {exc}")


_snippet_printed = False


def fetch(session: requests.Session) -> str:
    global _snippet_printed
    resp = session.get(
        URL, headers={"Referer": f"https://{DOMAIN}/dp/{ASIN}"}, timeout=20
    )
    body = resp.text
    if resp.status_code != 200 or "captcha" in body.lower():
        if not _snippet_printed:  # una sola volta per run, serve per la diagnosi
            print("   inizio risposta di blocco:", clean(body)[:200])
            _snippet_printed = True
        raise Blocked(f"HTTP {resp.status_code}")
    return body


def parse_offers(html: str) -> list[dict]:
    soup = BeautifulSoup(html, "html.parser")
    offers = []
    for block in soup.select("#aod-pinned-offer, #aod-offer"):
        head = block.select_one("#aod-offer-heading")
        condition = clean(head.get_text(" ")) if head else ""
        price_text = find_price(block)
        if not condition and not price_text:
            continue  # blocco vuoto (segnaposto)
        offers.append(
            {
                "condition": condition,
                "price_text": price_text,
                "price": parse_price(price_text),
                "seller": find_seller(block),
                "html": str(block),
            }
        )
    return offers


def main() -> None:
    start = time.time()
    run_start = datetime.now(timezone.utc)
    # Messaggio "Tracker attivo" una volta al giorno (~08:00 ora italiana in inverno)
    heartbeat_due = run_start.hour == 7 and run_start.minute < 5
    seen: set[tuple] = set()
    successes = 0
    blocks_in_row = 0
    debug_printed = False
    session = new_session()
    warm_up(session)

    while True:
        now = datetime.now(timezone.utc)
        try:
            offers = parse_offers(fetch(session))
            successes += 1
            blocks_in_row = 0
            print(f"{now:%H:%M:%S} offerte lette: {len(offers)}")
            for o in offers:
                print(f"   {o['condition']!r} | {o['price_text']!r} | {o['seller']!r}")

            if heartbeat_due:
                notify(f"✅ Tracker attivo. Offerte lette ora: {len(offers)}")
                heartbeat_due = False

            for o in offers:
                if not WANTED.search(o["condition"].lower()):
                    continue
                if o["price"] is None and not debug_printed:
                    # Aiuta a capire come Amazon scrive il prezzo
                    print("   PREZZO NON LETTO, HTML dell'offerta:")
                    print(o["html"][:1500])
                    debug_printed = True
                # Se il prezzo non è leggibile avvisa comunque, per non perdere l'offerta
                if o["price"] is not None and o["price"] > MAX_PRICE:
                    continue
                key = (o["condition"], o["price_text"], o["seller"])
                if key in seen:
                    continue
                seen.add(key)
                price_line = o["price_text"] or "non letto"
                notify(
                    f"🔔 {o['condition']}\n"
                    f"Prezzo: {price_line}\n"
                    f"Venditore: {o['seller']}\n"
                    f"{PRODUCT_URL}"
                )
        except Blocked as exc:
            print(f"{now:%H:%M:%S} bloccato: {exc}")
            blocks_in_row += 1
            if blocks_in_row >= 2:  # riparte da una sessione pulita
                session = new_session()
                warm_up(session)
                blocks_in_row = 0
        except requests.RequestException as exc:
            print(f"{now:%H:%M:%S} errore di rete: {exc}")

        if time.time() - start + INTERVAL > LOOP_SECONDS:
            break
        time.sleep(max(5, INTERVAL + random.uniform(-5, 5)))

    # Avviso solo se TUTTI i controlli del run sono falliti, al massimo una volta all'ora
    if successes == 0 and run_start.minute < 5:
        notify("⚠️ Amazon sta bloccando tutte le richieste: il tracker è cieco.")


if __name__ == "__main__":
    main()
