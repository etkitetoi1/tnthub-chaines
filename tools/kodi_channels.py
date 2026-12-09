#!/usr/bin/env python3
"""Liste des chaînes disponibles dans Kodi (module Catch-up TV & More), fusionnée avec channels.json.

Utilisé par build_epg.py et build_m3u.py : le guide et la liste de chaînes ne contiennent que des chaînes
réellement proposées par le module, et suivent ses évolutions sans intervention.

Règles :
  * le module est relu sur GitHub à chaque exécution (branche CUTM_REF, « dev » par défaut) ;
  * une chaîne de channels.json est gardée si le module la propose (même lien, ou même nom). Sinon elle est retirée ;
  * les chaînes FRANÇAISES du module absentes de channels.json sont ajoutées automatiquement ;
  * les chaînes étrangères ne viennent que de channels.json ;
  * les radios, les chaînes désactivées par le module et les « multi-directs » sont exclues ;
  * catégories : TNT, Régions, Autres ;
  * si GitHub est inaccessible, on se rabat sur les liens kodiUrl de channels.json.
"""
import ast
import json
import os
import re
import sys
import unicodedata
import urllib.request
from urllib.parse import quote, unquote_plus

REPO = os.environ.get("CUTM_REPO", "Catch-up-TV-and-More/plugin.video.catchuptvandmore")
REF = os.environ.get("CUTM_REF", "dev")
RAW = f"https://raw.githubusercontent.com/{REPO}/{REF}/"
PLUGIN = "plugin://plugin.video.catchuptvandmore"
UA = {"User-Agent": "Mozilla/5.0 (compatible; guide-tv)"}
GROUP_ORDER = {"TNT": 0, "Régions": 1, "Autres": 2}
# Pays étrangers dont TOUTES les chaînes du module sont ajoutées automatiquement (hors exclusions ci-dessous).
EXTRA_COUNTRIES = [x for x in os.environ.get("KODI_EXTRA_COUNTRIES", "be,ch,es,uk").split(",") if x]
# Fournisseurs écartés par défaut car réservés à leur pays (d'après le module et l'usage courant ; non testé depuis la France).
# Pour en réactiver un : ligne « +Nom de la chaîne » dans chaines_exclues.txt, ou variable KODI_EXCLUDED_MODULES.
DEFAULT_EXCLUDED_MODULES = {x for x in os.environ.get(
    "KODI_EXCLUDED_MODULES", "my5,channel4,stv,uktvplay,rtbf").split(",") if x}
RULES_FILE = "chaines_exclues.txt"


def norm(s):
    s = unicodedata.normalize("NFD", (s or "").lower())
    return re.sub(r"[^a-z0-9]", "", "".join(c for c in s if unicodedata.category(c) != "Mn"))


def fetch(path, timeout=60):
    req = urllib.request.Request(RAW + path, headers=UA)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read().decode("utf-8")


def _lit(node):
    """Valeur littérale d'un nœud ast (dictionnaires imbriqués compris), ou None si ce n'est pas un littéral."""
    if isinstance(node, ast.Dict):
        out = {}
        for k, v in zip(node.keys, node.values):
            try:
                out[ast.literal_eval(k)] = _lit(v)
            except Exception:
                pass
        return out
    try:
        return ast.literal_eval(node)
    except Exception:
        return None


def parse_menu(source):
    """Extrait le dictionnaire « menu » d'un fichier skeleton du module, sans l'exécuter."""
    for n in ast.parse(source).body:
        if isinstance(n, ast.Assign) and getattr(n.targets[0], "id", "") == "menu":
            return _lit(n.value) or {}
    return {}


def resolver_to_url(resolver, item_id):
    """'/resources/lib/channels/fr/tf1plus:get_live_url' -> plugin://.../tf1plus/get_live_url/?item_id=tf1"""
    path, _, func = resolver.partition(":")
    return f"{PLUGIN}{path}/{func}/?item_id={quote(item_id, safe='')}"


def url_key(url):
    """Clé de comparaison d'un lien kodiUrl : (chemin, item_id décodé)."""
    m = re.match(r"plugin://[^/]+(/[^?]*?)/?\?item_id=(.*?)(?:&|$)", url or "")
    return (m.group(1), unquote_plus(m.group(2))) if m else None


