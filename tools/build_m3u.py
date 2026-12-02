#!/usr/bin/env python3
"""Génère channels.m3u pour « PVR IPTV Simple Client » (Kodi).
Contient seulement les chaînes de channels.json qui ont un lien Kodi (champ kodiUrl = lien Catch-up TV & More).
Les identifiants (tvg-id) sont ceux de epg.xml.gz : le guide de ton workflow s'associe donc tout seul aux chaînes.
Les logos viennent de epg.xml.gz quand il en contient."""
import gzip, json, os, sys
import xml.etree.ElementTree as ET

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CHANNELS = os.environ.get("CHANNELS_JSON", os.path.join(ROOT, "channels.json"))
EPG = os.environ.get("EPG_FILE", os.path.join(ROOT, "epg.xml.gz"))
OUT = os.environ.get("M3U_OUT", os.path.join(ROOT, "channels.m3u"))


def attr(s):
    return str(s).replace('"', "'").replace("\n", " ").strip()


def read_logos():
    logos = {}
    try:
        with gzip.open(EPG, "rb") as f:
            for _, el in ET.iterparse(f, events=("end",)):
                if el.tag == "channel":
                    ic = el.find("icon")
                    if ic is not None and ic.get("src"):
                        logos[el.get("id")] = ic.get("src")
                    el.clear()
                elif el.tag == "programme":
                    el.clear()
    except Exception as ex:
        print(f"Logos : fichier de guide illisible ({ex}), liste créée sans logos")
    return logos


def main():
    channels = json.load(open(CHANNELS, encoding="utf-8"))
    logos = read_logos()
    lines = ["#EXTM3U"]
    count, with_logo, groups = 0, 0, {}
    for c in channels:
        url = c.get("kodiUrl")
        if not url:
            continue
        cats = [x for x in c.get("categories", []) if x != "Replay"] or ["Autres"]
        a = [f'tvg-id="{attr(c["id"])}"', f'tvg-name="{attr(c["name"])}"']
        if logos.get(c["id"]):
            a.append(f'tvg-logo="{attr(logos[c["id"]])}"')
            with_logo += 1
        if c.get("number"):
            a.append(f'tvg-chno="{int(c["number"])}"')
        a.append(f'group-title="{attr(";".join(cats))}"')
        lines.append(f'#EXTINF:-1 {" ".join(a)},{attr(c["name"])}')
        lines.append(url)
        count += 1
        for g in cats:
            groups[g] = groups.get(g, 0) + 1
    if count == 0:
        print("Aucune chaîne avec un lien Kodi (champ kodiUrl) : vérifie que channels.json est la dernière version.", file=sys.stderr)
        sys.exit(1)
    with open(OUT, "w", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(lines) + "\n")
    print(f"channels.m3u : {count} chaînes ({with_logo} avec logo), groupes : {groups}")


if __name__ == "__main__":
    main()
