"""Günün ve yarının İddaa futbol programı + geçmiş veriye dayalı analiz.

Kullanım:
    python gunluk.py            # iddaa.com'dan bülteni çeker, gunluk.html yazar
    python gunluk.py --ac       # yazdıktan sonra tarayıcıda açar
    python gunluk.py --ac --izle 5   # 5 dakikada bir yeniler (sonuçlar dahil), Ctrl+C ile durur

Bülten: iddaa.com sitesinin kendi kullandığı servis (sportsbookv2.iddaa.com).
Analiz: data/Matches.csv arşivi (bahis_test.py ile aynı veri).
Kişisel kullanım içindir; servisi sık sık sorgulamayın.
"""

from __future__ import annotations

import argparse
import html
import json
import sys
import urllib.request
import time
import webbrowser
from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
from bahis_test import veri_yukle  # noqa: E402
import pinnacle  # noqa: E402

KLASOR = Path(__file__).resolve().parent
API = "https://sportsbookv2.iddaa.com/sportsbook/"
SONUC_API = "https://statisticsv2.iddaa.com/live-results?sportId=1&date="
KAYIT = KLASOR / "data" / "gecmis_maclar.json"
GECMIS_GUN = 30  # sayfada gösterilecek geçmiş gün sayısı (kayıttan hiçbir şey silinmez)  # bültenden düşen (başlamış/bitmiş) maçlar burada kalır
TR = timezone(timedelta(hours=3))
TOLERANS = 0.03  # kesintisiz olasılıkta ±3 puan


def iddaa_get(yol: str) -> dict:
    req = urllib.request.Request(yol if yol.startswith("http") else API + yol, headers={
        "User-Agent": "Mozilla/5.0", "Origin": "https://www.iddaa.com", "Referer": "https://www.iddaa.com/"})
    with urllib.request.urlopen(req, timeout=60) as r:
        veri = json.loads(r.read().decode("utf-8"))
    if not veri.get("isSuccess"):
        raise RuntimeError(f"iddaa servisi hata döndü: {yol}")
    return veri["data"]


def bulten_cek() -> list[dict]:
    olaylar = iddaa_get("events?st=1&type=0&version=0")["events"]
    ligler = {c["i"]: c for c in iddaa_get("competitions")}
    bugun = datetime.now(TR).date()
    gunler = {bugun: "Bugün", bugun + timedelta(days=1): "Yarın"}
    maclar = []
    for o in olaylar:
        if o.get("sid") != 1:
            continue
        zaman = datetime.fromtimestamp(o["d"], TR)
        if zaman.date() not in gunler:
            continue
        pazar = {}
        for m in o.get("m", []):
            oranlar = {x["n"]: x["odd"] for x in m.get("o", [])}
            if m["t"] == 1 and m["st"] == 1:
                pazar["ms"] = (oranlar.get("1"), oranlar.get("0"), oranlar.get("2"))
            elif m["st"] == 101 and m.get("sov") == "2.5":
                pazar["au"] = (oranlar.get("Alt"), oranlar.get("Üst"))
            elif m["st"] == 89:
                pazar["kg"] = (oranlar.get("Var"), oranlar.get("Yok"))
        if "ms" not in pazar or not all(pazar["ms"]):
            continue
        lig = ligler.get(o.get("ci"), {})
        maclar.append({
            "id": o["i"], "gun": gunler[zaman.date()], "saat": zaman.strftime("%H:%M"), "ts": o["d"],
            "lig": lig.get("n", "?"), "ulke": lig.get("cid", ""),
            "ev": o["hn"], "dep": o["an"], "mbs": o.get("mbc"), **pazar,
        })
    maclar.sort(key=lambda m: (m["ts"], m["lig"]))
    return maclar


def gun_etiketi(ts: int) -> str | None:
    fark = (datetime.fromtimestamp(ts, TR).date() - datetime.now(TR).date()).days
    return {-1: "Dün", 0: "Bugün", 1: "Yarın"}.get(fark)


def kayit_birlestir(yeni: list[dict]) -> tuple[list[dict], dict]:
    """Bültendeki maçları kayda ekler; sayfa için dün/bugün/yarın maçlarını döndürür.
    Kayıt hiçbir maçı silmez: eski maçlar skorlarıyla birlikte ileride analiz için saklanır."""
    kayit = {}
    if KAYIT.exists():
        try:
            kayit = {m["id"]: m for m in json.loads(KAYIT.read_text(encoding="utf-8"))}
        except (ValueError, KeyError):
            kayit = {}
    for m in yeni:
        kayit[m["id"]] = m  # en son görülen oranlar (maç başlamadan önceki son oran) saklanır
    maclar = []
    sinir = time.time() - GECMIS_GUN * 86400
    for m in kayit.values():
        # Dün/Bugün/Yarın dışındaki günler tarihle etiketlenir ("01.12"); son GECMIS_GUN gün sayfada
        m["gun"] = gun_etiketi(m["ts"]) or datetime.fromtimestamp(m["ts"], TR).strftime("%d.%m")
        if m["ts"] >= sinir:
            maclar.append(m)
    maclar.sort(key=lambda m: (m["ts"], m["lig"]))
    return maclar, kayit


def kayit_kaydet(kayit: dict) -> None:
    KAYIT.write_text(json.dumps(list(kayit.values()), ensure_ascii=False), encoding="utf-8")


