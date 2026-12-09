"""Bahis stratejisi geriye dönük test aracı.

Kullanım:
    python bahis_test.py                 # stratejiler.json'daki her şeyi test eder, rapor.html yazar
    python bahis_test.py --guncelle      # veriyi GitHub'dan yeniden indirir, sonra test eder
    python bahis_test.py --kosullar      # 'kosul' içinde kullanılabilecek alanları listeler

Veri: github.com/xgabora/Club-Football-Match-Data (MIT lisansı),
kaynağı football-data.co.uk. Oranlar: Bet365 ve ~17 şirketin en iyisi (Max).
"""

from __future__ import annotations

import argparse
import html
import json
import math
import sys
import urllib.request
from pathlib import Path

import numpy as np
import pandas as pd

KLASOR = Path(__file__).resolve().parent
VERI = KLASOR / "data" / "Matches.csv"
VERI_URL = "https://raw.githubusercontent.com/xgabora/Club-Football-Match-Data/main/data/Matches.csv"

LIG_ADLARI = {
    "E0": "İngiltere Premier Lig", "E1": "İngiltere Championship", "E2": "İngiltere League One",
    "E3": "İngiltere League Two", "EC": "İngiltere National League", "SC0": "İskoçya Premiership",
    "SC1": "İskoçya Championship", "SC2": "İskoçya League One", "SC3": "İskoçya League Two",
    "D1": "Bundesliga", "D2": "2. Bundesliga", "I1": "Serie A", "I2": "Serie B", "SP1": "LaLiga",
    "SP2": "LaLiga 2", "F1": "Ligue 1", "F2": "Ligue 2", "N1": "Eredivisie", "B1": "Belçika Pro Lig",
    "P1": "Portekiz Liga", "T1": "Süper Lig", "G1": "Yunanistan Süper Lig", "ARG": "Arjantin",
    "AUT": "Avusturya", "BRA": "Brezilya", "CHN": "Çin", "DEN": "Danimarka", "FIN": "Finlandiya",
    "IRL": "İrlanda", "JAP": "Japonya", "MEX": "Meksika", "NOR": "Norveç", "POL": "Polonya",
    "ROM": "Romanya", "RUS": "Rusya", "SUI": "İsviçre", "SWE": "İsveç", "USA": "ABD MLS",
}

KOSUL_ALANLARI = {
    "lig": "Lig kodu (örn. 'T1' Süper Lig, 'E0' Premier Lig)",
    "oran_1 / oran_x / oran_2": "Bet365 maç sonucu oranları",
    "en_iyi_1 / en_iyi_x / en_iyi_2": "~17 şirketin en yüksek oranı",
    "oran_ust / oran_alt": "Bet365 2.5 üst / alt oranları",
    "fav_oran": "Favori tarafın (ev ya da deplasman) Bet365 oranı",
    "olas_1 / olas_x / olas_2": "Oranlardan çıkan kesintisiz olasılık (0-1)",
    "marj": "Bahis şirketinin kesintisi (0.05 = %5)",
    "ev_elo / dep_elo / elo_fark": "Elo güç puanları ve farkı (ev - deplasman)",
    "ev_form3 / ev_form5 / dep_form3 / dep_form5": "Son 3/5 maçta toplanan puan",
    "ev_gol_at5 / ev_gol_ye5 / dep_gol_at5 / dep_gol_ye5": "Son 5 maçta atılan / yenen gol (toplam)",
}


# ----------------------------------------------------------------------------- veri

def veri_indir() -> None:
    VERI.parent.mkdir(parents=True, exist_ok=True)
    print("Veri indiriliyor…", VERI_URL)
    req = urllib.request.Request(VERI_URL, headers={"User-Agent": "bahis-test/1.0"})
    with urllib.request.urlopen(req, timeout=300) as r:
        icerik = r.read()
    VERI.write_bytes(icerik)
    print(f"Tamam: {len(icerik) / 1e6:.1f} MB")