def load_module_live():
    """Toutes les chaînes live du module : liste de dictionnaires. Lève une exception si GitHub est injoignable."""
    version = re.search(r'<addon[^>]*\bversion="([^"]+)"', fetch("addon.xml"))
    print(f"Module Catch-up TV & More lu sur GitHub : branche « {REF} », version {version.group(1) if version else '?'}")
    countries = [k for k in parse_menu(fetch("resources/lib/skeletons/live_tv.py")) if k.endswith("_live")]
    records = []
    for sk in countries:
        try:
            menu = parse_menu(fetch(f"resources/lib/skeletons/{sk}.py"))
        except Exception as ex:
            print(f"  ! {sk} illisible ({ex}), ignoré")
            continue
        country = sk[:-5]
        for key, d in menu.items():
            if not isinstance(d, dict):
                continue
            resolver = d.get("resolver")
            xmltv_id = d.get("xmltv_id")
            if not resolver and isinstance(d.get("available_languages"), dict):
                langs = [v for v in d["available_languages"].values() if isinstance(v, dict) and v.get("resolver")]
                resolver = langs[0]["resolver"] if langs else None
                xmltv_id = xmltv_id or (langs[0].get("xmltv_id") if langs else None)
            if not isinstance(resolver, str):
                continue                                    # entrée de menu (dossier), pas une chaîne
            label = d.get("label") if isinstance(d.get("label"), str) else key
            thumb = d.get("thumb")
            records.append({
                "key": key, "country": country, "label": label.strip(), "resolver": resolver,
                "enabled": d.get("enabled", True) is not False,
                "group": d.get("m3u_group"),
                "module": resolver.split(":")[0].rsplit("/", 1)[-1],
                "xmltv_id": xmltv_id if isinstance(xmltv_id, str) else None,
                "guide": sk,                                  # ex. « fr_live » : sert à choisir le fichier de guide du module
                "url": resolver_to_url(resolver, key),
                "logo": RAW + "resources/media/" + thumb if isinstance(thumb, str) else None,
            })
    print(f"Module : {len(records)} chaînes en direct ({sum(1 for r in records if r['country'] == 'fr')} françaises)")
    return records


def read_rules(channels_json):
    """chaines_exclues.txt (à côté de channels.json) : « Nom » = retirer cette chaîne, « +Nom » = forcer son ajout.
    Lignes vides et lignes commençant par # ignorées."""
    path = os.path.join(os.path.dirname(os.path.abspath(channels_json)), RULES_FILE)
    excl, force = set(), set()
    if os.path.isfile(path):
        for line in open(path, encoding="utf-8"):
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            (force if line.startswith("+") else excl).add(norm(line.lstrip("+")))
    return excl, force


def country_of(url):
    k = url_key(url)
    parts = k[0].split("/") if k else []
    return parts[4] if len(parts) > 4 else ""


def guide_templates():
    """Adresses des fichiers de guide journaliers du module, par groupe (« fr_live » -> .../tv_guide_fr_{}.xml).
    Lues dans le module lui-même (resources/lib/xmltv.py), avec une valeur de secours."""
    base = "https://raw.githubusercontent.com/Catch-up-TV-and-More/xmltv/master/tv_guide_{}_{{}}.xml"
    default = {f"{cc}_live": base.format(cc) for cc in ("fr", "be", "ch", "uk", "it", "wo")}
    try:
        for n in ast.parse(fetch("resources/lib/xmltv.py")).body:
            if isinstance(n, ast.Assign) and getattr(n.targets[0], "id", "") == "xmltv_infos":
                infos = _lit(n.value) or {}
                found = {k: v["url"] for k, v in infos.items()
                         if isinstance(v, dict) and v.get("method") == "CUTV_xmltv_github" and v.get("url")}
                return found or default
    except Exception as ex:
        print(f"Guide Kodi : modèles d'adresses du module illisibles ({ex}), valeurs par défaut utilisées")
    return default


def excluded(rec):
    """Radios, chaînes désactivées par le module, multi-directs."""
    multi = "multi" in norm(rec["label"]) and "direct" in norm(rec["label"])
    return (not rec["enabled"]) or rec["group"] == "Radio" or rec["resolver"].endswith(":get_multi_live_url") or multi


def kodi_group(cats):
    if "TNT" in cats:
        return "TNT"
    if "Locales" in cats:
        return "Régions"
    return "Autres"


def slug(s):
    ascii_s = unicodedata.normalize("NFD", s.lower()).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]+", "-", ascii_s).strip("-")


