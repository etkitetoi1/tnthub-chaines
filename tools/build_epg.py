#!/usr/bin/env python3
"""Génère epg.xml.gz : le guide TV des chaînes disponibles dans Kodi (module Catch-up TV & More).
La liste des chaînes vient de kodi_channels.py : channels.json filtré sur ce que propose le module, plus les chaînes
françaises nouvelles du module (elles passent par la même association automatique des images Free TV).
Sources, par chaîne et dans cet ordre : Free TV (prioritaire), puis le guide du module Catch-up TV & More (relais si Free
est en panne ou incomplet), puis XMLTV France (xmltvfr.fr, aussi utilisé pour les logos). On garde la première source qui
couvre au moins 80 % des 24 h à venir, sinon la meilleure.
Le fichier produit est petit (24 h) et sert uniquement à Kodi (PVR IPTV Simple Client)."""
import bisect, concurrent.futures, difflib, gzip, io, json, os, re, sys, time, unicodedata, urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from kodi_channels import load_kodi_channels, guide_templates

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CHANNELS = os.environ.get("CHANNELS_JSON", os.path.join(ROOT, "channels.json"))
OUT = os.environ.get("EPG_OUT", os.path.join(ROOT, "epg.xml.gz"))
XMLTV_URLS = [u for u in os.environ.get(
    "XMLTV_URLS", "https://xmltvfr.fr/xmltv/xmltv_fr.xml.gz,https://xmltvfr.fr/xmltv/xmltv.xml.gz").split(",") if u]
FREE_BASE = os.environ.get("FREE_EPG_BASE", "https://api.oqee.net/api/v1/epg/all/")
FREE_HOURS = int(os.environ.get("FREE_HOURS", "24"))
HORIZON = timedelta(hours=int(os.environ.get("HORIZON_HOURS", "24")))
MIN_COVER = float(os.environ.get("MIN_COVER", "0.8"))      # part des 24 h qu'une source doit couvrir pour être jugée fiable
UTC = timezone.utc
UA = {"User-Agent": "Mozilla/5.0 (compatible; TNTHub-EPG)", "Accept": "*/*"}


def norm(s):  # même normalisation que l'appli
    s = unicodedata.normalize("NFD", (s or "").lower())
    return re.sub(r"[^a-z0-9]", "", "".join(c for c in s if unicodedata.category(c) != "Mn"))


def http_open(url, timeout=60):
    return urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=timeout)


def parse_t(s):
    if not s:
        return None
    s = s.strip()
    for fmt in ("%Y%m%d%H%M%S %z", "%Y%m%d%H%M%S"):
        try:
            d = datetime.strptime(s, fmt)
            return d.astimezone(UTC) if d.tzinfo else d.replace(tzinfo=UTC)
        except ValueError:
            pass
    return None


# ---------- XMLTV France ----------
def fetch_xmltv(channels, now):
    t0 = time.time()
    by_name = {}
    for c in channels:
        for n in [c["name"]] + c.get("epgNames", []):
            by_name[norm(n)] = c["id"]
    end = now + HORIZON
    last_err = None
    for url in XMLTV_URLS:
        try:
            raw = io.BufferedReader(http_open(url))
            stream = gzip.GzipFile(fileobj=raw) if raw.peek(2)[:2] == b"\x1f\x8b" else raw
            xml_to_app, icons, progs = {}, {}, {}
            for _, el in ET.iterparse(stream, events=("end",)):
                if el.tag == "channel":
                    xid = el.get("id", "")
                    names = [d.text or "" for d in el.findall("display-name")]
                    ic = el.find("icon")
                    src = ic.get("src") if ic is not None else None
                    app = next((by_name[norm(n)] for n in names if norm(n) in by_name), None) \
                        or by_name.get(norm(xid.split(".")[0]))
                    if app:
                        xml_to_app[xid] = app
                        if src:
                            icons.setdefault(app, src)
                    el.clear()
                elif el.tag == "programme":
                    app = xml_to_app.get(el.get("channel", ""))
                    if app:
                        s, e = parse_t(el.get("start")), parse_t(el.get("stop"))
                        if s and e and e > now and s < end:
                            pic = el.find("icon")
                            progs.setdefault(app, {})[s] = (s, e, el.findtext("title") or "", el.findtext("desc"),
                                                            pic.get("src") if pic is not None else None)
                    el.clear()
            print(f"XMLTV OK ({url}) : {len(progs)} chaînes ({time.time()-t0:.0f} s)")
            return progs, icons
        except Exception as ex:
            last_err = ex
            print(f"XMLTV indisponible ({url}) : {ex}")
    print("XMLTV : aucune adresse n'a fonctionné", file=sys.stderr)
    return {}, {}


