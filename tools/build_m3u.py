#!/usr/bin/env python3
"""Génère channels.m3u pour « PVR IPTV Simple Client » (Kodi).
Les chaînes viennent de kodi_channels.py : uniquement celles que propose le module Catch-up TV & More, relues sur
GitHub à chaque exécution. Une chaîne ajoutée ou retirée dans le module apparaît ou disparaît toute seule.
Catégories : TNT, Régions, Autres. Les identifiants (tvg-id) sont ceux de epg.xml.gz : le guide s'associe tout seul.
Logo : celui du guide quand il existe, sinon celui du module."""
import gzip, os, sys
import xml.etree.ElementTree as ET

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from kodi_channels import load_kodi_channels, GROUP_ORDER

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
        print(f"Logos : fichier de guide illisible ({ex}), logos du module utilisés")
    return logos


def main():
    channels = load_kodi_channels(CHANNELS)
    logos = read_logos()
    channels.sort(key=lambda c: (GROUP_ORDER.get(c["kodiGroup"], 9), c.get("number") or 9999, c.get("kodiCountry", ""), c["name"].lower()))
    lines = ["#EXTM3U"]
    count, with_logo, groups = 0, 0, {}
    for c in channels:
        logo = logos.get(c["id"]) or c.get("kodiLogo")
        a = [f'tvg-id="{attr(c["id"])}"', f'tvg-name="{attr(c["name"])}"']
        if logo:
            a.append(f'tvg-logo="{attr(logo)}"')
            with_logo += 1
        if c.get("number"):
            a.append(f'tvg-chno="{int(c["number"])}"')
        a.append(f'group-title="{attr(c["kodiGroup"])}"')
        lines.append(f'#EXTINF:-1 {" ".join(a)},{attr(c["name"])}')
        lines.append(c["kodiUrl"])
        count += 1
        groups[c["kodiGroup"]] = groups.get(c["kodiGroup"], 0) + 1
    if count == 0:
        print("Aucune chaîne retenue : le fichier existant est conservé.", file=sys.stderr)
        sys.exit(1)
    with open(OUT, "w", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(lines) + "\n")
    print(f"channels.m3u : {count} chaînes ({with_logo} avec logo), groupes : {groups}")


if __name__ == "__main__":
    main()