def son5_ozellikleri(d: pd.DataFrame) -> pd.DataFrame:
    """Her takımın maçtan ÖNCEKİ son 5 maçındaki attığı/yediği goller (sızıntı yok)."""
    ev = pd.DataFrame({"idx": d.index, "tarih": d.tarih, "takim": d.ev, "at": d.ev_gol, "ye": d.dep_gol, "taraf": "ev"})
    dep = pd.DataFrame({"idx": d.index, "tarih": d.tarih, "takim": d.dep, "at": d.dep_gol, "ye": d.ev_gol, "taraf": "dep"})
    uzun = pd.concat([ev, dep]).sort_values(["takim", "tarih", "idx"], kind="mergesort")
    g = uzun.groupby("takim", sort=False)
    uzun["at5"] = g["at"].transform(lambda s: s.shift(1).rolling(5, min_periods=5).sum())
    uzun["ye5"] = g["ye"].transform(lambda s: s.shift(1).rolling(5, min_periods=5).sum())
    sonuc = pd.DataFrame(index=d.index)
    for taraf in ("ev", "dep"):
        p = uzun[uzun.taraf == taraf].set_index("idx")
        sonuc[f"{taraf}_gol_at5"] = p["at5"]
        sonuc[f"{taraf}_gol_ye5"] = p["ye5"]
    return sonuc


def veri_yukle() -> pd.DataFrame:
    if not VERI.exists():
        veri_indir()
    ham = pd.read_csv(VERI, low_memory=False)
    d = pd.DataFrame({
        "lig": ham.Division,
        "tarih": pd.to_datetime(ham.MatchDate),
        "ev": ham.HomeTeam, "dep": ham.AwayTeam,
        "ev_gol": ham.FTHome, "dep_gol": ham.FTAway, "sonuc": ham.FTResult,
        "ev_elo": ham.HomeElo, "dep_elo": ham.AwayElo,
        "ev_form3": ham.Form3Home, "ev_form5": ham.Form5Home,
        "dep_form3": ham.Form3Away, "dep_form5": ham.Form5Away,
        "oran_1": ham.OddHome, "oran_x": ham.OddDraw, "oran_2": ham.OddAway,
        "en_iyi_1": ham.MaxHome, "en_iyi_x": ham.MaxDraw, "en_iyi_2": ham.MaxAway,
        "oran_ust": ham.Over25, "oran_alt": ham.Under25,
        "en_iyi_ust": ham.MaxOver25, "en_iyi_alt": ham.MaxUnder25,
    })
    d = d.dropna(subset=["ev_gol", "dep_gol", "sonuc"])
    # Aynı maçın iki kez yer alması (Tahminsel'deki sorun) — garantiye al
    d = d.drop_duplicates(subset=["lig", "tarih", "ev", "dep"]).sort_values(["tarih", "lig"]).reset_index(drop=True)
    # Geçersiz oranları temizle
    for c in [c for c in d.columns if c.startswith(("oran_", "en_iyi_"))]:
        d.loc[~(d[c] > 1.0), c] = np.nan
    d["elo_fark"] = d.ev_elo - d.dep_elo
    ters = 1 / d.oran_1 + 1 / d.oran_x + 1 / d.oran_2
    d["marj"] = ters - 1
    d["olas_1"] = (1 / d.oran_1) / ters
    d["olas_x"] = (1 / d.oran_x) / ters
    d["olas_2"] = (1 / d.oran_2) / ters
    d["fav_oran"] = np.fmin(d.oran_1, d.oran_2)
    d = d.join(son5_ozellikleri(d))
    return d


# ----------------------------------------------------------------------------- bahis

def kazandi_mi(d: pd.DataFrame, bahis: str) -> pd.Series:
    toplam = d.ev_gol + d.dep_gol
    return {
        "1": d.sonuc == "H", "X": d.sonuc == "D", "2": d.sonuc == "A",
        "1X": d.sonuc != "A", "X2": d.sonuc != "H",
        "ust25": toplam > 2.5, "alt25": toplam < 2.5,
    }[bahis]


def oran_sutunu(d: pd.DataFrame, bahis: str, kaynak: str) -> pd.Series:
    on = "en_iyi_" if kaynak == "en_iyi" else "oran_"
    if bahis in ("1", "X", "2"):
        return d[on + bahis.lower()]
    if bahis in ("ust25", "alt25"):
        return d[on + bahis[:3]]
    if bahis == "1X":
        return 1 / (1 / d[on + "1"] + 1 / d[on + "x"])
    if bahis == "X2":
        return 1 / (1 / d[on + "x"] + 1 / d[on + "2"])
    raise ValueError(f"Bilinmeyen bahis türü: {bahis}")


