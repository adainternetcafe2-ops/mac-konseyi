"""Maç Konseyi veri hattı (iddaa bülteni + güç puanı modeli + otomatik yorum).

Her çalıştırmada:
  1. iddaa.com bülteninden bugün/yarın oynanacak popüler lig ve UEFA maçlarını alır (Bahis Analiz'in gunluk.py kodu).
  2. Piyasa olasılığını (kesinti çıkarılmış İddaa oranı) ve geçmişte benzer oranlı maçların sonuçlarını hesaplar.
  3. Takımların güç puanını (ClubElo ölçeği; arşivden alınıp football-data sonuçlarıyla güncellenir) bulur,
     Elo farkından bağımsız bir 1X2 tahmini yapar. Farklı liglerden takımlar da aynı ölçekte karşılaştırılır.
  4. Etiket ve Türkçe yorum üretir (yapay zekâ çağrısı yok), her etiketin geçmiş karnesini tutar.
Çıktı: docs/data.json, kayıt: docs/arsiv.json
"""
from __future__ import annotations

import difflib
import io
import json
import math
import os
import sys
import time
import urllib.request
from datetime import datetime, timedelta, timezone

import numpy as np
import pandas as pd
from sklearn.linear_model import LogisticRegression

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import gunluk as G  # noqa: E402
from bahis_test import VERI, veri_yukle  # noqa: E402
from pinnacle import _benzerlik, _norm  # noqa: E402

KOK = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DOCS = os.path.join(KOK, "docs")
TR = timezone(timedelta(hours=3))

# İddaa lig adı başlangıcı -> sekme grubu
POPULER = [
    ("UEFA Şampiyonlar Ligi", "UEFA"), ("UEFA Avrupa Ligi", "UEFA"), ("UEFA Konferans Ligi", "UEFA"),
    ("UEFA Avrupa Konferans Ligi", "UEFA"), ("UEFA Uluslar Ligi", "UEFA"),
    ("Türkiye Süper Lig", "Türkiye"), ("Türkiye 1. Lig", "Türkiye"), ("Türkiye Kupası", "Türkiye"),
    ("İngiltere Premier Lig", "İngiltere"), ("İngiltere Championship", "İngiltere"), ("İngiltere FA Kupası", "İngiltere"),
    ("İngiltere EFL Kupası", "İngiltere"), ("İngiltere Lig Kupası", "İngiltere"),
    ("İspanya La Liga", "İspanya"), ("İspanya Kral Kupası", "İspanya"),
    ("İtalya Serie A", "İtalya"), ("İtalya Kupası", "İtalya"),
    ("Almanya Bundesliga", "Almanya"), ("Almanya Kupası", "Almanya"),
    ("Fransa Ligue 1", "Fransa"), ("Fransa Kupası", "Fransa"),
    ("Hollanda Eredivisie", "Diğer"), ("Portekiz Premier Lig", "Diğer"), ("Belçika Pro Lig", "Diğer"),
    ("İskoçya Premiership", "Diğer"), ("Suudi Arabistan Pro Lig", "Diğer"), ("Yunanistan Süper Lig", "Diğer"),
]
HARIC = ("Kadın", "U19", "U21", "U23", "Gençlik", "Rezerv", "Amatör")
GRUPLAR = ["UEFA", "Türkiye", "İngiltere", "İspanya", "İtalya", "Almanya", "Fransa", "Diğer"]

# football-data.co.uk: güç puanını Eylül'den bugüne güncellemek için lig sonuçları
FD_LIGLER = ["E0", "E1", "SC0", "D1", "D2", "I1", "I2", "SP1", "SP2", "F1", "F2", "N1", "B1", "P1", "T1", "G1"]


def grup(lig: str) -> str | None:
    if any(h in lig for h in HARIC):
        return None
    for ad, g in POPULER:
        if lig == ad or lig.startswith(ad):
            return g
    return None


# ----------------------------------------------------------------------------- güç puanı (Elo)

def _indir(url: str, sure: int = 60) -> bytes | None:
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 mac-konseyi"})
        with urllib.request.urlopen(req, timeout=sure) as r:
            return r.read()
    except Exception as e:
        print("indirilemedi", url, e)
        return None


