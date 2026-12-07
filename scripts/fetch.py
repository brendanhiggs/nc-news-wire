"""Collect recent headlines from every outlet in feeds.csv and write site/data/*.json.

Run: python scripts/fetch.py
Env:
  PREVIOUS_URL  base URL of the live site (e.g. https://user.github.io/nc-news-feed/)
                used to carry over earlier items and the feed-discovery cache.
  KEEP_DAYS     how many days of headlines to keep (default 7)
  WORKERS       parallel requests (default 16)
"""
import csv, json, os, re, sys, time, hashlib, datetime as dt
from concurrent.futures import ThreadPoolExecutor, as_completed
from urllib.parse import urljoin, urlparse

import requests, feedparser
from bs4 import BeautifulSoup

sys.path.insert(0, os.path.dirname(__file__))
from patterns import POL, SPT, NAT, STA, NATP, SPTP, OPP, STP, POLP

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "site", "data")
KEEP_DAYS = int(os.environ.get("KEEP_DAYS", 7))
WORKERS = int(os.environ.get("WORKERS", 16))
PREVIOUS_URL = os.environ.get("PREVIOUS_URL", "").rstrip("/")
REDISCOVER_DAYS = 7
PER_OUTLET = 25
UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0 Safari/537.36 NCNewsFeed/1.0")
HEAD = {"User-Agent": UA, "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8"}

NOW = dt.datetime.now(dt.timezone.utc)
CUTOFF = NOW - dt.timedelta(days=KEEP_DAYS)

# Paths and titles that are not news.
JUNK_PATH = re.compile(r"/(obituar\w*|online_features|sponsored|press_releases|classifieds|e-?edition|"
                       r"newsletters?|signup|subscribe|contests?|advertis|jobs|horoscope|puzzles|games|"
                       r"tag|tags|author|authors|category|categories|topics?|search|page/\d|about|contact|"
                       r"privacy|terms|login|register|account|calendar|events?|weather/radar|watch-live|live-video)(/|$)", re.I)
JUNK_TITLE = re.compile(r"^(read more|continue reading|more|view all|see all|load more|subscribe|sign in|"
                        r"log in|menu|home|next|previous|share|comments?)$|sign up for|newsletter|mugshots", re.I)
STATE_LEAD = re.compile(r"^(carolina del norte|estatal|north carolina|n\.c\.|nc|nc's|statewide|general assembly|"
                        r"ncga|legislat|lawmakers|stein|berger|destin hall|jeff jackson|governor|gov\.)", re.I)
# Sports phrases strong enough to win over politics words like "vote" or "council".
SPORTY = re.compile(r"\b(athletes? of the week|players? of the week|all-(conference|state|area|county)|"
                    r"high school (football|basketball|baseball|softball|soccer|volleyball|wrestling|sports)|"
                    r"state championship|nchsaa|bowl game|playoff|signing day|commits? to|head coach)\b", re.I)
BLOX_RSS = "/search/?f=rss&t=article&l=50&s=start_time&sd=desc"
FALLBACKS = ["/feed/", "/rss", "/feed", "/rss.xml", "/feed.xml", "/index.rss"]

session = requests.Session()
session.headers.update(HEAD)


def classify(title, url, home_words, default_scope):
    """Return LP/SP/NP (local/state/national politics), LN/SN/NN (news), SPT or OP."""
    path = urlparse(url).path
    if OPP.search(path) or re.match(r"^(opinion|editorial|letter|column|commentary)\s*[:|-]", title, re.I):
        return "OP"
    if SPTP.search(path) or SPORTY.search(title) or (SPT.search(title) and not POL.search(title)):
        return "SPT"
    pol = bool(POL.search(title) or re.search(r"\bICE\b", title) or POLP.search(path))
    local = any(w and re.search(r"\b" + re.escape(w) + r"\b", title, re.I) for w in home_words)
    if NATP.search(path):
        g = "N"
    elif local:
        g = "L"
    elif STP.search(path):
        g = "S"
    else:
        sm, nm = STA.search(title), NAT.search(title)
        if nm and not (sm and STATE_LEAD.match(sm.group(0))):
            g = "N"
        elif sm:
            g = "S"
        else:
            g = "S" if default_scope == "state" else "L"
    return g + ("P" if pol else "N")


