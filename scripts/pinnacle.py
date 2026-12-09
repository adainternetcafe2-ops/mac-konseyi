"""Pinnacle oranları (The Odds API üzerinden) ve İddaa ile karşılaştırma.

Anahtar: data/odds_api_key.txt (yoksa bu adım atlanır).
Kredi tasarrufu: her lig için tek istek = 1 kredi (sadece maç sonucu, sadece Pinnacle).
Kalan kredi, bir sonraki yenilenme gününe kadar günlere eşit bölünür; ligler sadece
24 saat içinde maçı varsa ve verisi eskiyse yenilenir. Durum: data/pinnacle_cache.json
"""

from __future__ import annotations

import difflib
import json
import re
import time
import unicodedata
import urllib.error
import urllib.request
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

KLASOR = Path(__file__).resolve().parent
ANAHTAR = KLASOR / "data" / "odds_api_key.txt"
ONBELLEK = KLASOR / "data" / "pinnacle_cache.json"
TR = timezone(timedelta(hours=3))

# İddaa lig adı -> The Odds API spor anahtarı
LIGLER = {
    "İngiltere Premier Lig": "soccer_epl",
    "İngiltere Championship": "soccer_efl_champ",
    "İngiltere 1. Lig": "soccer_england_league1",
    "İngiltere 2. Lig": "soccer_england_league2",
    "İngiltere EFL Kupası": "soccer_england_efl_cup",
    "İngiltere FA Kupası": "soccer_fa_cup",
    "İskoçya Premiership": "soccer_spl",
    "Almanya Bundesliga": "soccer_germany_bundesliga",
    "Almanya 2. Bundesliga": "soccer_germany_bundesliga2",
    "Almanya 3. Lig": "soccer_germany_liga3",
    "Almanya Kupası": "soccer_germany_dfb_pokal",
    "İspanya La Liga": "soccer_spain_la_liga",
    "İspanya La Liga 2": "soccer_spain_segunda_division",
    "İtalya Serie A": "soccer_italy_serie_a",
    "İtalya Serie B": "soccer_italy_serie_b",
    "İtalya Kupası": "soccer_italy_coppa_italia",
    "Fransa Ligue 1": "soccer_france_ligue_one",
    "Fransa Ligue 2": "soccer_france_ligue_two",
    "Fransa Kupası": "soccer_france_coupe_de_france",
    "Hollanda Eredivisie": "soccer_netherlands_eredivisie",
    "Portekiz Premier Lig": "soccer_portugal_primeira_liga",
    "Belçika Pro Lig": "soccer_belgium_first_div",
    "Türkiye Süper Lig": "soccer_turkey_super_league",
    "Yunanistan Süper Lig": "soccer_greece_super_league",
    "Danimarka Süper Lig": "soccer_denmark_superliga",
    "Norveç Eliteserien": "soccer_norway_eliteserien",
    "İsveç Allsvenskan": "soccer_sweden_allsvenskan",
    "İsviçre Süper Lig": "soccer_switzerland_superleague",
    "Avusturya Bundesliga": "soccer_austria_bundesliga",
    "Polonya Ekstraklasa": "soccer_poland_ekstraklasa",
    "Rusya Premier Lig": "soccer_russia_premier_league",
    "Suudi Arabistan Pro Lig": "soccer_saudi_arabia_pro_league",
    "Brezilya Serie A": "soccer_brazil_campeonato",
    "Arjantin Primera LPF": "soccer_argentina_primera_division",
    "Şili Premier Lig": "soccer_chile_campeonato",
    "Meksika Primera Ligi": "soccer_mexico_ligamx",
    "ABD Major Lig": "soccer_usa_mls",
    "Avustralya A-Ligi": "soccer_australia_aleague",
    "Japonya J1 Lig": "soccer_japan_j_league",
    "Güney Kore K Lig 1": "soccer_korea_kleague1",
    "UEFA Şampiyonlar Ligi": "soccer_uefa_champs_league",
    "UEFA Avrupa Ligi": "soccer_uefa_europa_league",
    "UEFA Avrupa Konferans Ligi": "soccer_uefa_europa_conference_league",
    "UEFA Uluslar Ligi": "soccer_uefa_nations_league",
}
HARIC = re.compile(r"Özel|Haftalık|Kadın|U\d\d|Amatör|Eleme", re.I)


def spor_anahtari(lig: str) -> str | None:
    if HARIC.search(lig):
        return None
    for ad in sorted(LIGLER, key=len, reverse=True):  # "La Liga 2" "La Liga"dan önce denensin
        if lig == ad or lig.startswith(ad + ",") or lig.startswith(ad + " Playoff"):
            return LIGLER[ad]
    return None


def _norm(ad: str) -> str:
    ad = unicodedata.normalize("NFKD", ad.lower()).encode("ascii", "ignore").decode()
    ad = re.sub(r"\b(fc|cf|sc|ac|afc|sv|tsg|vfb|vfl|fk|sk|cd|ud|rc|as|ss|club|de|the|1\.)\b", " ", ad)
    return re.sub(r"[^a-z0-9]+", " ", ad).strip()


def _benzerlik(a: str, b: str) -> float:
    a, b = _norm(a), _norm(b)
    if not a or not b:
        return 0.0
    if a in b or b in a:
        return 0.95
    return difflib.SequenceMatcher(None, a, b).ratio()