def sonuclari_ekle(maclar: list[dict]) -> None:
    """iddaa.com canlı sonuç servisinden İY/MS skorlarını ekler. MS = normal süre (uzatma/penaltı hariç)."""
    tarihler = sorted({datetime.fromtimestamp(m["ts"], TR).strftime("%Y%m%d")
                       for m in maclar if m["ts"] <= time.time()})
    durumlar, skorlar, alinan = {}, {}, set()
    for t in tarihler:
        try:
            d = iddaa_get(SONUC_API + t)
        except Exception as e:  # sonuç servisi çalışmazsa sayfa yine de yazılsın
            print(f"Sonuçlar alınamadı ({t}): {e}")
            continue
        alinan.add(t)
        for e in d.get("events", []):
            durumlar[e["eventId"]] = e.get("phase")
        for k, v in (d.get("sc") or {}).items():
            skorlar[int(k)] = v
    for m in maclar:
        # O günün sonuçları alınamadıysa kayıttaki skora dokunma (servis kesintisinde skor kaybolmasın)
        if datetime.fromtimestamp(m["ts"], TR).strftime("%Y%m%d") not in alinan:
            continue
        v = skorlar.get(m["id"])
        faz = durumlar.get(m["id"])
        if not v or faz not in (1, 2):
            if not (m.get("skor") or {}).get("bitti"):  # bitmiş bir skoru, servis o maçı listelemese de koru
                m.pop("skor", None)
            continue
        ev, dep = v.get("ht", {}), v.get("at", {})
        ms = (ev.get("r", ev.get("c")), dep.get("r", dep.get("c")))
        iy = (ev.get("ht"), dep.get("ht")) if "ht" in ev and "ht" in dep else None
        m["skor"] = {"bitti": faz == 2, "ms": ms, "iy": iy, "dk": v.get("min")}
        if faz == 2 and None not in ms:
            m["skor"]["sonuc"] = "1" if ms[0] > ms[1] else "2" if ms[0] < ms[1] else "X"


def arsiv_hazirla():
    d = veri_yukle().dropna(subset=["olas_1", "olas_2"])
    d = d.sort_values("olas_1", kind="mergesort")
    toplam = (d.ev_gol + d.dep_gol).to_numpy()
    return {
        "p1": d.olas_1.to_numpy(), "p2": d.olas_2.to_numpy(), "sonuc": d.sonuc.to_numpy(),
        "ust": toplam > 2.5, "kg": ((d.ev_gol > 0) & (d.dep_gol > 0)).to_numpy(),
    }


def analiz(mac: dict, a: dict) -> None:
    o1, ox, o2 = mac["ms"]
    ters = 1 / o1 + 1 / ox + 1 / o2
    p = [1 / o1 / ters, 1 / ox / ters, 1 / o2 / ters]
    mac["olas"] = [round(x, 4) for x in p]
    mac["marj"] = round(ters - 1, 4)
    mac["en_olasi"] = ["1", "X", "2"][int(np.argmax(p))]
    lo, hi = np.searchsorted(a["p1"], [p[0] - TOLERANS, p[0] + TOLERANS])
    maske = np.abs(a["p2"][lo:hi] - p[2]) <= TOLERANS
    n = int(maske.sum())
    mac["benzer_n"] = n
    if n:
        s = a["sonuc"][lo:hi][maske]
        mac["benzer"] = [round(float((s == h).mean()), 4) for h in ("H", "D", "A")]
        mac["benzer_ust"] = round(float(a["ust"][lo:hi][maske].mean()), 4)
        mac["benzer_kg"] = round(float(a["kg"][lo:hi][maske].mean()), 4)


