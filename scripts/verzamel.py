#!/usr/bin/env python3
"""Verzamelt elke vier weken 15 nieuwe artikelen voor CGA Signalen.

Alleen de Python-standaardbibliotheek; geen build-stap, geen API-sleutels.
Leest bronnen.json, haalt RSS-feeds en nieuwspagina's op, scoort op relevantie
voor de CGA-doelstellingen en schrijft het resultaat naar:
  - data/artikelen.json   (huidige selectie)
  - data/historie.json    (eerder aangeboden URL's, zodat elke ronde nieuw is)
  - index.html            (data wordt in het bestand zelf gezet: standalone)

Gebruik:  python3 scripts/verzamel.py [--forceer] [--droog]
"""
import datetime as dt
import email.utils
import html
import json
import re
import sys
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CONFIG = json.loads((ROOT / "bronnen.json").read_text(encoding="utf-8"))
UA = "cga-signalen-verzamelaar/1.0 (+https://www.contactgroepautomatisering.nl)"
NU = dt.datetime.now(dt.timezone.utc)
MAANDEN = {m: i + 1 for i, m in enumerate(
    "januari februari maart april mei juni juli augustus september oktober november december".split())}


def haal(url, timeout=25, maximum=3_000_000):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "*/*", "Accept-Language": "nl"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        ruw = r.read(maximum)
        cs = r.headers.get_content_charset() or "utf-8"
    return ruw.decode(cs, errors="replace").lstrip("﻿")


def tekst(s):
    """HTML/CDATA naar platte tekst."""
    if not s:
        return ""
    s = re.sub(r"<!\[CDATA\[(.*?)\]\]>", r"\1", s, flags=re.S)
    s = html.unescape(s)
    s = re.sub(r"<(script|style)\b.*?</\1>", " ", s, flags=re.S | re.I)
    s = re.sub(r"<[^>]+>", " ", s)
    s = html.unescape(s)
    return re.sub(r"\s+", " ", s).strip()


def datum(s):
    if not s:
        return None
    s = s.strip()
    try:
        d = email.utils.parsedate_to_datetime(s)
        return d if d.tzinfo else d.replace(tzinfo=dt.timezone.utc)
    except Exception:
        pass
    m = re.search(r"(20\d\d)-(\d\d)-(\d\d)", s)
    if m:
        return dt.datetime(int(m[1]), int(m[2]), int(m[3]), 12, tzinfo=dt.timezone.utc)
    m = re.search(r"(\d{1,2}) (%s) (20\d\d)" % "|".join(MAANDEN), s.lower())
    if m:
        return dt.datetime(int(m[3]), MAANDEN[m[2]], int(m[1]), 12, tzinfo=dt.timezone.utc)
    return None


def schoon_url(u):
    u = html.unescape(u.strip())
    p = urllib.parse.urlsplit(u)
    q = [(k, v) for k, v in urllib.parse.parse_qsl(p.query, keep_blank_values=True)
         if not k.startswith("utm_") and k != "channel"]
    return urllib.parse.urlunsplit((p.scheme, p.netloc, p.path, urllib.parse.urlencode(q), ""))


def sleutel(u):
    p = urllib.parse.urlsplit(u)
    return (p.netloc.lower().removeprefix("www.") + p.path.rstrip("/") + ("?" + p.query if p.query else "")).lower()


def veld(blok, naam):
    m = re.search(r"<%s\b[^>]*>(.*?)</%s>" % (naam, naam), blok, flags=re.S | re.I)
    return m.group(1).strip() if m else ""