def elo_tablosu() -> tuple[dict, pd.DataFrame]:
    """Arşivdeki son ClubElo puanları + sonrasındaki lig sonuçlarıyla güncelleme."""
    if not VERI.exists():
        veri_yukle()
    ham = pd.read_csv(VERI, low_memory=False, usecols=["MatchDate", "HomeTeam", "AwayTeam", "HomeElo", "AwayElo",
                                                        "FTHome", "FTAway", "FTResult"])
    ham["MatchDate"] = pd.to_datetime(ham.MatchDate)
    elo, tarih = {}, {}
    for r in ham.dropna(subset=["HomeElo", "AwayElo"]).itertuples():
        elo[r.HomeTeam], tarih[r.HomeTeam] = r.HomeElo, r.MatchDate
        elo[r.AwayTeam], tarih[r.AwayTeam] = r.AwayElo, r.MatchDate
    son = ham.MatchDate.max()
    # arşivden sonraki sonuçlar (football-data, güncel sezon)
    bugun = datetime.now(TR)
    y = bugun.year if bugun.month >= 7 else bugun.year - 1
    sezon = f"{y % 100:02d}{(y + 1) % 100:02d}"
    yeni = []
    for k in FD_LIGLER:
        b = _indir(f"https://www.football-data.co.uk/mmz4281/{sezon}/{k}.csv")
        if not b:
            continue
        try:
            d = pd.read_csv(io.BytesIO(b), encoding="latin-1", on_bad_lines="skip")
            d["Date"] = pd.to_datetime(d["Date"], dayfirst=True, errors="coerce")
            yeni.append(d[["Date", "HomeTeam", "AwayTeam", "FTHG", "FTAG"]].dropna())
        except Exception as e:
            print("okunamadı", k, e)
    guncellenen = 0
    if yeni:
        d = pd.concat(yeni).sort_values("Date")
        d = d[d.Date > son]
        for r in d.itertuples():
            h, a = r.HomeTeam, r.AwayTeam
            if h not in elo or a not in elo:
                continue
            beklenen = 1 / (1 + 10 ** (-(elo[h] - elo[a] + 65) / 400))
            s = 1.0 if r.FTHG > r.FTAG else 0.5 if r.FTHG == r.FTAG else 0.0
            k_ = 20 * math.sqrt(1 + abs(r.FTHG - r.FTAG))
            elo[h] += k_ * (s - beklenen); elo[a] -= k_ * (s - beklenen)
            tarih[h] = tarih[a] = r.Date
            guncellenen += 1
    print(f"Güç puanı: {len(elo)} takım, arşiv sonu {son:%Y-%m-%d}, sonrasında {guncellenen} maçla güncellendi")
    tablo = {t: (elo[t], tarih[t]) for t in elo}
    return tablo, ham


def elo_modeli(ham: pd.DataFrame):
    d = ham.dropna(subset=["HomeElo", "AwayElo", "FTResult"])
    d = d[d.MatchDate >= "2012-07-01"]
    x = ((d.HomeElo - d.AwayElo) / 100).to_numpy()
    X = np.column_stack([x, x ** 2])
    y = d.FTResult.map({"H": 0, "D": 1, "A": 2}).to_numpy()
    m = LogisticRegression(max_iter=1000).fit(X, y)
    return lambda fark: m.predict_proba(np.array([[fark / 100, (fark / 100) ** 2]]))[0]


ALIAS = {"b dortmund": "dortmund", "m gladbach": "m'gladbach", "b leverkusen": "leverkusen",
         "inter": "inter", "psg": "paris sg", "paris saint germain": "paris sg", "man city": "man city",
         "manchester city": "man city", "manchester united": "man united", "man utd": "man united",
         "atletico madrid": "ath madrid", "athletic bilbao": "ath bilbao", "real sociedad": "sociedad",
         "nottingham forest": "nott'm forest", "wolverhampton": "wolves", "sporting lizbon": "sp lisbon",
         "sporting cp": "sp lisbon", "marsilya": "marseille", "union saint gilloise": "st gilloise",
         "bayern munih": "bayern munich", "braga": "sp braga", "queens park rangers": "qpr", "west bromwich": "west brom", "kopenhag": "fc copenhagen", "brugge": "club brugge", "benfica": "benfica", "porto": "porto", "crvena zvezda": "crvena zvezda"}


GENEL = {"city", "county", "rovers", "town", "athletic", "calcio", "real", "rb", "agf", "kaa", "nec", "vigo",
         "athens", "eindhoven", "bialystok", "wanderers", "albion", "hotspur", "united", "sporting"}


def takim_bul(ad: str, adaylar: list[str], normlar: dict) -> str | None:
    """İddaa takım adını arşivdeki adla eşleştirir. Emin olunamayan eşleşme kullanılmaz."""
    n = _norm(ad)
    n = _norm(ALIAS.get(n, n))
    if n in normlar:
        return normlar[n]
    tn = set(n.split())
    en, puan = None, 0.0
    for k, a in normlar.items():
        tk = set(k.split())
        kisa, uzun = (tn, tk) if len(tn) <= len(tk) else (tk, tn)
        if kisa and kisa <= uzun and all(t in GENEL or t.isdigit() for t in uzun - kisa):
            p = 0.97
        else:
            p = difflib.SequenceMatcher(None, n, k).ratio()
        if p > puan:
            en, puan = a, p
    return en if puan >= 0.86 else None