SAYFA = r"""<!doctype html>
<html lang="tr"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="robots" content="noindex,nofollow"><title>Günlük Maç Analizi</title>__YENILE__
<style>
:root{--zemin:#f6f5f1;--kart:#fff;--yazi:#1d1d1b;--soluk:#6b6a64;--cizgi:#e3e1da;--vurgu:#1f4e79;--neg:#b3261e;--poz:#1f7a4d;--bar:#c9d8e8}
@media (prefers-color-scheme:dark){:root:not([data-theme="light"]){--zemin:#151614;--kart:#1e1f1c;--yazi:#ecebe6;--soluk:#a09f98;--cizgi:#33342f;--vurgu:#8cb8e6;--neg:#f07b72;--poz:#5cc48c;--bar:#2d4560}}
:root[data-theme="dark"]{--zemin:#151614;--kart:#1e1f1c;--yazi:#ecebe6;--soluk:#a09f98;--cizgi:#33342f;--vurgu:#8cb8e6;--neg:#f07b72;--poz:#5cc48c;--bar:#2d4560}
*{box-sizing:border-box}body{margin:0;background:var(--zemin);color:var(--yazi);font:14px/1.5 system-ui,-apple-system,"Segoe UI",sans-serif}
main{max-width:1200px;margin:0 auto;padding:28px 16px 64px}h1{font-size:26px;margin:0}
.kucuk{color:var(--soluk);font-size:12.5px}.uyari{border-left:4px solid #c89400;background:var(--kart);padding:10px 14px;border-radius:6px;margin:14px 0}
.arac{display:flex;flex-wrap:wrap;gap:8px;align-items:center;margin:14px 0}
.arac button,.arac input,.arac select{font:inherit;padding:6px 12px;border:1px solid var(--cizgi);border-radius:8px;background:var(--kart);color:var(--yazi)}
.arac button.secili{background:var(--vurgu);color:var(--kart);border-color:var(--vurgu)}
.arac input[type=search]{min-width:220px;flex:1}
.tablo{overflow-x:auto;background:var(--kart);border:1px solid var(--cizgi);border-radius:10px}
table{width:100%;border-collapse:collapse;font-variant-numeric:tabular-nums}
th,td{padding:7px 8px;border-bottom:1px solid var(--cizgi);text-align:left;vertical-align:top;white-space:nowrap}
th{font-size:11.5px;color:var(--soluk);font-weight:600;position:sticky;top:0;z-index:2;background:var(--kart);box-shadow:inset 0 -1px 0 var(--cizgi)}
@media (min-width:1000px){.tablo{overflow:visible}thead th:first-child{border-top-left-radius:10px}thead th:last-child{border-top-right-radius:10px}}
td.mac{white-space:normal;min-width:190px}td.mac b{font-weight:600}.sag{text-align:right}
.ust{display:block;font-size:11.5px;color:var(--soluk)}.neg{color:var(--neg)}.poz{color:var(--poz)}
.olas{display:flex;gap:3px}.olas span{display:inline-block;min-width:44px;text-align:right;padding:1px 4px;border-radius:4px}
.olas span.max{background:var(--bar);font-weight:600}.olas span.deger{background:var(--poz);color:#fff;font-weight:700}.mbs{font-weight:600}.mbs1{color:var(--poz)}
tr.gizli{display:none}
.skor{font-weight:600}.tik{display:inline-block;width:20px;height:20px;line-height:20px;text-align:center;border-radius:50%;color:#fff;font-size:12px;margin-left:6px;vertical-align:1px}
.tik.ok{background:var(--poz)}.tik.no{background:var(--neg)}.canli{color:#c89400;font-weight:600}
.ozet{background:var(--kart);border:1px solid var(--cizgi);border-radius:8px;padding:8px 12px;margin:0 0 12px}
.defter{background:var(--kart);border:1px solid var(--cizgi);border-radius:10px;padding:12px 14px;margin:14px 0}
.defter summary{cursor:pointer;font-weight:600}.defter .rakam{display:flex;flex-wrap:wrap;gap:22px;margin:10px 0}
.defter .rakam b{display:block;font-size:20px}.defter table td,.defter table th{white-space:normal}
.defter .dugmeler{display:flex;gap:8px;flex-wrap:wrap;margin-top:10px}
.btn{font:inherit;padding:4px 10px;border:1px solid var(--cizgi);border-radius:7px;background:var(--kart);color:var(--yazi);cursor:pointer}
.btn.ana{background:var(--vurgu);color:var(--kart);border-color:var(--vurgu)}
.bahis{display:block;font-size:12px;white-space:nowrap}
#form{position:fixed;left:50%;bottom:16px;transform:translateX(-50%);z-index:9;background:var(--kart);border:1px solid var(--cizgi);border-radius:12px;padding:14px;box-shadow:0 8px 30px #0004;width:min(420px,94vw)}
#form[hidden]{display:none}#form label{display:block;margin:8px 0 2px;font-size:12px;color:var(--soluk)}
#form select,#form input{font:inherit;width:100%;padding:7px 9px;border:1px solid var(--cizgi);border-radius:8px;background:var(--zemin);color:var(--yazi)}
</style></head><body><main>
<h1>Günlük Maç Analizi</h1>
<p class="kucuk">__BASLIK__</p>
<div class="uyari"><b>Pinnacle sütunu:</b> dünyanın en isabetli bahis şirketinin (kesintisi ~%3) oranından, kesinti çıkarılarak hesaplanan adil olasılık.
İddaa'nın oranı bu adil oranın üstündeyse yeşil <b>DEĞER</b> işareti çıkar — artı beklentili bahis tanımı budur. İddaa'nın %20 kesintisi yüzünden çoğu gün hiç çıkmaz; "en yakın" satırı İddaa'nın adil orana ne kadar yaklaştığını gösterir.
Pinnacle sadece büyük liglerde var ve ücretsiz kredi sınırı yüzünden her lig günde bir kez, ilk maçından ~4 saat önce çekilir.</div>
<div class="uyari"><b>Önce bunu okuyun.</b> "Olasılık" sütunu İddaa'nın kendi oranlarından, kesintisi çıkarılarak hesaplanır — yani piyasanın görüşüdür, gizli bir bilgi değildir.
"Geçmişte benzer" sütunu, olasılıkları ±3 puan içinde olan geçmiş maçların gerçekte nasıl bittiğidir (Tahminsel'in yöntemi). Geriye dönük testte bu yöntemle oynamak <b>Bet365 oranlarıyla −%4,5, İddaa oranlarıyla yaklaşık −%13</b> getirdi.
"İY / MS" sütunu maç sonucudur: ✓ en olası (koyu renkli) taraf kazandıysa, ✗ kazanmadıysa. MS normal süre skorudur (uzatma ve penaltı sayılmaz).</div>
<div class="arac">
  <label class="kucuk">Tarih <input type="date" id="tarih" title="Bu tarihin maçlarını ve sonuçlarını göster"></label>
  <button data-gun="Bugün">Bugün</button><button data-gun="Yarın">Yarın</button><button data-gun="">Tümü</button>
  <input type="search" id="ara" placeholder="Takım veya lig ara…">
  <select id="mbs"><option value="">Tüm MBS</option><option value="1">Sadece MBS 1 (tek oynanabilir)</option></select>
  <select id="sirala"><option value="saat">Saate göre</option><option value="marj">Kesintiye göre (düşük önce)</option><option value="lig">Lige göre</option><option value="deger">Pinnacle'a göre değer (iyi önce)</option></select>
  <select id="enaz" title="En olası sonucun olasılığı en az bu kadar olan maçlar"><option value="0">Tüm olasılıklar</option><option value="0.6">En olası ≥ %60 (≈%67 doğru)</option><option value="0.7">En olası ≥ %70 (≈%80 doğru)</option><option value="0.8">En olası ≥ %80 (≈%89 doğru)</option></select>
  <label class="kucuk"><input type="checkbox" id="sadecepin"> Sadece Pinnacle'da olanlar</label>
  <span class="kucuk" id="sayac"></span>
</div>
<p class="ozet" id="ozet"></p>
<div class="defter" id="degerKutu"></div>
<details class="defter" id="defter"><summary>Bahis defterim <span class="kucuk" id="defterOzet"></span></summary>
<p class="kucuk">Oynadığınız bahisi maçın satırındaki <b>+ Bahis</b> ile kaydedin; maç bitince sonuç kendiliğinden işlenir. Kayıtlar bu bilgisayarın bu tarayıcısında tutulur — arada bir <b>Yedekle</b> ile dosyaya alın.</p>
<div class="rakam" id="defterRakam"></div>
<div class="tablo"><table><thead><tr><th>Maç</th><th>Bahis</th><th class="sag">Oran</th><th class="sag">Tutar</th><th>Sonuç</th><th class="sag">Kâr/zarar</th><th></th></tr></thead><tbody id="defterGovde"></tbody></table></div>
<div class="dugmeler"><button class="btn" id="yedekle">Yedekle (dosyaya indir)</button><label class="btn">Yedekten geri yükle<input type="file" id="geriYukle" accept=".json" hidden></label></div>
</details>
<div id="form" hidden><b id="formMac"></b>
<label for="fSec">Bahis</label><select id="fSec"></select>
<label for="fOran">Oran (oynadığınız oran)</label><input id="fOran" inputmode="decimal">
<label for="fTutar">Tutar (TL)</label><input id="fTutar" inputmode="decimal">
<div class="dugmeler"><button class="btn ana" id="fKaydet">Kaydet</button><button class="btn" id="fVazgec">Vazgeç</button></div></div>
<div class="tablo"><table><thead><tr>
<th>Saat</th><th>Maç</th><th class="sag">MBS</th><th class="sag">1 · X · 2</th><th>Olasılık (1 · X · 2)</th><th class="sag">Kesinti</th><th>Pinnacle adil (1 · X · 2)</th>
<th>Geçmişte benzer (1 · X · 2)</th><th class="sag">2.5 Üst</th><th class="sag">KG Var</th><th class="sag">İY / MS</th><th>Bahsim</th>
</tr></thead><tbody id="govde"></tbody></table></div>
<p class="kucuk">Bülten: iddaa.com (sportsbookv2.iddaa.com). Arşiv: football-data.co.uk verisi (github.com/xgabora/Club-Football-Match-Data, MIT). Bahis tavsiyesi değildir. 18+</p>
</main>
<script>
const MACLAR = __VERI__;
const yz = x => x == null ? "—" : "%" + (x * 100).toFixed(0);
const or = x => x == null ? "—" : x.toFixed(2);
let gun = MACLAR.some(m => m.gun === "Bugün") ? "Bugün" : "Yarın";
try { gun = sessionStorage.getItem("gun") ?? gun; } catch (e) {}
// gun: "Bugün", "Yarın", "" (tümü) ya da "YYYY-AA-GG" (tarih kutusundan seçilen gün)
const tarihi = ts => new Date(ts * 1000).toLocaleDateString("sv", {timeZone: "Europe/Istanbul"});
for (const m of MACLAR) m.tarih = tarihi(m.ts);
const tarihKutu = document.getElementById("tarih");
const tarihler = MACLAR.map(m => m.tarih).sort();
if (tarihler.length) { tarihKutu.min = tarihler[0]; tarihKutu.max = tarihler[tarihler.length - 1]; }
if (gun === "Dün" || (gun && !["Bugün", "Yarın"].includes(gun) && !/^\d{4}-\d\d-\d\d$/.test(gun)))
  gun = tarihi(Date.now() / 1000 - 86400);
tarihKutu.onchange = () => { if (!tarihKutu.value) return; gun = tarihKutu.value; try { sessionStorage.setItem("gun", gun); } catch (e) {} ciz(); };
function olasHucre(arr) {
  if (!arr) return '<span class="kucuk">veri yok</span>';
  const mx = Math.max(...arr);
  return '<div class="olas">' + arr.map(v => `<span class="${v === mx ? "max" : ""}">${yz(v)}</span>`).join("") + "</div>";
}
// İddaa oranı × Pinnacle adil olasılığı: 1'in üstü = İddaa adil oranın üstünde (artı beklenti)
const degerler = m => m.pin ? m.ms.map((o, i) => o * m.pin.adil[i]) : null;
const enIyiDeger = m => m.pin ? Math.max(...degerler(m)) : -1;
function pinHucre(m) {
  if (!m.pin) return '<span class="kucuk">—</span>';
  const d = degerler(m), mx = Math.max(...d), i = d.indexOf(mx);
  const hucre = '<div class="olas">' + m.pin.adil.map((p, j) =>
    `<span class="${d[j] >= 1 ? "deger" : ""}" title="adil oran ${(1 / p).toFixed(2)} · İddaa ${m.ms[j].toFixed(2)}">${yz(p)}</span>`).join("") + "</div>";
  const alt = mx >= 1
    ? `<span class="ust poz"><b>DEĞER: ${"1X2"[i]} +%${((mx - 1) * 100).toFixed(1)}</b> (İddaa ${m.ms[i].toFixed(2)} > adil ${(1 / m.pin.adil[i]).toFixed(2)})</span>`
    : `<span class="ust">en yakın ${"1X2"[i]}: İddaa adilin %${Math.round(mx * 100)}'i · ${m.pin.yas} dk önce</span>`;
  return hucre + alt;
}
function skorHucre(m) {
  const k = m.skor;
  if (!k) return '<span class="kucuk">—</span>';
  const iy = k.iy ? `İY ${k.iy[0]}-${k.iy[1]}` : "İY —";
  if (!k.bitti) return `<span class="canli">${k.ms[0]}-${k.ms[1]}</span><span class="ust">canlı${k.dk ? " " + k.dk + "'" : ""} · ${iy}</span>`;
  const tik = k.sonuc ? (k.sonuc === m.en_olasi ? '<span class="tik ok" title="En olası taraf kazandı">✓</span>' : '<span class="tik no" title="En olası taraf kazanamadı">✗</span>') : "";
  return `<span class="skor">${k.ms[0]}-${k.ms[1]}</span>${tik}<span class="ust">${iy}</span>`;
}
// ---- Bugünün DEĞER maçları kutusu + etiketin geçmiş karnesi ----
function degerKutuCiz() {
  const simdi = Date.now() / 1000, SI = {"1": 0, "X": 1, "0": 1, "2": 2};
  const yaklasan = MACLAR.filter(m => m.pin && m.ts > simdi - 60 && !(m.skor && m.skor.bitti));
  const sinyal = [];
  for (const m of yaklasan) degerler(m).forEach((d, i) => { if (d >= 1) sinyal.push({m, i, d}); });
  sinyal.sort((a, b) => a.m.ts - b.m.ts);
  let n = 0, tut = 0, kz = 0;
  for (const m of MACLAR) {
    if (!m.pin || !m.skor || !m.skor.bitti || !(m.skor.sonuc in SI)) continue;
    degerler(m).forEach((d, i) => { if (d >= 1) { n++; if (SI[m.skor.sonuc] === i) { tut++; kz += m.ms[i] - 1; } else kz -= 1; } });
  }
  const karne = n ? `DEĞER etiketinin geçmişi (son 30 gün): ${n} seçim, ${tut} tuttu, 1'er birim oynansaydı net ${kz >= 0 ? "+" : ""}${kz.toFixed(2)} birim (getiri ${kz >= 0 ? "+" : ""}%${(kz / n * 100).toFixed(1)}).${n < 100 ? " Örnek çok küçük; bu sonuç büyük ölçüde şans olabilir." : ""}`
    : "DEĞER etiketinin henüz sonuçlanmış bir geçmişi yok.";
  const satirlar = sinyal.map(({m, i, d}) => `<tr>
    <td>${saatYaz(m.ts)}</td><td>${esc(m.ev)} – ${esc(m.dep)}<span class="ust">${esc(m.lig)}</span></td>
    <td><b>MS ${"1X2"[i]}</b></td><td class="sag">${m.ms[i].toFixed(2)}</td><td class="sag">${(1 / m.pin.adil[i]).toFixed(2)}</td>
    <td class="sag poz"><b>+%${((d - 1) * 100).toFixed(1)}</b></td><td><button class="btn" data-bahis="${m.id}" data-sec="${"1X2"[i]}">+ Bahis</button></td></tr>`).join("");
  document.getElementById("degerKutu").innerHTML = `<b>Bugünün DEĞER maçları</b>
    <p class="kucuk">İddaa oranının Pinnacle'ın adil oranından yüksek olduğu seçimler. Pinnacle'la karşılaştırılabilen yaklaşan maç: ${yaklasan.length}. Oranlar değişir; oynamadan önce İddaa'daki güncel oranı kontrol edin.</p>
    ${sinyal.length ? `<div class="tablo"><table><thead><tr><th>Saat</th><th>Maç</th><th>Seçim</th><th class="sag">İddaa</th><th class="sag">Adil oran</th><th class="sag">Fark</th><th></th></tr></thead><tbody>${satirlar}</tbody></table></div>`
      : '<p>Şu an DEĞER çıkan maç yok.</p>'}
    <p class="kucuk">${karne}</p>`;
}
function saatYaz(ts) {
  return new Date(ts * 1000).toLocaleString("tr", {timeZone: "Europe/Istanbul", weekday: "short", hour: "2-digit", minute: "2-digit"});
}
// ---- Bahis defteri (bu tarayıcıda saklanır) ----
const DK = "bahis-defteri";
let defter = [];
try { defter = JSON.parse(localStorage.getItem(DK) || "[]"); } catch (e) { defter = []; }
const defterKaydet = () => { try { localStorage.setItem(DK, JSON.stringify(defter)); } catch (e) {} };
const SECIMLER = m => [["1", m.ms[0]], ["X", m.ms[1]], ["2", m.ms[2]],
  ["2.5 Üst", m.au && m.au[1]], ["2.5 Alt", m.au && m.au[0]], ["KG Var", m.kg && m.kg[0]], ["KG Yok", m.kg && m.kg[1]]].filter(x => x[1]);
function sonuclandir() {
  let degisti = false;
  for (const b of defter) {
    if (b.sonuc) continue;
    const m = MACLAR.find(x => x.id === b.id);
    const k = m && m.skor;
    if (!k || !k.bitti || k.ms[0] == null || k.ms[1] == null) continue;
    const [e, d] = k.ms.map(Number), t = e + d;
    const tuttu = {"1": e > d, "X": e === d, "2": e < d, "2.5 Üst": t > 2.5, "2.5 Alt": t < 2.5, "KG Var": e > 0 && d > 0, "KG Yok": !(e > 0 && d > 0)}[b.sec];
    b.sonuc = tuttu ? "kazandı" : "kaybetti"; b.skor = e + "-" + d; degisti = true;
  }
  if (degisti) defterKaydet();
}
const net = b => b.sonuc === "kazandı" ? b.tutar * (b.oran - 1) : b.sonuc === "kaybetti" ? -b.tutar : 0;
const tl = x => x.toLocaleString("tr", {minimumFractionDigits: 2, maximumFractionDigits: 2}) + " TL";
function bahisHucre(m) {
  const bs = defter.filter(b => b.id === m.id).map(b =>
    `<span class="bahis">${esc(b.sec)} @${b.oran.toFixed(2)} · ${tl(b.tutar)}${b.sonuc ? (b.sonuc === "kazandı" ? ' <span class="poz">✓</span>' : ' <span class="neg">✗</span>') : ""}</span>`).join("");
  const acik = !m.skor || !m.skor.bitti;
  return bs + (acik ? `<button class="btn" data-bahis="${m.id}">+ Bahis</button>` : "");
}
function defterCiz() {
  const kapanan = defter.filter(b => b.sonuc), acik = defter.length - kapanan.length;
  const yat = kapanan.reduce((t, b) => t + b.tutar, 0), kz = kapanan.reduce((t, b) => t + net(b), 0);
  const tut = kapanan.filter(b => b.sonuc === "kazandı").length;
  document.getElementById("defterOzet").textContent = defter.length
    ? `· ${defter.length} bahis · net ${kz >= 0 ? "+" : ""}${tl(kz)}` : "· henüz kayıt yok";
  document.getElementById("defterRakam").innerHTML = defter.length ? `
    <span><b>${defter.length}</b><span class="kucuk">bahis (${acik} sonuç bekliyor)</span></span>
    <span><b>${kapanan.length ? "%" + Math.round(tut / kapanan.length * 100) : "—"}</b><span class="kucuk">tutan (${tut}/${kapanan.length})</span></span>
    <span><b>${tl(yat)}</b><span class="kucuk">sonuçlanan bahislere yatırılan</span></span>
    <span><b class="${kz >= 0 ? "poz" : "neg"}">${kz >= 0 ? "+" : ""}${tl(kz)}</b><span class="kucuk">net kâr/zarar</span></span>
    <span><b class="${kz >= 0 ? "poz" : "neg"}">${yat ? (kz >= 0 ? "+" : "") + "%" + (kz / yat * 100).toFixed(1) : "—"}</b><span class="kucuk">getiri (ROI)</span></span>` : "";
  document.getElementById("defterGovde").innerHTML = defter.slice().sort((a, b) => b.ts - a.ts).map(b => `<tr>
    <td>${esc(b.ad)}<span class="ust">${esc(b.lig)} · ${new Date(b.ts * 1000).toLocaleString("tr", {timeZone: "Europe/Istanbul", day: "2-digit", month: "2-digit", hour: "2-digit", minute: "2-digit"})}</span></td>
    <td>${esc(b.sec)}</td><td class="sag">${b.oran.toFixed(2)}</td><td class="sag">${tl(b.tutar)}</td>
    <td>${b.sonuc ? (b.sonuc === "kazandı" ? '<span class="poz">Kazandı</span>' : '<span class="neg">Kaybetti</span>') + ` <span class="kucuk">${esc(b.skor || "")}</span>` : '<span class="kucuk">bekliyor</span>'}</td>
    <td class="sag ${net(b) > 0 ? "poz" : net(b) < 0 ? "neg" : ""}">${b.sonuc ? (net(b) >= 0 ? "+" : "") + tl(net(b)) : "—"}</td>
    <td><button class="btn" data-sil="${b.k}" title="Bu kaydı sil">Sil</button></td></tr>`).join("") ||
    '<tr><td colspan="7" class="kucuk">Henüz bahis kaydı yok.</td></tr>';
}
let formMac = null;
document.addEventListener("click", e => {
  const ac = e.target.closest("[data-bahis]");
  if (ac) {
    formMac = MACLAR.find(m => String(m.id) === ac.dataset.bahis);
    if (!formMac) return;
    document.getElementById("formMac").textContent = formMac.ev + " – " + formMac.dep;
    const sel = document.getElementById("fSec");
    sel.innerHTML = SECIMLER(formMac).map(([s, o]) => `<option value="${esc(s)}" data-oran="${o}">${esc(s)} (${o.toFixed(2)})</option>`).join("");
    const oranYaz = () => document.getElementById("fOran").value = (+sel.selectedOptions[0].dataset.oran).toFixed(2);
    if (ac.dataset.sec) sel.value = ac.dataset.sec;
    sel.onchange = oranYaz; oranYaz();
    try { document.getElementById("fTutar").value = localStorage.getItem("son-tutar") || ""; } catch (x) {}
    document.getElementById("form").hidden = false;
    document.getElementById("fTutar").focus();
    return;
  }
  const sil = e.target.closest("[data-sil]");
  if (sil) { defter = defter.filter(b => String(b.k) !== sil.dataset.sil); defterKaydet(); defterCiz(); ciz(); }
});
document.getElementById("fVazgec").onclick = () => document.getElementById("form").hidden = true;
document.getElementById("fKaydet").onclick = () => {
  const sayi = id => parseFloat(document.getElementById(id).value.replace(",", "."));
  const oran = sayi("fOran"), tutar = sayi("fTutar");
  if (!formMac || !(oran > 1) || !(tutar > 0)) { document.getElementById("fTutar").focus(); return; }
  defter.push({k: Date.now(), id: formMac.id, ad: formMac.ev + " – " + formMac.dep, lig: formMac.lig, ts: formMac.ts,
    sec: document.getElementById("fSec").value, oran, tutar, sonuc: null});
  try { localStorage.setItem("son-tutar", String(tutar)); } catch (x) {}
  defterKaydet(); document.getElementById("form").hidden = true; document.getElementById("defter").open = true; defterCiz(); ciz();
};
document.getElementById("yedekle").onclick = () => {
  const a = document.createElement("a");
  a.href = URL.createObjectURL(new Blob([JSON.stringify(defter, null, 1)], {type: "application/json"}));
  a.download = "bahis_defteri_" + new Date().toLocaleDateString("sv") + ".json"; a.click();
};
document.getElementById("geriYukle").onchange = async e => {
  const f = e.target.files[0]; if (!f) return;
  try {
    const gelen = JSON.parse(await f.text()); const var_ = new Set(defter.map(b => b.k));
    for (const b of gelen) if (b && b.k && !var_.has(b.k)) defter.push(b);
    defterKaydet(); sonuclandir(); defterCiz(); ciz();
  } catch (x) { document.getElementById("defterOzet").textContent = "· yedek dosyası okunamadı"; }
  e.target.value = "";
};
function esc(s) { return String(s).replace(/[&<>"]/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[c])); }
function ciz() {
  const q = document.getElementById("ara").value.trim().toLocaleLowerCase("tr");
  const mbs = document.getElementById("mbs").value;
  const s = document.getElementById("sirala").value;
  let liste = MACLAR.filter(m => (!gun || m.gun === gun || m.tarih === gun) && (!mbs || String(m.mbs) === mbs) &&
    (!q || (m.ev + " " + m.dep + " " + m.lig).toLocaleLowerCase("tr").includes(q)));
  if (document.getElementById("sadecepin").checked) liste = liste.filter(m => m.pin);
  const enaz = +document.getElementById("enaz").value;
  if (enaz) liste = liste.filter(m => Math.max(...(m.pin ? m.pin.adil : m.olas)) >= enaz);
  liste = liste.slice().sort((a, b) => s === "marj" ? a.marj - b.marj : s === "lig" ? a.lig.localeCompare(b.lig, "tr") || a.ts - b.ts
    : s === "deger" ? enIyiDeger(b) - enIyiDeger(a) || a.ts - b.ts : a.ts - b.ts);
  document.getElementById("govde").innerHTML = liste.map(m => `<tr>
    <td>${m.saat}<span class="ust">${m.gun}</span></td>
    <td class="mac"><b>${esc(m.ev)}</b> – <b>${esc(m.dep)}</b><span class="ust">${esc(m.lig)}</span></td>
    <td class="sag mbs ${m.mbs === 1 ? "mbs1" : ""}">${m.mbs ?? "—"}</td>
    <td class="sag">${m.ms.map(or).join(" · ")}</td>
    <td>${olasHucre(m.olas)}</td>
    <td class="sag">${yz(m.marj)}</td>
    <td>${pinHucre(m)}</td>
    <td>${m.benzer ? olasHucre(m.benzer) : '<span class="kucuk">veri yok</span>'}<span class="ust">${m.benzer_n.toLocaleString("tr")} maç</span></td>
    <td class="sag">${yz(m.benzer_ust)}<span class="ust">oran ${m.au ? or(m.au[1]) : "—"}</span></td>
    <td class="sag">${yz(m.benzer_kg)}<span class="ust">oran ${m.kg ? or(m.kg[0]) : "—"}</span></td>
    <td class="sag">${skorHucre(m)}</td>
    <td>${bahisHucre(m)}</td>
  </tr>`).join("");
  document.getElementById("sayac").textContent = liste.length + " maç";
  const biten = liste.filter(m => m.skor && m.skor.sonuc);
  const tutan = biten.filter(m => m.skor.sonuc === m.en_olasi).length;
  document.getElementById("ozet").innerHTML = biten.length
    ? `Listede biten <b>${biten.length}</b> maçın <b>${tutan}</b> tanesinde en olası taraf kazandı (<b>%${Math.round(tutan / biten.length * 100)}</b>). Bu maçlarda en olası tarafın ortalama olasılığı %${Math.round(biten.reduce((t, m) => t + Math.max(...m.olas), 0) / biten.length * 100)} idi.`
    : !liste.length && /^\d{4}-/.test(gun)
      ? `Bu tarih için kayıt yok. Kayıtlı ilk gün: ${tarihler.length ? tarihler[0].split("-").reverse().join(".") : "—"}. Program bir maçı ancak maç başlamadan önce bültende görürse saklar; program o gün çalışmadıysa maçlar kaydedilmemiştir.`
      : "Bu listede henüz biten maç yok.";
  document.querySelectorAll("[data-gun]").forEach(b => b.classList.toggle("secili", b.dataset.gun === gun));
  tarihKutu.value = /^\d{4}-/.test(gun) ? gun : gun === "Bugün" || gun === "Yarın" ? (liste[0] || MACLAR.find(m => m.gun === gun) || {}).tarih || "" : "";
}
document.querySelectorAll("[data-gun]").forEach(b => b.onclick = () => { gun = b.dataset.gun; try { sessionStorage.setItem("gun", gun); } catch (e) {} ciz(); });
["ara", "mbs", "sirala", "sadecepin", "enaz"].forEach(id => document.getElementById(id).addEventListener("input", ciz));
sonuclandir(); defterCiz(); degerKutuCiz();
ciz();
</script></body></html>"""