def get(url, timeout=20):
    r = session.get(url, timeout=timeout, allow_redirects=True)
    if r.status_code >= 400:
        raise requests.HTTPError(f"HTTP {r.status_code}")
    return r


def parse_feed(url):
    r = get(url)
    head = r.content[:3000].decode("utf-8", "ignore").lower()
    if not re.search(r"<(rss|feed|rdf)[\s>]", head):
        return None
    f = feedparser.parse(r.content)
    return f.entries or None


def discover(outlet):
    """Find a working feed URL; returns (feed_url or '', homepage_html or None)."""
    base = outlet["url"]
    html = None
    cands = []
    if outlet.get("feed"):
        cands.append(outlet["feed"])
    try:
        r = get(base)
        html = r.text
        base = r.url
        soup = BeautifulSoup(html, "html.parser")
        for l in soup.select('link[rel="alternate"]'):
            t = (l.get("type") or "").lower()
            if ("rss" in t or "atom" in t) and l.get("href") and "comment" not in l["href"].lower():
                cands.append(urljoin(base, l["href"]))
        if "tncms" in html or "bloximages" in html:
            cands.insert(0, urljoin(base, BLOX_RSS))
    except Exception:
        pass
    cands += [urljoin(base, p) for p in FALLBACKS]
    seen = set()
    for c in cands:
        if c in seen:
            continue
        seen.add(c)
        try:
            if parse_feed(c):
                return c, html
        except Exception:
            continue
    return "", html


def entry_time(e):
    for k in ("published_parsed", "updated_parsed", "created_parsed"):
        t = e.get(k)
        if t:
            try:
                return dt.datetime(*t[:6], tzinfo=dt.timezone.utc)
            except Exception:
                pass
    return None


def clean(s):
    s = BeautifulSoup(s or "", "html.parser").get_text(" ")
    return re.sub(r"\s+", " ", s).strip()


def norm_link(u):
    p = urlparse(u)
    q = "&".join(x for x in p.query.split("&") if x and not x.startswith(("utm_", "shem=", "fbclid")))
    return p._replace(query=q, fragment="").geturl()


def from_feed(outlet, feed_url):
    entries = parse_feed(feed_url) or []
    out = []
    for e in entries[:60]:
        title, link = clean(e.get("title")), e.get("link") or ""
        if not title or not link:
            continue
        link = norm_link(urljoin(feed_url, link))
        out.append({"t": title, "u": link, "d": entry_time(e)})
    return out


def from_homepage(outlet, html, base):
    soup = BeautifulSoup(html, "html.parser")
    host = urlparse(base).hostname or ""
    site = ".".join(host.replace("www.", "").split(".")[-2:])
    sel = ("h1 a,h2 a,h3 a,h4 a,a h1,a h2,a h3,a h4,[class*=title] a,[class*=headline] a,"
           "[class*=Headline] a,a[class*=title],a[class*=headline],[data-testid*=title] a")
    out, seen = [], set()
    for el in soup.select(sel):
        a = el if el.name == "a" else (el.find_parent("a") or el.find("a"))
        if not a or not a.get("href"):
            continue
        link = norm_link(urljoin(base, a["href"]))
        p = urlparse(link)
        if not (p.hostname or "").endswith(site) or len(p.path) < 8:
            continue
        title = re.sub(r"\s*\d+ MIN READ$", "", clean(el.get_text(" ")), flags=re.I)
        if not (22 <= len(title) <= 220 and len(title.split()) >= 4) or JUNK_TITLE.search(title):
            continue
        k = title.lower()[:60]
        if k in seen:
            continue
        seen.add(k)
        out.append({"t": title, "u": link, "d": None})
        if len(out) >= 15:
            break
    return out