# ----------------------------------------------------------------------------- analiz ve yorum

def yuzde(x: float) -> str:
    return f"%{round(x * 100)}"


def etiket_ve_yorum(m: dict) -> None:
    if min(m["ms"]) < 1.02:  # İddaa bu maçta oranı kapatmış (1.00): olasılıklar anlamsız
        m["etiketler"], m["yorum"] = [], "İddaa bu maçın oranlarını şu an kapatmış; analiz yapılmadı."
        return
    p = m["olas"]
    i = int(np.argmax(p))
    taraf = [m["ev"], "Beraberlik", m["dep"]]
    adlar = ["MS 1", "MS X", "MS 2"]
    etiketler, yorum = [], []
    belirsiz = max(p) < 0.45
    if belirsiz:
        yorum.append(f"Dengeli maç: piyasa favoriyi yalnızca {yuzde(max(p))} görüyor, sonuç belirsiz.")
    else:
        yorum.append(f"Piyasanın favorisi {taraf[i] if i != 1 else 'beraberlik'} ({yuzde(p[i])}).")
    e = m.get("elo")
    if e:
        mp = e["model"]
        j = int(np.argmax([mp[0] - p[0], mp[1] - p[1], mp[2] - p[2]]))
        fark = mp[j] - p[j]
        if abs(mp[i] - p[i]) < 0.05:
            yorum.append(f"Güç puanı modeli de aynı tabloyu çiziyor ({adlar[i]} {yuzde(mp[i])}).")
        if fark >= 0.08:
            yorum.append(f"Güç puanına göre {adlar[j]} piyasanın düşündüğünden daha olası: model {yuzde(mp[j])}, piyasa {yuzde(p[j])}.")
            etiketler.append({"tur": "model", "sec": adlar[j], "metin": f"Model farkı: {adlar[j]} +{round(fark * 100)} puan"})
        if p[i] >= 0.60 and mp[i] >= 0.55:
            etiketler.append({"tur": "guclu", "sec": adlar[i], "metin": f"Güçlü favori: {adlar[i]}"})
            yorum.append(f"{adlar[i]} hem piyasada hem modelde açık favori; tutma ihtimali yüksek ama oran ({m['ms'][i]:.2f}) düşük.")
    else:
        yorum.append("Takımlardan birinin güncel güç puanı yok; model tahmini yapılmadı.")
        if p[i] >= 0.62:
            etiketler.append({"tur": "guclu", "sec": adlar[i], "metin": f"Güçlü favori: {adlar[i]}"})
    # Not: "geçmişte benzer maçlar"a dayalı Alt/Üst ve KG etiketleri 1.950 maçlık testte ters çalıştı
    # (%35-42 tuttu), bu yüzden öneri olarak gösterilmez; sayılar kartta bilgi olarak durur.
    m["etiketler"] = etiketler
    m["yorum"] = " ".join(yorum)


def oran_bul(m: dict, sec: str) -> float | None:
    t = {"MS 1": m["ms"][0], "MS X": m["ms"][1], "MS 2": m["ms"][2]}
    if m.get("au"):
        t["2.5 Alt"], t["2.5 Üst"] = m["au"]
    if m.get("kg"):
        t["KG Var"], t["KG Yok"] = m["kg"]
    return t.get(sec)


def tuttu_mu(sec: str, ms) -> bool:
    e, d = ms
    return {"MS 1": e > d, "MS X": e == d, "MS 2": e < d, "2.5 Üst": e + d > 2.5, "2.5 Alt": e + d < 2.5,
            "KG Var": e > 0 and d > 0, "KG Yok": not (e > 0 and d > 0)}[sec]


