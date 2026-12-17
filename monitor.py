#!/usr/bin/env python3
"""
Deal monitor for pawn-shop websites.

Checks the category pages listed in config.json, remembers every product it
has seen in state.json, and sends a Telegram message when a new product shows
up and it costs at least the category's min_price.

Run:  python monitor.py          normal run
      python monitor.py --test   only print what was found, no alerts, no saving
"""
import html
import json
import os
import re
import sys
import time
from datetime import date, datetime
from zoneinfo import ZoneInfo

import requests
from bs4 import BeautifulSoup, NavigableString
from urllib.parse import urljoin

HERE = os.path.dirname(os.path.abspath(__file__))
CONFIG_FILE = os.path.join(HERE, "config.json")
STATE_FILE = os.path.join(HERE, "state.json")

HEADERS = {
    "User-Agent": "Mozilla/5.0 (compatible; personal-deal-monitor/1.0)",
    "Accept-Language": "bg,en;q=0.8",
}
DELAY_BETWEEN_PAGES = 1.5      # seconds, be polite to the shops
FORGET_AFTER_DAYS = 60         # drop items from memory not seen for this long

TEST_MODE = "--test" in sys.argv
LOCAL_TZ = ZoneInfo("Europe/Sofia")
NOW = datetime.now(LOCAL_TZ)
TODAY = NOW.date().isoformat()


# ---------------------------------------------------------------- helpers

PRICE_RE = re.compile(r"(\d{1,3}(?:[ \u00a0\u202f.]\d{3})+|\d+)(?:,(\d{1,2}))?\s*€")


def eur_from_text(text):
    """'1 349,00 €' -> 1349.0, '332,34 €' -> 332.34. None if no € price."""
    m = PRICE_RE.search(text or "")
    if not m:
        return None
    whole = re.sub(r"[ \u00a0\u202f.]", "", m.group(1))
    cents = (m.group(2) or "0").ljust(2, "0")
    return float(f"{whole}.{cents}")


def is_bot_check(resp_text):
    t = resp_text[:5000].lower()
    return ("one moment, please" in t
            or "request is being verified" in t
            or "sgcaptcha" in t
            or "cf-challenge" in t)


def clean(s):
    return re.sub(r"\s+", " ", s or "").strip()


# ---------------------------------------------------------------- parsers

def parse_zkdoverie(soup, base_url, cat):
    """shop.zkdoverie.com – price looks like <strong>91<sup>52</sup></strong>€"""
    items = {}
    for a in soup.select('a[href*="itemId="]'):
        m = re.search(r"itemId=(\d+)", a.get("href", ""))
        if not m or m.group(1) in items:
            continue
        pid = m.group(1)

        heading = a.find(["h5", "h4", "h3", "h2"])
        img = a.find("img")
        title = clean(heading.get_text(" ")) if heading else clean(img.get("alt") if img else a.get_text(" "))

        price = None
        strongs = a.find_all("strong")
        for st in strongs:
            nxt = st.next_sibling
            nxt_text = nxt if isinstance(nxt, NavigableString) else (nxt.get_text() if nxt else "")
            if "€" in nxt_text or "€" in st.get_text():
                price = _strong_price(st)
                break
        if price is None and strongs:          # fallback: first price shown is €
            price = _strong_price(strongs[0])
        if price is None:
            price = eur_from_text(a.get_text(" "))

        items[pid] = {
            "title": title,
            "price": price,
            "url": urljoin(base_url, a["href"]),
            "note": "ЗАПАЗЕНО (reserved)" if "ЗАПАЗЕНО" in a.get_text() else "",
        }
    return items


def _strong_price(st):
    whole = "".join(s for s in st.find_all(string=True, recursive=False))
    whole = re.sub(r"\D", "", whole)
    sup = st.find("sup")
    cents = re.sub(r"\D", "", sup.get_text()) if sup else "0"
    if not whole:
        return None
    return float(f"{whole}.{(cents or '0')[:2].ljust(2, '0')}")