def lees_rss(bron):
    items = []
    doc = haal(bron["url"])
    for blok in re.findall(r"<item\b.*?</item>|<entry\b.*?</entry>", doc, flags=re.S | re.I):
        link = tekst(veld(blok, "link"))
        if not link:
            m = re.search(r'<link[^>]+href="([^"]+)"', blok)
            link = m.group(1) if m else ""
        if not link.startswith("http"):
            continue
        beeld = ""
        m = re.search(r'<(?:enclosure|media:content|media:thumbnail)[^>]+url="([^"]+)"', blok)
        if m and re.search(r"\.(jpe?g|png|webp|gif)(\?|$)", m.group(1), re.I):
            beeld = html.unescape(m.group(1))
        items.append({
            "titel": tekst(veld(blok, "title")),
            "url": schoon_url(link),
            "samenvatting": tekst(veld(blok, "description") or veld(blok, "summary") or veld(blok, "content:encoded")),
            "datum": datum(tekst(veld(blok, "pubDate") or veld(blok, "published") or veld(blok, "updated") or veld(blok, "dc:date"))),
            "beeld": beeld,
        })
    return items


def lees_html(bron, maximum=8):
    """Nieuwspagina zonder feed: artikellinks zoeken en per artikel de metadata lezen."""
    doc = haal(bron["url"])
    if bron.get("kaart") and bron.get("kaart_bevat"):
        # overzichtspagina met kaarten: alleen de kaarten houden die bij het onderwerp horen (bijv. een sector)
        doc = " ".join(k for k in doc.split(bron["kaart"])[1:] if re.search(bron["kaart_bevat"], k, flags=re.S))
    urls = []
    for m in re.finditer(r'href="((?:https?://[^"/]+)?(?:%s))["?#]' % bron["patroon"], doc):
        u = schoon_url(urllib.parse.urljoin(bron["url"], m.group(1)))
        if u not in urls and sleutel(u) != sleutel(bron["url"]):
            urls.append(u)
    items = []
    for u in urls[:bron.get("max_ophalen", 4 if bron.get("deelnemer") else maximum)]:
        try:
            meta = pagina_meta(u)
        except Exception as e:
            print(f"    overgeslagen {u}: {e}")
            continue
        if meta["titel"]:
            items.append({"url": u, **meta})
    return items


def lees_sitemap(bron, maximum=8):
    """Site zonder feed en met een nieuwspagina die in de browser wordt opgebouwd: sitemap gebruiken."""
    doc = haal(bron["url"], maximum=20_000_000)
    oud = dt.datetime(2000, 1, 1, tzinfo=dt.timezone.utc)
    rijen = []
    for blok in re.findall(r"<url>.*?</url>", doc, flags=re.S):
        loc = tekst(veld(blok, "loc"))
        if not re.search(bron["patroon"], loc):
            continue
        # een jaartal in het pad (…/persbericht-2024/…) zegt meer dan de wijzigingsdatum van de pagina
        jaren = [int(j) for j in re.findall(r"(?<!\d)(20\d\d)(?!\d)", urllib.parse.urlsplit(loc).path)]
        if jaren and max(jaren) < (NU - dt.timedelta(days=CONFIG["max_leeftijd_dagen"])).year:
            continue
        d = datum(tekst(veld(blok, "news:publication_date") or veld(blok, "lastmod")))
        if not d:
            m = re.search(r"/(20\d\d)/(\d\d)/(\d\d)/", loc)
            d = datum("-".join(m.groups())) if m else None
        rijen.append((d or oud, schoon_url(loc), tekst(veld(blok, "news:title"))))
    rijen.sort(reverse=True)
    grens = NU - dt.timedelta(days=CONFIG["max_leeftijd_dagen"])
    items = []
    for d, u, titel in rijen[:bron.get("max_ophalen", maximum)]:
        if oud < d < grens:
            continue
        try:
            meta = pagina_meta(u)
        except Exception as e:
            if not bron.get("titel_uit_url"):
                print(f"    overgeslagen {u}: {e}")
                continue
            # de site weigert de artikelpagina: titel uit de sitemap of uit het adres afleiden
            slug = urllib.parse.unquote(urllib.parse.urlsplit(u).path.rstrip("/").rsplit("/", 1)[-1]).replace("-", " ")
            meta = {"titel": titel or slug[:1].upper() + slug[1:], "samenvatting": "", "datum": None, "beeld": ""}
        if meta["titel"]:
            meta["datum"] = meta["datum"] or (d if d > oud else None)
            items.append({"url": u, **meta})
    return items