def sayfa_yaz(cikti: str, arsiv, yenile_dk: int | None) -> None:
    print("İddaa bülteni çekiliyor…")
    yeni = bulten_cek()
    for m in yeni:
        analiz(m, arsiv)
    try:
        pin_durum = pinnacle.ekle(yeni)
    except Exception as e:  # Pinnacle servisi çalışmazsa sayfa yine de yazılsın
        pin_durum = f"Pinnacle alınamadı: {e}"
    if pin_durum:
        print(pin_durum)
    maclar, kayit = kayit_birlestir(yeni)
    print(f"{len(yeni)} maç bültende, {len(maclar)} maç sayfada. Sonuçlar çekiliyor…")
    # Skorlar sadece son 3 günün maçları için yeniden çekilir; daha eskiler kayıttaki skoruyla kalır
    sonuclari_ekle([m for m in maclar if m["ts"] > time.time() - 3 * 86400])
    kayit_kaydet(kayit)  # skorlar da kayda yazılsın
    simdi = datetime.now(TR)
    marjlar = sorted(m["marj"] for m in maclar)
    baslik = (f"{len(maclar)} maç · güncelleme {simdi:%d.%m.%Y %H:%M} · "
              f"İddaa kesintisi ortanca %{marjlar[len(marjlar) // 2] * 100:.1f}" if maclar else "Maç bulunamadı")
    if pin_durum:
        baslik += " · " + pin_durum
    if yenile_dk:
        baslik += f" · {yenile_dk} dakikada bir yenileniyor"
    # Sayfa her durumda 5 dakikada bir dosyayı yeniden okur; dosyayı arka planda güncelleyen ne olursa görünür.
    # Bahis formu açıkken sayfa yenilenmesin diye yenileme JS ile yapılır (form açıksa ertelenir).
    yenile = ('<script>setInterval(()=>{const f=document.getElementById("form");'
              'if(!f||f.hidden)location.reload()},300000)</script>')
    sayfa = SAYFA.replace("__YENILE__", yenile).replace("__BASLIK__", html.escape(baslik)).replace(
        "__VERI__", json.dumps(maclar, ensure_ascii=False).replace("</", "<\\/"))
    Path(cikti).write_text(sayfa, encoding="utf-8")
    print(f"Yazıldı: {cikti} ({simdi:%H:%M})")