def _oku() -> dict:
    try:
        return json.loads(ONBELLEK.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _gunluk_butce(o: dict) -> int:
    """Kalan krediyi, bir sonraki aylık yenilenmeye kadar kalan günlere böler."""
    kalan = o.get("kalan", 500)
    bas = date.fromisoformat(o.get("donem_baslangic", date.today().isoformat()))
    yenilenme = (bas.replace(day=1) + timedelta(days=32)).replace(day=min(bas.day, 28))
    gun = max((yenilenme - datetime.now(TR).date()).days, 1)
    return max(kalan // gun - 2, 0) if kalan > 10 else 0  # 10 krediyi yedekte tut


def _cek(anahtar: str, spor: str, o: dict) -> list | None:
    url = (f"https://api.the-odds-api.com/v4/sports/{spor}/odds/?apiKey={anahtar}"
           "&regions=eu&markets=h2h&oddsFormat=decimal&bookmakers=pinnacle")
    try:
        with urllib.request.urlopen(url, timeout=60) as r:
            veri = json.loads(r.read().decode("utf-8"))
            kalan = r.headers.get("x-requests-remaining")
    except urllib.error.HTTPError as e:
        print(f"Pinnacle {spor}: HTTP {e.code}")
        return None
    if kalan is not None:
        kalan = int(float(kalan))
        if kalan > o.get("kalan", 0) + 5:  # kredi yenilenmiş -> yeni dönem
            o["donem_baslangic"] = date.today().isoformat()
        o["kalan"] = kalan
    return veri


def ekle(maclar: list[dict]) -> str:
    """Maçlara m['pin'] = {'adil': [p1,px,p2], 'oran': [...], 'yas': dk} ekler. Durum metni döndürür."""
    if not ANAHTAR.exists():
        return ""
    anahtar = ANAHTAR.read_text(encoding="utf-8").strip()
    o = _oku()
    o.setdefault("donem_baslangic", date.today().isoformat())
    o.setdefault("ligler", {})
    bugun = datetime.now(TR).date().isoformat()
    if o.get("gun") != bugun:
        o["gun"], o["bugun_harcanan"] = bugun, 0
    simdi = time.time()

    # Hangi ligler yenilensin? İlk maçına PENCERE saatten az kalan ve 12 saattir çekilmemiş ligler.
    # Maça yakın çekmek hem krediyi güne yayar hem de oranın en güncel hâlini getirir.
    PENCERE = 4 * 3600
    en_yakin: dict[str, float] = {}
    sayi: dict[str, int] = {}
    for m in maclar:
        spor = spor_anahtari(m["lig"])
        if spor and simdi < m["ts"] < simdi + PENCERE:
            en_yakin[spor] = min(en_yakin.get(spor, m["ts"]), m["ts"])
            sayi[spor] = sayi.get(spor, 0) + 1
    adaylar = [(-sayi[s], ts, s) for s, ts in en_yakin.items()
               if simdi - o["ligler"].get(s, {}).get("zaman", 0) > 12 * 3600]
    butce = _gunluk_butce(o) - o["bugun_harcanan"]
    for _, _, spor in sorted(adaylar):  # kredi başına en çok maç getiren lig önce
        if butce <= 0:
            break
        veri = _cek(anahtar, spor, o)
        if veri is None:
            continue
        o["bugun_harcanan"] += 1
        butce -= 1
        olaylar = []
        for e in veri:
            for b in e.get("bookmakers", []):
                for mk in b.get("markets", []):
                    if mk["key"] == "h2h":
                        f = {x["name"]: x["price"] for x in mk["outcomes"]}
                        olaylar.append({"ts": datetime.fromisoformat(e["commence_time"].replace("Z", "+00:00")).timestamp(),
                                        "ev": e["home_team"], "dep": e["away_team"],
                                        "oran": [f.get(e["home_team"]), f.get("Draw"), f.get(e["away_team"])]})
        o["ligler"][spor] = {"zaman": simdi, "olaylar": olaylar}
    ONBELLEK.write_text(json.dumps(o, ensure_ascii=False), encoding="utf-8")

    # Eşleştirme: aynı lig, başlama saati ±20 dk, takım adları benzer.
    eslesen = 0
    for m in maclar:
        spor = spor_anahtari(m["lig"])
        lig = o["ligler"].get(spor) if spor else None
        if not lig:
            continue
        en_iyi, skor = None, 0.0
        for e in lig["olaylar"]:
            if abs(e["ts"] - m["ts"]) > 20 * 60 or not all(e["oran"]):
                continue
            s = (_benzerlik(m["ev"], e["ev"]) + _benzerlik(m["dep"], e["dep"])) / 2
            if s > skor:
                en_iyi, skor = e, s
        if en_iyi and skor >= 0.55:
            ters = sum(1 / x for x in en_iyi["oran"])
            m["pin"] = {"oran": en_iyi["oran"], "adil": [round(1 / x / ters, 4) for x in en_iyi["oran"]],
                        "yas": round((simdi - lig["zaman"]) / 60), "ad": f'{en_iyi["ev"]} – {en_iyi["dep"]}'}
            eslesen += 1
    return (f"Pinnacle: {eslesen} maç eşleşti · bugün {o['bugun_harcanan']} kredi harcandı · "
            f"kalan {o.get('kalan', '?')} kredi")