def meta_tag(doc, *namen):
    for n in namen:
        for pat in (r'<meta[^>]+(?:property|name)=["\']%s["\'][^>]*content=["\']([^"\']*)["\']',
                    r'<meta[^>]+content=["\']([^"\']*)["\'][^>]*(?:property|name)=["\']%s["\']'):
            m = re.search(pat % re.escape(n), doc, flags=re.I)
            if m and m.group(1).strip():
                return html.unescape(m.group(1)).strip()
    return ""


def pagina_meta(url):
    doc = haal(url, timeout=20)
    titel = meta_tag(doc, "og:title", "twitter:title") or tekst(veld(doc, "h1")) or tekst(veld(doc, "title"))
    titel = re.split(r"\s+[|•]\s+", titel)[0].strip()
    d = datum(meta_tag(doc, "article:published_time", "DCTERMS.issued", "DCTERMS.available", "date", "og:updated_time"))
    if not d:
        m = re.search(r'<time[^>]+datetime="([^"]+)"', doc)
        d = datum(m.group(1)) if m else None
    if not d:
        m = re.search(r'"datePublished"\s*:\s*"([^"]+)"', doc)
        d = datum(m.group(1)) if m else None
    if not d:
        m = re.search(r"/(20\d\d)/(\d\d)/(\d\d)/", url)
        d = datum("-".join(m.groups())) if m else None
    if not d:
        romp = tekst(re.sub(r"<(header|nav|footer)\b.*?</\1>", " ", doc, flags=re.S | re.I))
        m = re.search(r"\b\d{1,2} (?:%s) 20\d\d\b" % "|".join(MAANDEN), romp.lower())
        d = datum(m.group(0)) if m else None
    if d and d > NU + dt.timedelta(days=1):
        d = None  # een datum in de toekomst komt uit de tekst van het artikel, niet van de publicatie
    beeld = meta_tag(doc, "og:image", "twitter:image")
    if beeld:
        beeld = urllib.parse.urljoin(url, beeld)
    sam = meta_tag(doc, "og:description", "description", "twitter:description")
    if len(sam) < 60:
        alineas = [tekst(p) for p in re.findall(r"<p\b[^>]*>(.*?)</p>", doc, flags=re.S | re.I)]
        alineas = [a for a in alineas if len(a) > 90 and "cookie" not in a.lower()]
        if alineas:
            sam = alineas[0]
    return {"titel": titel, "samenvatting": sam, "datum": d, "beeld": beeld}


def kort(s, maximum=340):
    """Inkorten op een zinsgrens, zoals de alinea's in de nieuwsbrief."""
    s = re.sub(r"\s*(Het bericht .* verscheen eerst op .*|Lees (meer|verder).{0,40}|\[…\]|\[\.\.\.\]|\.\.\.)\s*$", "", s).strip()
    if len(s) <= maximum:
        return s
    deel = s[:maximum]
    einde = max(deel.rfind(". "), deel.rfind("! "), deel.rfind("? "))
    if einde > maximum * 0.45:
        return deel[:einde + 1]
    return deel[:deel.rfind(" ")].rstrip(",;:") + "…"


def score(item, bron):
    t = " " + (item["titel"] + " . " + item["samenvatting"]).lower() + " "
    titel = " " + item["titel"].lower() + " "
    punten, labels = 0, []
    for woord, w in CONFIG["trefwoorden"].items():
        if woord.startswith("_"):
            continue
        if re.search(r"(?<![a-zà-ÿ0-9])%s(?![a-zà-ÿ0-9])" % re.escape(woord), t):
            punten += w * (1.5 if re.search(r"(?<![a-zà-ÿ0-9])%s(?![a-zà-ÿ0-9])" % re.escape(woord), titel) else 1)
            labels.append((w, woord))
    punten = min(punten, 30)  # één lang artikel mag niet alles overstemmen
    punten += bron.get("gewicht", 1) * 2
    leeftijd = (NU - item["datum"]).days if item["datum"] else CONFIG["voorkeur_leeftijd_dagen"]
    if leeftijd <= CONFIG["voorkeur_leeftijd_dagen"]:
        punten += 6 * (1 - leeftijd / CONFIG["voorkeur_leeftijd_dagen"]) + 4
    labels = [w for _, w in sorted(labels, reverse=True)][:4]
    return round(punten, 1), labels, bool(labels)