def collect(outlet, cache):
    oid = outlet["id"]
    c = cache.get(oid, {})
    status = {"id": oid, "ok": False, "mode": "", "n": 0, "err": ""}
    try:
        feed_url, html = c.get("feed", ""), None
        stale = (time.time() - c.get("checked", 0)) > REDISCOVER_DAYS * 86400
        if not feed_url or stale:
            feed_url, html = discover(outlet)
            cache[oid] = {"feed": feed_url, "checked": time.time()}
        items = []
        if feed_url:
            try:
                items = from_feed(outlet, feed_url)
                status["mode"] = "feed"
            except Exception:
                cache[oid] = {"feed": "", "checked": 0}
        if not items:
            if html is None:
                r = get(outlet["url"])
                html, base = r.text, r.url
            else:
                base = outlet["url"]
            items = from_homepage(outlet, html, base)
            status["mode"] = "homepage"
        home = [x.lower() for x in (outlet["place"], outlet["county"]) if x and outlet["region"] != "Statewide"]
        keep = []
        for it in items:
            if JUNK_PATH.search(urlparse(it["u"]).path) or JUNK_TITLE.search(it["t"]):
                continue
            if it["d"] and it["d"] < CUTOFF:
                continue
            if it["d"] and it["d"] > NOW + dt.timedelta(hours=6):
                it["d"] = NOW
            it["c"] = classify(it["t"], it["u"], home, outlet["scope"])
            keep.append(it)
        keep = keep[:PER_OUTLET]
        status.update(ok=True, n=len(keep))
        return keep, status
    except Exception as e:
        status["err"] = str(e)[:120]
        return [], status


def load_previous(name):
    local = os.path.join(OUT, name)
    if PREVIOUS_URL:
        try:
            return requests.get(f"{PREVIOUS_URL}/data/{name}", timeout=30, headers=HEAD).json()
        except Exception:
            pass
    if os.path.exists(local):
        with open(local) as f:
            return json.load(f)
    return None


def main():
    with open(os.path.join(ROOT, "feeds.csv"), newline="") as f:
        outlets = list(csv.DictReader(f))
    os.makedirs(OUT, exist_ok=True)
    cache = load_previous("feed_cache.json") or {}
    prev = load_previous("items.json") or {"items": []}
    prev_by_link = {it["u"]: it for it in prev.get("items", [])}

    results, statuses = [], []
    with ThreadPoolExecutor(WORKERS) as ex:
        futs = {ex.submit(collect, o, cache): o for o in outlets}
        for fu in as_completed(futs):
            o = futs[fu]
            items, st = fu.result()
            statuses.append(st)
            for it in items:
                old = prev_by_link.get(it["u"])
                first_seen = old["s"] if old else NOW.isoformat(timespec="minutes")
                when = it["d"].isoformat(timespec="minutes") if it["d"] else (old["p"] if old else first_seen)
                results.append({"o": int(o["id"]), "t": it["t"][:220], "u": it["u"], "c": it["c"],
                                "p": when, "s": first_seen, "dated": bool(it["d"]) or bool(old and old.get("dated"))})

    # Keep earlier items from outlets that failed this run, so a blip doesn't empty the feed.
    failed = {int(s["id"]) for s in statuses if not s["ok"]}
    seen = {r["u"] for r in results}
    for it in prev.get("items", []):
        if it["o"] in failed and it["u"] not in seen and it["p"] >= CUTOFF.isoformat(timespec="minutes"):
            results.append(it)

    # Drop near-duplicate titles within the same outlet.
    out, keys = [], set()
    for r in sorted(results, key=lambda r: r["p"], reverse=True):
        k = (r["o"], re.sub(r"\W+", "", r["t"].lower())[:70])
        if k in keys:
            continue
        keys.add(k)
        out.append(r)

    meta = {"updated": NOW.isoformat(timespec="minutes"), "keep_days": KEEP_DAYS,
            "outlets_ok": sum(s["ok"] and s["n"] > 0 for s in statuses),
            "outlets_total": len(outlets), "items": len(out)}
    outlets_pub = [{k: o[k] for k in ("id", "name", "url", "group", "type", "region", "place", "county", "access")}
                   for o in outlets]
    for o in outlets_pub:
        o["id"] = int(o["id"])
    with open(os.path.join(OUT, "items.json"), "w") as f:
        json.dump({"meta": meta, "items": out}, f, ensure_ascii=False, separators=(",", ":"))
    with open(os.path.join(OUT, "outlets.json"), "w") as f:
        json.dump(outlets_pub, f, ensure_ascii=False, separators=(",", ":"))
    with open(os.path.join(OUT, "feed_cache.json"), "w") as f:
        json.dump(cache, f)
    with open(os.path.join(OUT, "status.json"), "w") as f:
        json.dump(sorted(statuses, key=lambda s: int(s["id"])), f)
    print(json.dumps(meta))
    bad = [s for s in statuses if not s["ok"]]
    print(f"{len(bad)} outlets failed:", ", ".join(f'{s["id"]}:{s["err"][:40]}' for s in bad[:40]))


if __name__ == "__main__":
    main()