# ---------- Free TV ----------
def picture_url(raw):
    """Les images Free TV contiennent la hauteur voulue (h%d ou h1) : on demande 320 px."""
    if not raw:
        return None
    return re.sub(r"/h1$", "/h320", raw.replace("%d", "320"))


def fetch_free(channels, now):
    t0 = time.time()
    id_to_app = {}
    for c in channels:
        m = re.search(r"included_channels/(\d+)", c.get("freeUrl") or "")
        if m:
            id_to_app[m.group(1)] = c["id"]
        if c.get("freeEpgId"):                      # identifiant du guide imposé à la main (facultatif)
            id_to_app[str(c["freeEpgId"])] = c["id"]
    first = int(now.timestamp()) // 3600 * 3600
    progs, all_entries = {}, {}                     # all_entries : toutes les chaînes du guide Free TV, même hors offre gratuite

    def load_hour(h):
        url = FREE_BASE + str(first + h * 3600)
        last = None
        for _ in range(3):
            try:
                with http_open(url, 60) as r:
                    return json.loads(r.read().decode("utf-8"))
            except Exception as ex:
                last = ex
                time.sleep(1.5)
        if h == 0:
            print(f"Free TV indisponible ({url}) : {last}", file=sys.stderr)
        return None

    data0 = load_hour(0)
    if data0 is None:
        return {}, {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:     # les autres heures en parallèle
        datas = [data0] + list(pool.map(load_hour, range(1, FREE_HOURS)))

    calls_ok, shown = 0, False
    for data in datas:
        if data is None:
            continue
        entries = (data.get("result") or {}).get("entries") or {}
        calls_ok += 1
        if not shown:
            shown = True
            keys = list(entries.keys())
            hit = [k for k in keys if str(k) in id_to_app]
            print(f"Free TV : {len(keys)} chaînes dans la réponse, {len(hit)} reconnues sur {len(id_to_app)} attendues")
            if not hit:
                print("  ! Aucun identifiant en commun. Exemple d'identifiants de l'API :", keys[:15], file=sys.stderr)
                return {}, {}
        for key, items in entries.items():
            app = id_to_app.get(str(key))
            for it in items:
                live = it.get("live") or {}
                pics = it.get("pictures") or {}
                img = picture_url(pics.get("preview") or pics.get("main"))
                s, e = live.get("start"), live.get("end")
                if not s or not e or e <= now.timestamp():
                    continue
                ds, de = datetime.fromtimestamp(s, UTC), datetime.fromtimestamp(e, UTC)
                desc = live.get("short_description") or live.get("description") or None
                prog = (ds, de, live.get("title") or "", desc, img)
                all_entries.setdefault(str(key), {})[ds] = prog
                if app:
                    progs.setdefault(app, {})[ds] = prog
    print(f"Free TV OK : {calls_ok}/{FREE_HOURS} heures, {len(progs)} chaînes, {len(all_entries)} chaînes au total dans le guide ({time.time()-t0:.0f} s)")
    return progs, all_entries


# ---------- Images Free TV pour les chaînes hors offre gratuite (TF1, M6...) ----------
def sim(a, b):
    na, nb = norm(a), norm(b)
    if not na or not nb:
        return 0.0
    if na in nb or nb in na:
        return 1.0
    return difflib.SequenceMatcher(None, na, nb).ratio()


def borrow_images(channels, merged, free_ids_done, all_free):
    """Pour chaque chaîne absente de Free TV (sans freeUrl) : retrouve son numéro dans le guide Free TV en comparant
    horaires et titres avec le guide XMLTV, puis récupère les images. Les programmes restent ceux de XMLTV."""
    TOL = timedelta(minutes=5)
    cands = [k for k in all_free if k not in free_ids_done]
    index = {k: sorted(all_free[k].values(), key=lambda x: x[0]) for k in cands}
    starts = {k: [x[0] for x in v] for k, v in index.items()}
    done, failed = 0, []
    for c in channels:
        cid = c["id"]
        if c.get("freeUrl") or c.get("freeEpgId"):
            continue
        xml = sorted(merged.get(cid, {}).values(), key=lambda x: x[0])
        if len(xml) < 4:
            if c.get("appPackage") and not c.get("note"):
                print(f"Images Free TV : {c['name']} ignorée, seulement {len(xml)} programmes dans XMLTV")
            continue
        scores = []
        for k in cands:
            st, v, score = starts[k], index[k], 0
            for s, e, title, desc, img in xml:
                i = bisect.bisect_left(st, s - TOL)
                while i < len(st) and st[i] <= s + TOL:
                    if sim(title, v[i][2]) >= 0.5:
                        score += 1
                        break
                    i += 1
            scores.append((score, k))
        scores.sort(reverse=True)
        best = scores[0] if scores else (0, None)
        second = scores[1][0] if len(scores) > 1 else 0
        if best[0] < 4 or best[0] < second + 2 or best[0] < 0.4 * len(xml):
            failed.append(f"{c['name']} (XMLTV {len(xml)} prog., meilleurs scores {[(sc, k) for sc, k in scores[:3]]})")
            continue
        k = best[1]
        st, v, n_img = starts[k], index[k], 0
        n_xml_img = sum(1 for x in xml if x[4])
        free_img = sum(1 for x in v if x[4])
        sample_xml = next((x[4] for x in xml if x[4]), None)
        sample_free = next((x[4] for x in v if x[4]), None)
        for s, e, title, desc, img in xml:
            i = bisect.bisect_left(st, s - TOL)
            pick = None
            if i < len(st) and st[i] <= s + TOL:
                pick = v[i]
            else:                                   # sinon le programme Free TV en cours à l'heure de début
                j = bisect.bisect_right(st, s) - 1
                if j >= 0 and v[j][1] > s:
                    pick = v[j]
            if pick and pick[4]:                    # l'image Free TV est prioritaire sur celle de XMLTV
                merged[cid][s] = (s, e, title, desc, pick[4])
                n_img += 1
        print(f"Images Free TV : {c['name']} = identifiant {k} (score {best[0]}/{len(xml)}), {n_img} images Free TV utilisées "
              f"[XMLTV avait {n_xml_img}/{len(xml)} images, Free TV a {free_img}/{len(v)} images]")
        if c["id"] in ("tf1", "m6"):
            print(f"   exemple image XMLTV : {sample_xml}")
            print(f"   exemple image Free TV : {sample_free}")
        done += 1
    print(f"Chaînes hors offre gratuite associées : {done}")
    if failed:
        print(f"Non associées ({len(failed)}) :", "; ".join(failed[:30]))


# ---------- Guide du module Catch-up TV & More (relais de Free TV) ----------
def fetch_kodi_guide(channels, now):
    """Programmes tirés des fichiers de guide journaliers du module (GitHub). Ne lève jamais d'exception."""
    t0 = time.time()
    try:
        from zoneinfo import ZoneInfo
        templates = guide_templates()
        wanted = {}                                   # groupe -> {xmltv_id: [identifiants de nos chaînes]}
        for c in channels:
            g, x = c.get("kodiGuide"), c.get("kodiXmltvId")
            if g in templates and x:
                wanted.setdefault(g, {}).setdefault(x, []).append(c["id"])
        end = now + HORIZON
        paris = ZoneInfo("Europe/Paris")
        days = sorted({(now - timedelta(days=1)).astimezone(paris).date(), now.astimezone(paris).date(),
                       end.astimezone(paris).date()})
        progs = {}
        for g, ids in wanted.items():
            for d in days:
                url = templates[g].format(d.strftime("%Y%m%d"))
                try:
                    n = 0
                    with http_open(url, 60) as r:
                        for _, el in ET.iterparse(r, events=("end",)):
                            if el.tag == "programme":
                                apps = ids.get(el.get("channel"))
                                if apps:
                                    s, e = parse_t(el.get("start")), parse_t(el.get("stop"))
                                    if s and e and e > now and s < end:
                                        pic = el.find("icon")
                                        item = (s, e, el.findtext("title") or "", el.findtext("desc"),
                                                pic.get("src") if pic is not None else None)
                                        for a in apps:
                                            progs.setdefault(a, {})[s] = item
                                        n += 1
                                el.clear()
                    print(f"Guide Kodi {g} {d} : {n} programmes utiles")
                except Exception as ex:
                    print(f"Guide Kodi {g} {d} indisponible : {ex}")
        print(f"Guide Kodi : {len(progs)} chaînes ({time.time()-t0:.0f} s)")
        return progs
    except Exception as ex:
        print(f"Guide Kodi : erreur inattendue ({ex}), source ignorée", file=sys.stderr)
        return {}


def coverage(prog, now, end):
    """Part de la fenêtre [now, end] couverte par les programmes (0 à 1)."""
    tot = 0.0
    for s, e, *_ in prog.values():
        a, b = max(s, now), min(e, end)
        if b > a:
            tot += (b - a).total_seconds()
    return tot / (end - now).total_seconds()


def choose_sources(channels, free, kodi, xmltv, now):
    """Par chaîne : Free TV, sinon le guide du module, sinon xmltvfr (première source assez complète, sinon la meilleure)."""
    end = now + HORIZON
    merged, used = {}, {"Free TV": [], "Kodi (module)": [], "xmltvfr": []}
    for c in channels:
        cands = [(n, p, coverage(p, now, end)) for n, p in
                 (("Free TV", free.get(c["id"])), ("Kodi (module)", kodi.get(c["id"])), ("xmltvfr", xmltv.get(c["id"]))) if p]
        if not cands:
            continue
        pick = next((x for x in cands if x[2] >= MIN_COVER), None) or max(cands, key=lambda x: x[2])
        merged[c["id"]] = pick[1]
        used[pick[0]].append(c["name"])
    print("Sources retenues par chaîne : " + ", ".join(f"{k} {len(v)}" for k, v in used.items()))
    if used["Kodi (module)"]:
        print("  Relais Kodi pour :", ", ".join(used["Kodi (module)"][:40]))
    return merged


SCRIPT_VERSION = "2026-12-09 v6 relais guide Kodi si Free en panne + 24 h + chaînes filtrées sur Kodi"


def main():
    print(f"build_epg.py version : {SCRIPT_VERSION}")
    channels = load_kodi_channels(CHANNELS)
    now = datetime.now(UTC)
    t0 = time.time()
    with concurrent.futures.ThreadPoolExecutor(max_workers=3) as pool:      # téléchargements simultanés
        f_xml = pool.submit(fetch_xmltv, channels, now)
        f_free = pool.submit(fetch_free, channels, now)
        f_kodi = pool.submit(fetch_kodi_guide, channels, now)
        (xml_progs, icons), (free_progs, all_free), kodi_progs = f_xml.result(), f_free.result(), f_kodi.result()
    print(f"Sources récupérées en {time.time()-t0:.0f} s")
    merged = choose_sources(channels, free_progs, kodi_progs, xml_progs, now)
    if all_free:
        known = {str(m.group(1)) for c in channels for m in [re.search(r"included_channels/(\d+)", c.get("freeUrl") or "")] if m}
        known |= {str(c["freeEpgId"]) for c in channels if c.get("freeEpgId")}
        borrow_images(channels, merged, known, all_free)
    total = sum(len(v) for v in merged.values())
    if total == 0:
        print("Aucun programme récupéré : le fichier existant est conservé.", file=sys.stderr)
        sys.exit(1)

    tv = ET.Element("tv", {"generator-info-name": "guide-tv-kodi"})
    fmt = lambda d: d.strftime("%Y%m%d%H%M%S +0000")
    for c in channels:
        if c["id"] not in merged:
            continue
        ch = ET.SubElement(tv, "channel", {"id": c["id"]})
        ET.SubElement(ch, "display-name").text = c["name"]
        if c["id"] in icons:
            ET.SubElement(ch, "icon", {"src": re.sub(r"^http://", "https://", icons[c["id"]])})
    for c in channels:
        for s, e, title, desc, img in sorted(merged.get(c["id"], {}).values(), key=lambda x: x[0]):
            p = ET.SubElement(tv, "programme", {"start": fmt(s), "stop": fmt(e), "channel": c["id"]})
            ET.SubElement(p, "title", {"lang": "fr"}).text = title
            if desc:
                ET.SubElement(p, "desc", {"lang": "fr"}).text = desc
            if img:
                ET.SubElement(p, "icon", {"src": re.sub(r"^http://", "https://", img)})
    tmp = OUT + ".tmp"
    with gzip.GzipFile(tmp, "wb", mtime=0) as gz:
        ET.ElementTree(tv).write(gz, encoding="utf-8", xml_declaration=True)
    os.replace(tmp, OUT)
    print(f"{OUT} : {len(merged)} chaînes, {total} programmes, {os.path.getsize(OUT)//1024} Ko")
    avec_img = sum(1 for v in merged.values() for x in v.values() if x[4])
    print(f"Programmes avec image : {avec_img}/{total}")
    sans_img = [c["name"] for c in channels if merged.get(c["id"]) and not any(x[4] for x in merged[c["id"]].values())]
    print(f"Chaînes avec programmes mais sans aucune image ({len(sans_img)}) :", ", ".join(sans_img[:60]))
    manquantes = [c["name"] for c in channels if c["id"] not in merged]
    print(f"Sans programme ({len(manquantes)}) :", ", ".join(manquantes[:40]), "..." if len(manquantes) > 40 else "")


if __name__ == "__main__":
    main()