def verzamel_bron(bron):
    try:
        items = {"rss": lees_rss, "html": lees_html, "sitemap": lees_sitemap}[bron["type"]](bron)
        print(f"  {bron['naam']:<28} {len(items):>3} items")
        return bron, items
    except Exception as e:
        print(f"  {bron['naam']:<28} MISLUKT: {e}")
        return bron, None


def cyclus_actief():
    start = dt.date.fromisoformat(CONFIG["cyclus_startdatum"])
    weken = (dt.date.today() - start).days // 7
    return weken % CONFIG["cyclus_weken"] == 0


def volgende_ronde():
    start, stap = dt.date.fromisoformat(CONFIG["cyclus_startdatum"]), dt.timedelta(weeks=CONFIG["cyclus_weken"])
    d = start
    while d <= dt.date.today():
        d += stap
    return d


def main():
    forceer, droog = "--forceer" in sys.argv, "--droog" in sys.argv
    alleen_deelnemers = "--alleen-deelnemers" in sys.argv  # huidige ronde laten staan, alleen deelnemersnieuws verversen
    forceer = forceer or alleen_deelnemers
    if not forceer and not cyclus_actief():
        print("Geen verzamelweek (cyclus van %d weken); gebruik --forceer om toch te draaien." % CONFIG["cyclus_weken"])
        return
    pad_hist = ROOT / "data" / "historie.json"
    historie = json.loads(pad_hist.read_text(encoding="utf-8")) if pad_hist.exists() else {}
    grens = NU - dt.timedelta(days=CONFIG["max_leeftijd_dagen"])
    vorige = {}
    if alleen_deelnemers:
        # zelfde ronde: wat nu in het deelnemersblok staat mag blijven staan
        for a in json.loads((ROOT / "data" / "artikelen.json").read_text(encoding="utf-8")).get("deelnemers", []):
            vorige[a["bron"]] = a
            historie.pop(sleutel(a["url"]), None)

    print("Bronnen ophalen…")
    with ThreadPoolExecutor(8) as pool:
        resultaten = list(pool.map(verzamel_bron, [b for b in CONFIG["bronnen"] if b.get("deelnemer") or not alleen_deelnemers]))

    kandidaten, gezien, status, deelnemers = [], set(), [], []
    for bron, items in resultaten:
        status.append({"naam": bron["naam"], "ok": items is not None, "aantal": len(items or []), "site": bron["site"],
                       "koppeling": bron["type"], "adres": bron["url"], "gewicht": bron.get("gewicht", 1),
                       "max": bron.get("max", CONFIG["max_per_bron"]), "gekozen": 0})
        status[-1]["deelnemer"] = bool(bron.get("deelnemer"))
        if bron.get("deelnemer"):
            # deelnemers: geen trefwoordfilter, het nieuwste bericht per deelnemer
            status[-1]["gewicht"], status[-1]["max"] = "–", 1
            rij = [it for it in items or [] if it["titel"] and sleutel(it["url"]) not in historie
                   and not (it["datum"] and it["datum"] < grens) and not (not it["datum"] and bron["type"] == "rss")
                   and not any(u in (it["titel"] + " " + it["samenvatting"]).lower() for u in CONFIG["uitsluiten"])]
            rij.sort(key=lambda it: it["datum"] or grens, reverse=True)
            if rij:
                kern = re.escape(re.split(r"\s*/\s*|\s", bron["naam"])[0])  # ' - ANVA: Future …' achter de titel weghalen
                rij[0]["titel"] = re.sub(r"\s+[-–—]\s+%s\b.*$" % kern, "", rij[0]["titel"], flags=re.I) or rij[0]["titel"]
                deelnemers.append({**rij[0], "bron": bron["naam"], "site": bron["site"]})
            elif bron["naam"] in vorige:  # bron gaf nu niets (storing): het bericht van eerder deze ronde houden
                v = vorige[bron["naam"]]
                deelnemers.append({**v, "datum": datum(v["datum"])})
            continue
        per_bron = []
        for it in items or []:
            k = sleutel(it["url"])
            laag = (it["titel"] + " " + it["samenvatting"]).lower()
            if (not it["titel"] or k in gezien or k in historie
                    or (it["datum"] and it["datum"] < grens)
                    or (not it["datum"] and bron["type"] == "rss")
                    or (bron.get("alleen_titel_met") and bron["alleen_titel_met"] not in it["titel"])
                    or any(u in laag for u in CONFIG["uitsluiten"])):
                continue
            gezien.add(k)
            punten, labels, relevant = score(it, bron)
            if not relevant:
                continue
            per_bron.append({**it, "bron": bron["naam"], "site": bron["site"], "score": punten, "labels": labels})
        per_bron.sort(key=lambda a: -a["score"])
        kandidaten += per_bron[:bron.get("max", CONFIG["max_per_bron"])]

    kandidaten.sort(key=lambda a: -a["score"])
    # dubbele onderwerpen (zelfde nieuws bij twee bronnen) eruit op basis van titelwoorden
    keuze = []
    for a in kandidaten:
        woorden = set(re.findall(r"[a-zà-ÿ0-9]{5,}", a["titel"].lower()))
        if any(len(woorden & b["_w"]) >= max(3, len(woorden) // 2) for b in keuze):
            continue
        a["_w"] = woorden
        keuze.append(a)
        if len(keuze) == CONFIG["aantal_artikelen"]:
            break

    print(f"Metadata aanvullen voor {len(keuze)} artikelen…")

    def verrijk(a):
        if a["beeld"] and len(a["samenvatting"]) > 80:
            return
        try:
            m = pagina_meta(a["url"])
            a["beeld"] = a["beeld"] or m["beeld"]
            if len(a["samenvatting"]) < 80 and len(m["samenvatting"]) > len(a["samenvatting"]):
                a["samenvatting"] = m["samenvatting"]
        except Exception:
            pass

    with ThreadPoolExecutor(8) as pool:
        list(pool.map(verrijk, keuze))

    artikelen = []
    for i, a in enumerate(keuze, 1):
        titel = re.sub(r"^NCSC-\d{4}-\d{4} \[[\d.]+\] \[H/H\]\s*", "", a["titel"])
        artikelen.append({
            "id": i, "bron": a["bron"].replace(" Beveiligingsadvies", ""), "site": a["site"], "titel": titel, "url": a["url"],
            "samenvatting": kort(a["samenvatting"]),
            "datum": a["datum"].date().isoformat() if a["datum"] else "",
            "beeld": a["beeld"], "score": a["score"], "labels": a["labels"],
        })

    print("CGA-sites ophalen…")
    cga = []
    for s in CONFIG["cga_sites"]:
        item = {"naam": s["naam"], "url": s["url"], "titel": s["naam"], "samenvatting": "", "beeld": ""}
        try:
            m = pagina_meta(s["url"])
            item.update(titel=m["titel"] or s["naam"], samenvatting=kort(m["samenvatting"], 300), beeld=m["beeld"])
        except Exception as e:
            print(f"  {s['naam']}: {e}")
        cga.append(item)

    deelnemers.sort(key=lambda it: it["datum"] or grens, reverse=True)
    deelnemers = deelnemers[:CONFIG["aantal_deelnemers"]]
    for st in status:
        if st["deelnemer"]:
            st["gekozen"] = sum(1 for a in deelnemers if a["bron"] == st["naam"])
    deelnemers = [{"bron": a["bron"], "site": a["site"], "titel": a["titel"], "url": a["url"], "samenvatting": kort(a["samenvatting"]),
                   "datum": a["datum"].date().isoformat() if a["datum"] else "", "beeld": a["beeld"]} for a in deelnemers]
    print(f"Deelnemersnieuws: {len(deelnemers)} berichten")
    for a in deelnemers:
        print(f"  {a['datum'] or '(geen datum)':<12} {a['bron']:<20} {a['titel'][:70]}")
    pad_art = ROOT / "data" / "artikelen.json"
    if alleen_deelnemers:
        uit = json.loads(pad_art.read_text(encoding="utf-8"))
        uit["deelnemers"] = deelnemers
        uit["bronstatus"] = [b for b in uit["bronstatus"] if not b.get("deelnemer") and "(deelnemer)" not in b["naam"]] + status
        status = uit["bronstatus"]
        if not droog:
            schrijf(uit, [], historie, pad_hist)
        return

    jaar, week, _ = dt.date.today().isocalendar()
    uit = {
        "gegenereerd": NU.isoformat(timespec="seconds"),
        "volgende_ronde": volgende_ronde().isoformat(),
        "jaar": jaar, "week": week,
        "artikelen": artikelen, "deelnemers": deelnemers, "cga": cga, "bronstatus": status,
    }
    for st in status:
        if not st["deelnemer"]:
            st["gekozen"] = sum(1 for a in keuze if a["bron"] == st["naam"])
    for a in artikelen:
        print(f"  {a['score']:>5}  {a['bron']:<26} {a['titel'][:70]}")
    if len(artikelen) < CONFIG["aantal_artikelen"]:
        print(f"LET OP: slechts {len(artikelen)} van de {CONFIG['aantal_artikelen']} artikelen gevonden.")
    if droog:
        return
    if not artikelen:
        sys.exit("Geen artikelen gevonden; bestaande selectie blijft staan.")

    schrijf(uit, artikelen, historie, pad_hist)


def schrijf(uit, artikelen, historie, pad_hist):
    status = uit["bronstatus"]
    (ROOT / "data").mkdir(exist_ok=True)
    (ROOT / "data" / "artikelen.json").write_text(json.dumps(uit, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    for a in artikelen + uit.get("deelnemers", []):
        historie[sleutel(a["url"])] = dt.date.today().isoformat()
    pad_hist.write_text(json.dumps(historie, ensure_ascii=False, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    zet_in_html(ROOT / "index.html", uit)
    zet_in_html(ROOT / "bronnen.html", {
        "gegenereerd": uit["gegenereerd"], "volgende_ronde": uit["volgende_ronde"], "bronnen": status,
        "trefwoorden": {k: v for k, v in CONFIG["trefwoorden"].items() if not k.startswith("_")},
        "uitsluiten": CONFIG["uitsluiten"],
        "instellingen": {k: CONFIG[k] for k in ("aantal_artikelen", "max_per_bron", "max_leeftijd_dagen", "voorkeur_leeftijd_dagen", "cyclus_weken")},
    })
    print("Klaar: data/artikelen.json, data/historie.json, index.html en bronnen.html bijgewerkt.")


def zet_in_html(pad, data):
    if not pad.exists():
        return
    doc = pad.read_text(encoding="utf-8")
    blok = json.dumps(data, ensure_ascii=False).replace("</", "<\\/")
    nieuw, n = re.subn(r'(<script id="cga-data" type="application/json">).*?(</script>)',
                       lambda m: m.group(1) + blok + m.group(2), doc, count=1, flags=re.S)
    if n != 1:
        sys.exit(pad.name + ": datablok <script id=\"cga-data\"> niet gevonden.")
    pad.write_text(nieuw, encoding="utf-8")


if __name__ == "__main__":
    main()