def basit_strateji(d: pd.DataFrame, s: dict) -> pd.DataFrame:
    secim = d
    if s.get("ligler"):
        secim = secim[secim.lig.isin(s["ligler"])]
    if s.get("kosul"):
        secim = secim.query(s["kosul"], engine="python")
    kaynak = s.get("oran", "bet365")
    if s["bahis"] == "favori":
        ev_fav = secim.oran_1 <= secim.oran_2
        oran = np.where(ev_fav, oran_sutunu(secim, "1", kaynak), oran_sutunu(secim, "2", kaynak))
        kazan = np.where(ev_fav, secim.sonuc == "H", secim.sonuc == "A")
        secilen = np.where(ev_fav, "1", "2")
    else:
        oran = oran_sutunu(secim, s["bahis"], kaynak).to_numpy()
        kazan = kazandi_mi(secim, s["bahis"]).to_numpy()
        secilen = np.full(len(secim), s["bahis"])
    b = pd.DataFrame({"tarih": secim.tarih.to_numpy(), "lig": secim.lig.to_numpy(),
                      "mac": (secim.ev + " - " + secim.dep).to_numpy(), "secim": secilen,
                      "oran": oran, "kazandi": kazan})
    return b.dropna(subset=["oran"])


def benzer_oran_stratejisi(d: pd.DataFrame, s: dict, bas: pd.Timestamp) -> pd.DataFrame:
    """Tahminsel'in yöntemi: oranları ±tolerans içinde olan GEÇMİŞ maçlarda bir sonuç,
    oranın ima ettiğinden en az 'min_avantaj' daha sık çıkmışsa o sonuca oyna."""
    tol, min_n, min_av = s.get("tolerans", 0.10), s.get("min_ornek", 30), s.get("min_avantaj", 0.05)
    kaynak = s.get("oran", "bet365")
    gecmis = d.dropna(subset=["oran_1", "oran_x", "oran_2"]).sort_values("oran_1", kind="mergesort")
    H, D, A = (gecmis[c].to_numpy() for c in ("oran_1", "oran_x", "oran_2"))
    T = gecmis.tarih.to_numpy()
    R = gecmis.sonuc.to_numpy()
    hedef = d[(d.tarih >= bas)].dropna(subset=["oran_1", "oran_x", "oran_2"])
    if s.get("ligler"):
        hedef = hedef[hedef.lig.isin(s["ligler"])]
    satirlar = []
    for m in hedef.itertuples():
        lo, hi = np.searchsorted(H, [m.oran_1 - tol - 1e-9, m.oran_1 + tol + 1e-9])
        sl = slice(lo, hi)
        maske = (np.abs(D[sl] - m.oran_x) <= tol + 1e-9) & (np.abs(A[sl] - m.oran_2) <= tol + 1e-9) & (T[sl] < np.datetime64(m.tarih))
        n = int(maske.sum())
        if n < min_n:
            continue
        r = R[sl][maske]
        en_iyi, en_av = None, min_av
        for kod, harf, oran in (("1", "H", m.oran_1), ("X", "D", m.oran_x), ("2", "A", m.oran_2)):
            av = (r == harf).mean() - 1 / oran
            if av >= en_av:
                en_iyi, en_av = (kod, harf), av
        if en_iyi is None:
            continue
        kod, harf = en_iyi
        oran = getattr(m, ("en_iyi_" if kaynak == "en_iyi" else "oran_") + kod.lower())
        if not (oran > 1):
            continue
        satirlar.append((m.tarih, m.lig, f"{m.ev} - {m.dep}", kod, oran, m.sonuc == harf, n))
    return pd.DataFrame(satirlar, columns=["tarih", "lig", "mac", "secim", "oran", "kazandi", "ornek"])


# ----------------------------------------------------------------------------- ölçüm