def parse_generic(soup, base_url, cat):
    """Works for lihvari.com and zalojna24.bg (PrestaShop).

    Finds every link whose URL matches the category's id_pattern, then walks up
    to the smallest block that also contains a € price (the product card).
    """
    id_re = re.compile(cat["id_pattern"])
    items = {}
    for a in soup.find_all("a", href=True):
        m = id_re.search(a["href"])
        if not m:
            continue
        pid = m.group(1)
        if pid in items and items[pid]["price"] is not None:
            continue

        card = a
        for _ in range(6):
            if card.find(string=re.compile("€")):
                break
            parent = card.parent
            if parent is None:
                break
            ids_inside = {id_re.search(x["href"]).group(1)
                          for x in parent.find_all("a", href=True) if id_re.search(x["href"])}
            if len(ids_inside) > 1:        # went too far: now holds several products
                break
            card = parent

        price_el = card.find(class_="price")
        price = eur_from_text(price_el.get_text(" ")) if price_el else None
        if price is None:
            for s in card.find_all(string=re.compile("€")):
                price = eur_from_text(s)
                if price is not None:
                    break

        heading = card.find(["h1", "h2", "h3", "h4", "h5", "h6"])
        img = card.find("img")
        if heading and clean(heading.get_text(" ")):
            title = clean(heading.get_text(" "))
        elif img is not None and img.get("alt"):
            title = clean(img["alt"])
        else:
            title = clean(a.get_text(" "))[:120]

        items[pid] = {"title": title, "price": price,
                      "url": urljoin(base_url, a["href"]), "note": ""}
    return items


PARSERS = {"zkdoverie": parse_zkdoverie, "generic": parse_generic}


# ---------------------------------------------------------------- fetching

class BlockedError(Exception):
    pass


def fetch(session, url):
    r = session.get(url, headers=HEADERS, timeout=30)
    if is_bot_check(r.text):
        raise BlockedError(url)
    r.raise_for_status()
    return r.text


def scrape_category(session, cat):
    """Returns (items, complete). complete=False if a page failed midway."""
    found = {}
    parser = PARSERS[cat.get("parser", "generic")]
    url_tpl = cat["url"]
    paged = "{page}" in url_tpl
    first = cat.get("first_page", 1)
    pages = range(first, first + cat.get("max_pages", 30)) if paged else [None]

    for i, page in enumerate(pages):
        url = url_tpl.format(page=page) if paged else url_tpl
        if i:
            time.sleep(DELAY_BETWEEN_PAGES)
        try:
            text = fetch(session, url)
        except BlockedError:
            raise
        except Exception as e:
            print(f"  ! {url}: {e}")
            return found, False
        page_items = parser(BeautifulSoup(text, "html.parser"), url, cat)
        new_here = {k: v for k, v in page_items.items() if k not in found}
        if not new_here:                    # empty page or repeat of last page = end
            break
        found.update(new_here)
    return found, True


# ---------------------------------------------------------------- telegram

def send_telegram(text):
    token = os.environ.get("TELEGRAM_TOKEN")
    chat = os.environ.get("TELEGRAM_CHAT_ID")
    if TEST_MODE or not token or not chat:
        print("[telegram]\n" + re.sub(r"<[^>]+>", "", text) + "\n")
        return
    for attempt in range(3):
        try:
            r = requests.post(
                f"https://api.telegram.org/bot{token}/sendMessage",
                data={"chat_id": chat, "text": text, "parse_mode": "HTML"},
                timeout=20,
            )
            if r.status_code == 429:
                time.sleep(r.json().get("parameters", {}).get("retry_after", 5))
                continue
            if not r.ok:
                print("Telegram error:", r.status_code, r.text[:200])
            return
        except Exception as e:
            print("Telegram error:", e)
            time.sleep(3)


def format_alert(kind, cat, item, old_price=None):
    e = html.escape
    price = f"{item['price']:.2f} €" if item["price"] is not None else "price ?"
    head = "🆕 New" if kind == "new" else "📉 Price drop"
    line = f"{head} · <b>{e(cat['name'])}</b>\n<a href=\"{e(item['url'])}\">{e(item['title'])}</a>\n💶 {price}"
    if old_price is not None:
        line += f" (was {old_price:.2f} €)"
    if item.get("note"):
        line += f"\n⚠️ {e(item['note'])}"
    return line