def karne(arsiv: list[dict]) -> dict:
    k = {t: {"n": 0, "tut": 0, "kar": 0.0} for t in ("guclu", "model", "gol", "hepsi")}
    ms_dogru = ms_n = model_dogru = model_n = 0
    for m in arsiv:
        s = m.get("skor") or {}
        if not s.get("bitti") or None in (s.get("ms") or [None]):
            continue
        ms = s["ms"]
        y = 0 if ms[0] > ms[1] else 1 if ms[0] == ms[1] else 2
        ms_n += 1
        ms_dogru += int(np.argmax(m["olas"]) == y)
        if m.get("elo"):
            model_n += 1
            model_dogru += int(np.argmax(m["elo"]["model"]) == y)
        for e in m.get("etiketler", []):
            o = oran_bul(m, e["sec"])
            if not o:
                continue
            for t in (e["tur"], "hepsi"):
                k[t]["n"] += 1
                if tuttu_mu(e["sec"], ms):
                    k[t]["tut"] += 1
                    k[t]["kar"] += o - 1
                else:
                    k[t]["kar"] -= 1
    for v in k.values():
        v["kar"] = round(v["kar"], 2)
    return {"etiket": k, "ms_n": ms_n, "piyasa_dogru": ms_dogru, "model_n": model_n, "model_dogru": model_dogru}


# 1.950 maçlık geriye dönük test (Bahis Analiz kaydı, Aralık 2026), İddaa oranlarıyla 1'er birim
TEST = {"guclu": {"n": 311, "tut": 0.707, "roi": -0.161}, "model": {"n": 88, "tut": 0.364, "roi": -0.009}}


def main() -> None:
    os.makedirs(DOCS, exist_ok=True)
    print("İddaa bülteni çekiliyor…")
    maclar = [m for m in G.bulten_cek() if grup(m["lig"])]
    print(f"{len(maclar)} popüler maç")
    arsiv_v = G.arsiv_hazirla()
    tablo, ham = elo_tablosu()
    olasilik = elo_modeli(ham)
    adlar = list(tablo)
    normlar = {_norm(a): a for a in adlar}
    eslesen = 0
    for m in maclar:
        m["grup"] = grup(m["lig"])
        G.analiz(m, arsiv_v)
        h, a = takim_bul(m["ev"], adlar, normlar), takim_bul(m["dep"], adlar, normlar)
        eski = pd.Timestamp(datetime.now(TR).date()) - pd.Timedelta(days=150)
        if h and a and (tablo[h][1] < eski or tablo[a][1] < eski):  # 5 aydan eski puan: güvenilmez
            h = a = None
        if h and a and h != a:
            eh, ea = tablo[h][0], tablo[a][0]
            mp = olasilik(eh - ea)
            if max(abs(mp[0] - m["olas"][0]), abs(mp[2] - m["olas"][2])) > 0.35:
                print("Eşleşme şüpheli, model kullanılmadı:", m["ev"], "->", h, "|", m["dep"], "->", a)
                mp = None
        else:
            mp = None
        if mp is not None:
            m["elo"] = {"ev": round(eh), "dep": round(ea), "ev_ad": h, "dep_ad": a,
                        "model": [round(float(x), 4) for x in mp],
                        "guncel": min(tablo[h][1], tablo[a][1]).strftime("%Y-%m-%d")}
            eslesen += 1
        etiket_ve_yorum(m)
        m.pop("benzer", None)
    print(f"Güç puanı eşleşen maç: {eslesen}/{len(maclar)}")

    # arşiv: tahminleri sakla, sonuçları işle
    yol = os.path.join(DOCS, "arsiv.json")
    try:
        arsiv = {m["id"]: m for m in json.load(open(yol, encoding="utf-8"))}
    except Exception:
        arsiv = {}
    simdi = time.time()
    for m in maclar:
        if m["ts"] > simdi:  # sadece başlamamış maçların tahmini güncellenir
            arsiv[m["id"]] = m  # en güncel tahmin (eski alanlar taşınmasın)
    son3 = [m for m in arsiv.values() if simdi - 3 * 86400 < m["ts"] < simdi]
    G.sonuclari_ekle(son3)
    arsiv_l = sorted(arsiv.values(), key=lambda m: m["ts"])[-6000:]
    json.dump(arsiv_l, open(yol, "w", encoding="utf-8"), ensure_ascii=False)

    gosterilen = [m for m in arsiv_l if m["ts"] > simdi - 3 * 3600 or (simdi - 2 * 86400 < m["ts"] and m.get("skor"))]
    veri = {"guncelleme": datetime.now(TR).strftime("%Y-%m-%d %H:%M"), "gruplar": GRUPLAR,
            "maclar": [m for m in gosterilen if m["ts"] > simdi - 3 * 3600],
            "biten": [m for m in gosterilen if (m.get("skor") or {}).get("bitti")][-60:],
            "karne": karne(arsiv_l), "test": TEST}
    json.dump(veri, open(os.path.join(DOCS, "data.json"), "w", encoding="utf-8"), ensure_ascii=False)
    print("Yazıldı:", len(veri["maclar"]), "maç")


if __name__ == "__main__":
    main()