def olc(b: pd.DataFrame, carpan: float = 1.0) -> dict:
    n = len(b)
    if n == 0:
        return {"n": 0}
    oran = b.oran.to_numpy() * carpan
    getiri = np.where(b.kazandi.to_numpy(), oran - 1, -1.0)
    ort, sd = getiri.mean(), getiri.std(ddof=1) if n > 1 else 0.0
    se = sd / math.sqrt(n) if n > 1 else float("nan")
    z = ort / se if se and se > 0 else 0.0
    return {
        "n": n, "kazanan": int(b.kazandi.sum()), "isabet": b.kazandi.mean(),
        "ort_oran": oran.mean(), "kar": getiri.sum(), "roi": ort,
        "roi_alt": ort - 1.96 * se, "roi_ust": ort + 1.96 * se,
        # tek yönlü: "gerçekten kârlı" olma ihtimalinin şansla açıklanabilirliği
        "p": 0.5 * math.erfc(z / math.sqrt(2)),
    }


def karar(gel: dict, kon: dict, idd: dict) -> tuple[str, str]:
    if kon.get("n", 0) < 100:
        return "belirsiz", "Kontrol döneminde 100'den az bahis var; karar vermek için yetersiz."
    if kon["roi"] <= 0:
        return "zarar", "Kontrol döneminde zarar ettiriyor."
    if kon["roi_alt"] <= 0 or kon["p"] > 0.05:
        return "sans", "Kontrol döneminde artıda ama bu fark şansla açıklanabilir (istatistiksel olarak anlamlı değil)."
    if gel.get("roi", -1) <= 0:
        return "sans", "Sadece kontrol döneminde artıda; geliştirme döneminde zarar ediyordu — tutarsız."
    if idd.get("roi", -1) <= 0:
        return "iddaa_zarar", "Yabancı oranlarla artıda, ama İddaa oranlarıyla (varsayım) zarara dönüyor."
    return "aday", "Her iki dönemde de anlamlı şekilde artıda. Yine de önce kağıt üzerinde takip edin."


# ----------------------------------------------------------------------------- rapor

def yuzde(x: float, isaret: bool = True) -> str:
    if x is None or (isinstance(x, float) and math.isnan(x)):
        return "—"
    s = f"{x * 100:+.1f}%" if isaret else f"{x * 100:.1f}%"
    return s.replace(".", ",")


def sayi(n: int) -> str:
    return f"{n:,}".replace(",", ".")