def send_alerts(alerts):
    if not alerts:
        return
    if len(alerts) == 1:
        send_telegram(alerts[0])
        return
    chunk = f"🔔 {len(alerts)} new deals\n\n"
    for a in alerts:
        if len(chunk) + len(a) > 3800:
            send_telegram(chunk)
            time.sleep(0.5)
            chunk = ""
        chunk += a + "\n\n"
    if chunk.strip():
        send_telegram(chunk)


# ---------------------------------------------------------------- main

def load_json(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return default


def main():
    config = load_json(CONFIG_FILE, None)
    if not config:
        sys.exit("config.json missing or invalid")
    state = load_json(STATE_FILE, {})
    seen = state.setdefault("items", {})
    initialized = set(state.setdefault("initialized", []))
    warned = state.setdefault("warned", {})        # site/category -> date of last warning
    daily_done = state.setdefault("daily_done", {})  # daily category -> date it last ran

    session = requests.Session()
    alerts, started = [], []
    blocked_sites = set()

    for cat in config["categories"]:
        site = cat["site"]
        name = cat["name"]
        min_price = cat.get("min_price", 0) or 0
        print(f"- {name}")
        # "check": "daily" categories run once a day, on the first run after midnight (Sofia time)
        if cat.get("check") == "daily" and not TEST_MODE:
            if daily_done.get(name) == TODAY:
                print("  skipped (daily check already done today)")
                continue
        if site in blocked_sites:
            print("  skipped (site is blocking)")
            continue
        try:
            items, complete = scrape_category(session, cat)
        except BlockedError:
            blocked_sites.add(site)
            print("  ! blocked by the site's bot check")
            if warned.get(site) != TODAY:
                send_telegram(f"⚠️ <b>{html.escape(site)}</b> is showing a bot check to the "
                              "monitor, so its categories can't be checked right now. "
                              "(You'll get this at most once a day.)")
                warned[site] = TODAY
            continue

        print(f"  {len(items)} products found" + ("" if complete else " (incomplete)"))
        if TEST_MODE:
            for pid, it in list(items.items())[:10]:
                p = f"{it['price']:.2f} €" if it["price"] is not None else "?"
                print(f"    {pid:>9}  {p:>11}  {it['title'][:60]}")
            continue

        if not items:
            if warned.get(name) != TODAY:
                send_telegram(f"⚠️ Found 0 products in <b>{html.escape(name)}</b>. "
                              "The category may be empty or the site layout changed.")
                warned[name] = TODAY
            continue

        first_run = name not in initialized
        if cat.get("check") == "daily" and complete:
            daily_done[name] = TODAY
        for pid, it in items.items():
            key = f"{site}:{pid}"
            old = seen.get(key)
            price_ok = it["price"] is None or it["price"] >= min_price
            if old is None and not first_run and price_ok:
                alerts.append(format_alert("new", cat, it))
            seen[key] = {"title": it["title"], "price": it["price"], "last_seen": TODAY}

        if first_run and complete:
            initialized.add(name)
            started.append(f"{name}: {len(items)}")

    if TEST_MODE:
        return

    if started:
        send_telegram("✅ Monitoring started. Current products saved (no alerts for these):\n"
                      + "\n".join(html.escape(s) for s in started))
    send_alerts(alerts)
    print(f"{len(alerts)} alert(s) sent")

    # forget items not seen for a long time
    cutoff = date.fromordinal(NOW.date().toordinal() - FORGET_AFTER_DAYS).isoformat()
    for k in [k for k, v in seen.items() if v.get("last_seen", TODAY) < cutoff]:
        del seen[k]

    state["initialized"] = sorted(initialized)
    with open(STATE_FILE, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=1, sort_keys=True)


if __name__ == "__main__":
    main()