def load_kodi_channels(channels_json):
    """Liste finale des chaînes (dictionnaires au format channels.json) disponibles dans Kodi."""
    if not os.path.isfile(channels_json):
        print(f"ERREUR : {channels_json} est introuvable. Ce fichier (liste des chaînes) doit être à la racine du dépôt, "
              "sur la branche principale. Le guide n'a pas été régénéré.", file=sys.stderr)
        sys.exit(1)
    base = json.load(open(channels_json, encoding="utf-8"))
    try:
        records = load_module_live()
    except Exception as ex:
        print(f"! GitHub injoignable ({ex}) : repli sur les liens kodiUrl de channels.json", file=sys.stderr)
        out = []
        for c in base:
            if c.get("kodiUrl"):
                c = dict(c, kodiGroup=kodi_group(c.get("categories", [])))
                out.append(c)
        print(f"Repli : {len(out)} chaînes")
        return out

    excl, force = read_rules(channels_json)
    by_url = {url_key(r["url"]): r for r in records}
    by_name = {}
    for r in records:
        by_name.setdefault(norm(r["label"]), []).append(r)

    out, used, dropped, relinked, by_name_hits, skipped = [], set(), [], [], [], []

    def find_by_name(c):
        for n in [c["name"]] + c.get("epgNames", []):
            hits = by_name.get(norm(n))
            if hits:
                return sorted(hits, key=lambda r: r["country"] != "fr")[0]
        return None

    for c in base:
        rec, link = None, None
        if c.get("kodiUrl"):
            rec = by_url.get(url_key(c["kodiUrl"]))
            if rec is not None:
                link = c["kodiUrl"]                         # lien déjà connu et valide : on le garde tel quel
            else:
                rec = find_by_name(c)                       # lien périmé : on retrouve la chaîne par son nom
                if rec is None:
                    dropped.append(c["name"])               # le module ne propose plus cette chaîne
                    continue
                relinked.append(c["name"])
        else:
            rec = find_by_name(c)
            if rec is None:
                continue
            by_name_hits.append(c["name"])
        if excluded(rec):
            skipped.append(c["name"])
            continue
        used.add(id(rec))
        out.append(dict(c, kodiUrl=link or rec["url"], kodiLogo=rec["logo"], kodiXmltvId=rec["xmltv_id"],
                        kodiGuide=rec["guide"], kodiGroup=kodi_group(c.get("categories", []))))

    new = []
    for r in records:
        if r["country"] != "fr" or id(r) in used or excluded(r):
            continue
        # déjà présente sous un autre lien ? (même nom qu'une chaîne retenue)
        if any(norm(r["label"]) in {norm(x["name"])} | {norm(e) for e in x.get("epgNames", [])} for x in out):
            continue
        cats = ["TNT"] if r["group"] == "TNT" else (["Locales"] if r["group"] == "Région" else ["Autres"])
        out.append({"id": "kodi-" + slug(r["key"]), "name": r["label"], "categories": cats, "epgNames": [r["label"]],
                    "kodiUrl": r["url"], "kodiLogo": r["logo"], "kodiXmltvId": r["xmltv_id"], "kodiGuide": r["guide"],
                    "kodiGroup": kodi_group(cats)})
        new.append(r["label"])

    # chaînes étrangères ajoutées automatiquement (pays EXTRA_COUNTRIES), hors exclusions
    extra = []
    have = {norm(x["name"]) for x in out} | {norm(e) for x in out for e in x.get("epgNames", [])}
    for r in records:
        if r["country"] not in EXTRA_COUNTRIES or id(r) in used or excluded(r) or norm(r["label"]) in have:
            continue
        forced = norm(r["label"]) in force
        if r["module"] in DEFAULT_EXCLUDED_MODULES and not forced:
            continue
        out.append({"id": f"{r['country']}_{slug(r['key'])}", "name": r["label"], "categories": ["Chaînes étrangères"],
                    "epgNames": [r["label"]], "kodiUrl": r["url"], "kodiLogo": r["logo"], "kodiXmltvId": r["xmltv_id"],
                    "kodiGuide": r["guide"], "kodiGroup": "Autres"})
        have.add(norm(r["label"]))
        used.add(id(r))
        extra.append(r["label"])
    # règles de l'utilisateur : retrait des chaînes listées dans chaines_exclues.txt
    removed = [x["name"] for x in out if norm(x["name"]) in excl]
    out = [x for x in out if norm(x["name"]) not in excl]
    for x in out:
        x["kodiCountry"] = country_of(x["kodiUrl"])
    if extra:
        print(f"  Chaînes étrangères ajoutées automatiquement ({', '.join(EXTRA_COUNTRIES)}) : {len(extra)}")
    if removed:
        print("  Retirées par chaines_exclues.txt :", ", ".join(removed))

    foreign_missing = sum(1 for r in records if r["country"] != "fr" and not excluded(r) and id(r) not in used)
    print(f"Chaînes retenues : {len(out)} (dont {len(new)} nouvelles chaînes françaises et {len(extra)} chaînes étrangères ajoutées automatiquement)")
    if new:
        print("  Nouvelles françaises :", ", ".join(new))
    if relinked:
        print("  Liens mis à jour automatiquement (le module les avait déplacés) :", ", ".join(relinked))
    if by_name_hits:
        print("  Retrouvées par leur nom (sans kodiUrl dans channels.json) :", ", ".join(by_name_hits))
    if dropped:
        print("  ! Retirées : lien absent du module (renommé ou supprimé) :", ", ".join(dropped), file=sys.stderr)
    if skipped:
        print("  Exclues (radio, désactivée ou multi-direct) :", ", ".join(skipped))
    print(f"  {foreign_missing} chaînes étrangères du module ne sont pas dans channels.json (ajoute-les si besoin)")
    return out