def svg_egri(b: pd.DataFrame, gen: int = 640, yuk: int = 150) -> str:
    if len(b) < 2:
        return ""
    b = b.sort_values("tarih", kind="mergesort")
    kum = np.cumsum(np.where(b.kazandi.to_numpy(), b.oran.to_numpy() - 1, -1.0))
    kum = np.concatenate([[0.0], kum])
    adim = max(1, len(kum) // 400)
    y = kum[::adim]
    if y[-1] != kum[-1]:
        y = np.append(y, kum[-1])
    lo, hi = min(y.min(), 0), max(y.max(), 0)
    aralik = (hi - lo) or 1
    pad = 6
    def px(i): return pad + i * (gen - 2 * pad) / (len(y) - 1)
    def py(v): return pad + (hi - v) * (yuk - 2 * pad) / aralik
    noktalar = " ".join(f"{px(i):.1f},{py(v):.1f}" for i, v in enumerate(y))
    renk = "var(--pozitif)" if kum[-1] > 0 else "var(--negatif)"
    return (f'<svg viewBox="0 0 {gen} {yuk}" class="egri" role="img" aria-label="Kümülatif kâr/zarar">'
            f'<line x1="{pad}" x2="{gen - pad}" y1="{py(0):.1f}" y2="{py(0):.1f}" class="sifir"/>'
            f'<polyline points="{noktalar}" fill="none" stroke="{renk}" stroke-width="1.8"/>'
            f'<text x="{gen - pad}" y="{py(kum[-1]) + (-6 if kum[-1] >= 0 else 14):.1f}" text-anchor="end" class="etiket">{kum[-1]:+.0f} birim</text>'
            f'<text x="{pad}" y="{py(0) - 4:.1f}" class="etiket">0</text></svg>')


ROZET = {"zarar": ("Zarar", "kirmizi"), "sans": ("Şans", "sari"), "belirsiz": ("Yetersiz veri", "gri"),
         "iddaa_zarar": ("İddaa'da zarar", "sari"), "aday": ("Aday", "yesil")}


def rapor_yaz(sonuclar: list[dict], ayar: dict, d: pd.DataFrame, yol: Path) -> None:
    bas, kon = ayar["baslangic"], ayar["kontrol_baslangic"]
    aralik = d[d.tarih >= bas]
    marj = aralik.marj.median()
    kartlar, ozet_satir = [], []
    for s in sonuclar:
        t, g, k, i = s["tum"], s["gel"], s["kon"], s["iddaa"]
        etiket, sinif = ROZET[s["karar"]]
        ozet_satir.append(
            f'<tr><td>{html.escape(s["ad"])}</td><td class="sag">{sayi(t.get("n", 0))}</td>'
            f'<td class="sag">{yuzde(t.get("isabet"), False)}</td>'
            f'<td class="sag {"poz" if t.get("roi", 0) > 0 else "neg"}">{yuzde(t.get("roi"))}</td>'
            f'<td class="sag {"poz" if k.get("roi", 0) > 0 else "neg"}">{yuzde(k.get("roi"))}</td>'
            f'<td class="sag {"poz" if i.get("roi", 0) > 0 else "neg"}">{yuzde(i.get("roi"))}</td>'
            f'<td><span class="rozet {sinif}">{etiket}</span></td></tr>')
        sezon_satir = "".join(
            f'<tr><td>{sz}</td><td class="sag">{sayi(m["n"])}</td><td class="sag">{yuzde(m["isabet"], False)}</td>'
            f'<td class="sag {"poz" if m["roi"] > 0 else "neg"}">{yuzde(m["roi"])}</td></tr>'
            for sz, m in s["sezonlar"] if m.get("n"))
        kosul = s["tanim"].get("kosul") or ("benzer oran yöntemi" if s["tanim"].get("tip") == "benzer_oran" else "koşul yok")
        kartlar.append(f"""
<section class="kart">
  <div class="kart-bas"><h3>{html.escape(s["ad"])}</h3><span class="rozet {sinif}">{etiket}</span></div>
  <p class="kucuk"><code>{html.escape(kosul)}</code> · oran: {html.escape(s["tanim"].get("oran", "bet365"))}{" · ligler: " + ", ".join(s["tanim"]["ligler"]) if s["tanim"].get("ligler") else ""}</p>
  <p>{html.escape(s["aciklama"])}</p>
  {svg_egri(s["bahisler"])}
  <div class="izgara">
    <div><span class="kucuk">Bahis</span><b>{sayi(t.get("n", 0))}</b></div>
    <div><span class="kucuk">İsabet</span><b>{yuzde(t.get("isabet"), False)}</b></div>
    <div><span class="kucuk">Ort. oran</span><b>{t.get("ort_oran", float("nan")):.2f}</b></div>
    <div><span class="kucuk">Getiri (ROI)</span><b class="{"poz" if t.get("roi", 0) > 0 else "neg"}">{yuzde(t.get("roi"))}</b></div>
    <div><span class="kucuk">%95 aralık</span><b>{yuzde(t.get("roi_alt"))} … {yuzde(t.get("roi_ust"))}</b></div>
    <div><span class="kucuk">Kontrol dönemi ROI</span><b class="{"poz" if k.get("roi", 0) > 0 else "neg"}">{yuzde(k.get("roi"))}</b></div>
  </div>
  <details><summary>Sezon sezon</summary><table><thead><tr><th>Sezon</th><th class="sag">Bahis</th><th class="sag">İsabet</th><th class="sag">ROI</th></tr></thead><tbody>{sezon_satir}</tbody></table></details>
</section>""")
    sayfa = f"""<!doctype html>
<html lang="tr"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Bahis Strateji Testi</title>
<style>
:root {{ --zemin:#f6f5f1; --kart:#ffffff; --yazi:#1d1d1b; --soluk:#6b6a64; --cizgi:#e3e1da;
  --pozitif:#1f7a4d; --negatif:#b3261e; --sari:#9a6b00; --vurgu:#1f4e79; }}
@media (prefers-color-scheme: dark) {{ :root:not([data-theme="light"]) {{ --zemin:#151614; --kart:#1e1f1c; --yazi:#ecebe6; --soluk:#a09f98; --cizgi:#33342f;
  --pozitif:#5cc48c; --negatif:#f07b72; --sari:#e0b44a; --vurgu:#8cb8e6; }} }}
:root[data-theme="dark"] {{ --zemin:#151614; --kart:#1e1f1c; --yazi:#ecebe6; --soluk:#a09f98; --cizgi:#33342f;
  --pozitif:#5cc48c; --negatif:#f07b72; --sari:#e0b44a; --vurgu:#8cb8e6; }}
* {{ box-sizing:border-box; }}
body {{ margin:0; background:var(--zemin); color:var(--yazi); font:15px/1.55 system-ui,-apple-system,"Segoe UI",sans-serif; }}
main {{ max-width:980px; margin:0 auto; padding:32px 16px 64px; }}
h1 {{ font-size:28px; margin:0 0 4px; }} h2 {{ font-size:19px; margin:36px 0 12px; }} h3 {{ font-size:16px; margin:0; }}
.kucuk {{ color:var(--soluk); font-size:13px; }}
.uyari {{ border-left:4px solid var(--sari); background:var(--kart); padding:12px 16px; border-radius:6px; }}
table {{ width:100%; border-collapse:collapse; font-variant-numeric:tabular-nums; }}
th,td {{ padding:7px 8px; border-bottom:1px solid var(--cizgi); text-align:left; }} th {{ font-size:12px; color:var(--soluk); font-weight:600; }}
.sag {{ text-align:right; }} .poz {{ color:var(--pozitif); }} .neg {{ color:var(--negatif); }}
.tablo-kap {{ overflow-x:auto; background:var(--kart); border-radius:10px; border:1px solid var(--cizgi); }}
.kart {{ background:var(--kart); border:1px solid var(--cizgi); border-radius:10px; padding:16px; margin:14px 0; }}
.kart-bas {{ display:flex; justify-content:space-between; gap:12px; align-items:center; }}
.izgara {{ display:grid; grid-template-columns:repeat(auto-fit,minmax(130px,1fr)); gap:10px; margin:10px 0; }}
.izgara div {{ display:flex; flex-direction:column; }} .izgara b {{ font-size:17px; font-variant-numeric:tabular-nums; }}
.egri {{ width:100%; height:auto; display:block; margin:8px 0; }} .egri .sifir {{ stroke:var(--cizgi); stroke-dasharray:4 4; }}
.egri .etiket {{ fill:var(--soluk); font-size:11px; }}
.rozet {{ font-size:12px; padding:2px 9px; border-radius:99px; white-space:nowrap; font-weight:600; }}
.rozet.kirmizi {{ background:color-mix(in srgb,var(--negatif) 15%,transparent); color:var(--negatif); }}
.rozet.sari {{ background:color-mix(in srgb,var(--sari) 18%,transparent); color:var(--sari); }}
.rozet.yesil {{ background:color-mix(in srgb,var(--pozitif) 15%,transparent); color:var(--pozitif); }}
.rozet.gri {{ background:var(--cizgi); color:var(--soluk); }}
code {{ font-size:12.5px; }} details summary {{ cursor:pointer; color:var(--vurgu); font-size:13px; margin-top:6px; }}
</style></head><body><main>
<h1>Bahis Strateji Testi</h1>
<p class="kucuk">{sayi(len(aralik))} maç · {aralik.lig.nunique()} lig · {aralik.tarih.min():%d.%m.%Y} – {aralik.tarih.max():%d.%m.%Y} · her bahis 1 birim</p>
<p class="uyari">Bahis şirketinin ortalama kesintisi bu veride <b>%{marj * 100:.1f}</b>. Rastgele oynayan biri uzun vadede yaklaşık bu kadar kaybeder.
Bir stratejinin işe yaradığını söyleyebilmek için <b>kontrol döneminde</b> (görmeden test edilen {pd.Timestamp(kon):%d.%m.%Y} sonrası) de artıda kalması ve bunun şansla açıklanamaması gerekir.
"İddaa" sütunu oranları %{(1 - ayar["iddaa_carpani"]) * 100:.0f} düşürerek hesaplanır — bu bir varsayımdır.</p>
<h2>Özet</h2>
<div class="tablo-kap"><table><thead><tr><th>Strateji</th><th class="sag">Bahis</th><th class="sag">İsabet</th><th class="sag">ROI (tümü)</th><th class="sag">ROI (kontrol)</th><th class="sag">ROI (İddaa)</th><th>Sonuç</th></tr></thead>
<tbody>{"".join(ozet_satir)}</tbody></table></div>
<p class="kucuk">ROI: yatırılan her 100 birimde kâr/zarar. Ör. −%5 = 100 TL'lik bahiste ortalama 5 TL kayıp.</p>
<h2>Ayrıntılar</h2>
{"".join(kartlar)}
<p class="kucuk">Veri: github.com/xgabora/Club-Football-Match-Data (MIT), kaynağı football-data.co.uk. Bu rapor geçmiş verinin istatistiğidir; bahis tavsiyesi değildir.</p>
</main></body></html>"""
    yol.write_text(sayfa, encoding="utf-8")


# ----------------------------------------------------------------------------- ana akış

def sezon(t: pd.Timestamp) -> str:
    y = t.year if t.month >= 7 else t.year - 1
    return f"{y}/{str(y + 1)[2:]}"


def main() -> None:
    for akim in (sys.stdout, sys.stderr):
        try:
            akim.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    ap =argparse.ArgumentParser(description="Bahis stratejisi geriye dönük test")
    ap.add_argument("--guncelle", action="store_true", help="veriyi yeniden indir")
    ap.add_argument("--kosullar", action="store_true", help="kullanılabilir koşul alanlarını göster")
    ap.add_argument("--stratejiler", default=str(KLASOR / "stratejiler.json"))
    ap.add_argument("--rapor", default=str(KLASOR / "rapor.html"))
    a = ap.parse_args()
    if a.kosullar:
        for k, v in KOSUL_ALANLARI.items():
            print(f"  {k:<48} {v}")
        return
    if a.guncelle:
        veri_indir()
    cfg = json.loads(Path(a.stratejiler).read_text(encoding="utf-8"))
    ayar = cfg["ayarlar"]
    bas, kon = pd.Timestamp(ayar["baslangic"]), pd.Timestamp(ayar["kontrol_baslangic"])
    print("Veri yükleniyor…")
    d = veri_yukle()
    test = d[d.tarih >= bas]
    print(f"{len(test):,} maç ({test.tarih.min():%d.%m.%Y} – {test.tarih.max():%d.%m.%Y}), kesinti medyanı %{test.marj.median() * 100:.1f}\n")
    sonuclar = []
    for s in cfg["stratejiler"]:
        try:
            if s.get("tip") == "benzer_oran":
                b = benzer_oran_stratejisi(d, s, bas)
            else:
                b = basit_strateji(test, s)
        except Exception as e:  # kullanıcı koşulu hatalıysa diğerleri yine çalışsın
            print(f"!! '{s['ad']}' çalıştırılamadı: {e}", file=sys.stderr)
            continue
        gel, konb = b[b.tarih < kon], b[b.tarih >= kon]
        sonuc = {"ad": s["ad"], "tanim": s, "bahisler": b, "tum": olc(b), "gel": olc(gel), "kon": olc(konb),
                 "iddaa": olc(konb, ayar["iddaa_carpani"]),
                 "sezonlar": [(sz, olc(g)) for sz, g in b.groupby(b.tarih.map(sezon))]}
        sonuc["karar"], sonuc["aciklama"] = karar(sonuc["gel"], sonuc["kon"], sonuc["iddaa"])
        sonuclar.append(sonuc)
        t, k = sonuc["tum"], sonuc["kon"]
        print(f"{s['ad'][:58]:<58} n={t.get('n', 0):>6}  ROI={yuzde(t.get('roi')):>7}  kontrol={yuzde(k.get('roi')):>7}  → {ROZET[sonuc['karar']][0]}")
    rapor_yaz(sonuclar, ayar, d, Path(a.rapor))
    print(f"\nRapor: {a.rapor}")


if __name__ == "__main__":
    main()