def main() -> None:
    if sys.stdout is None:  # pythonw / Görev Zamanlayıcı: konsol yok, çıktıyı günlük dosyasına yaz
        log = KLASOR / "data" / "gunluk.log"
        if log.exists() and log.stat().st_size > 1_000_000:
            log.unlink()
        sys.stdout = sys.stderr = open(log, "a", encoding="utf-8", buffering=1)
        print(f"--- {datetime.now(TR):%d.%m.%Y %H:%M}")
    for akim in (sys.stdout, sys.stderr):
        try:
            akim.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    ap = argparse.ArgumentParser(description="Günlük İddaa programı ve analiz")
    ap.add_argument("--ac", action="store_true", help="sayfayı tarayıcıda aç")
    ap.add_argument("--izle", type=int, metavar="DAKIKA", help="kapanmadan her DAKIKA'da bir yenile (en az 2)")
    ap.add_argument("--cikti", default=str(KLASOR / "gunluk.html"))
    a = ap.parse_args()
    dk = max(a.izle, 2) if a.izle else None
    print("Arşiv yükleniyor…")
    arsiv = arsiv_hazirla()
    sayfa_yaz(a.cikti, arsiv, dk)
    if a.ac:
        webbrowser.open(Path(a.cikti).as_uri())
    while dk:
        print(f"{dk} dakika sonra yenilenecek. Durdurmak için Ctrl+C.")
        try:
            time.sleep(dk * 60)
            sayfa_yaz(a.cikti, arsiv, dk)
        except KeyboardInterrupt:
            print("Durduruldu.")
            break
        except Exception as e:
            print(f"Yenileme hatası, sonra tekrar denenecek: {e}")


if __name__ == "__main__":
    main()
