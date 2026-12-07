"""Maç Konseyi veri hattı.

football-data.co.uk'tan 6 ligin geçmiş sonuçlarını ve yaklaşan maçların oranlarını indirir,
Elo + Poisson modeliyle MS 1X2, KG Var, 2.5 Alt/Üst olasılıklarını hesaplar,
docs/data.json'a yazar ve geçmiş tahminleri gerçek sonuçlarla puanlar (docs/gecmis.json).

Kullanım:  python scripts/guncelle.py            (internetten indirir)
           python scripts/guncelle.py --yerel DIR (DIR içindeki CSV'lerle, test için)
"""
import io, json, os, sys, time, urllib.request
from datetime import datetime, timezone, timedelta
import numpy as np, pandas as pd
from scipy.stats import poisson
from sklearn.linear_model import PoissonRegressor

LIGLER = {'T1': 'Süper Lig', 'E0': 'Premier Lig', 'SP1': 'La Liga', 'I1': 'Serie A', 'D1': 'Bundesliga', 'F1': 'Ligue 1'}
BASE = 'https://www.football-data.co.uk'
SEZON_SAYISI = 7
KOK = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DOCS = os.path.join(KOK, 'docs')
TR = timezone(timedelta(hours=3))


def indir(url, deneme=3):
    for i in range(deneme):
        try:
            req = urllib.request.Request(url, headers={'User-Agent': 'Mozilla/5.0 mac-konseyi'})
            with urllib.request.urlopen(req, timeout=60) as r:
                return r.read()
        except Exception as e:
            print('indirilemedi', url, e)
            time.sleep(3 * (i + 1))
    return None


def oku(b):
    for enc in ('utf-8-sig', 'latin-1'):
        try:
            return pd.read_csv(io.BytesIO(b), encoding=enc, on_bad_lines='skip')
        except Exception:
            pass
    return pd.DataFrame()


def sezon_kodlari(bugun):
    y = bugun.year if bugun.month >= 7 else bugun.year - 1
    return [f'{(y - i) % 100:02d}{(y - i + 1) % 100:02d}' for i in range(SEZON_SAYISI)]


def ilk(df, *adlar):
    for a in adlar:
        if a in df.columns:
            return pd.to_numeric(df[a], errors='coerce')
    return pd.Series(np.nan, index=df.index)


def normalize(df):
    df = df.dropna(subset=['HomeTeam', 'AwayTeam']).copy()
    df['Date'] = pd.to_datetime(df['Date'], dayfirst=True, errors='coerce')
    df = df.dropna(subset=['Date'])
    out = pd.DataFrame({
        'lig': df['Div'].astype(str).str.strip(), 'tarih': df['Date'],
        'saat': df['Time'].astype(str) if 'Time' in df else '',
        'ev': df['HomeTeam'].astype(str).str.strip(), 'dep': df['AwayTeam'].astype(str).str.strip(),
        'gev': pd.to_numeric(df.get('FTHG'), errors='coerce') if 'FTHG' in df else np.nan,
        'gdep': pd.to_numeric(df.get('FTAG'), errors='coerce') if 'FTAG' in df else np.nan,
        'o1': ilk(df, 'AvgH', 'BbAvH', 'B365H', 'PSH'), 'ox': ilk(df, 'AvgD', 'BbAvD', 'B365D', 'PSD'),
        'o2': ilk(df, 'AvgA', 'BbAvA', 'B365A', 'PSA'),
        'oust': ilk(df, 'Avg>2.5', 'BbAv>2.5', 'B365>2.5', 'P>2.5'), 'oalt': ilk(df, 'Avg<2.5', 'BbAv<2.5', 'B365<2.5', 'P<2.5'),
    })
    return out[out.lig.isin(LIGLER)]


def veri_al(yerel=None):
    bugun = datetime.now(TR)
    if yerel:
        gecmis = pd.concat([oku(open(os.path.join(yerel, f), 'rb').read()) for f in sorted(os.listdir(yerel)) if f != 'fixtures.csv'], ignore_index=True)
        fx = oku(open(os.path.join(yerel, 'fixtures.csv'), 'rb').read())
    else:
        parcalar = []
        for s in sezon_kodlari(bugun):
            for k in LIGLER:
                b = indir(f'{BASE}/mmz4281/{s}/{k}.csv')
                if b:
                    parcalar.append(oku(b))
        gecmis = pd.concat(parcalar, ignore_index=True)
        b = indir(f'{BASE}/fixtures.csv')
        fx = oku(b) if b else pd.DataFrame()
    gecmis = normalize(gecmis).dropna(subset=['gev', 'gdep'])
    gecmis = gecmis.drop_duplicates(['lig', 'tarih', 'ev', 'dep']).sort_values('tarih').reset_index(drop=True)
    fx = normalize(fx) if len(fx) else gecmis.head(0)
    return gecmis, fx


# ---------------------------------------------------------------- model
HL = 10
ALPHA = 1 - 0.5 ** (1 / HL)


class Durum:
    """Takım başına ağırlıklı gol ortalamaları ve Elo; sadece geçmiş maçlarla güncellenir."""
    def __init__(self):
        self.t, self.lg, self.elo = {}, {}, {}

    def ozellik(self, lig, ev, dep):
        lh = self.lg.setdefault(lig, [1.5, 1.15, 0])
        yeni = 1440 if lh[2] > 200 else 1500
        h = self.t.setdefault((lig, ev), [lh[0], lh[1], 0]); a = self.t.setdefault((lig, dep), [lh[1], lh[0], 0])
        eh = self.elo.setdefault((lig, ev), yeni); ea = self.elo.setdefault((lig, dep), yeni)
        return [h[0], h[1], a[0], a[1], min(h[2], a[2]), lh[0], lh[1], (eh - ea) / 100]

    def guncelle(self, lig, ev, dep, g1, g2):
        lh = self.lg[lig]
        h, a = self.t[(lig, ev)], self.t[(lig, dep)]
        for s, f, ag in ((h, g1, g2), (a, g2, g1)):
            s[0] += ALPHA * (f - s[0]); s[1] += ALPHA * (ag - s[1]); s[2] += 1
        lh[0] += 0.01 * (g1 - lh[0]); lh[1] += 0.01 * (g2 - lh[1]); lh[2] += 1
        eh, ea = self.elo[(lig, ev)], self.elo[(lig, dep)]
        beklenen = 1 / (1 + 10 ** (-(eh + 60 - ea) / 400))
        sonuc = 1 if g1 > g2 else 0.5 if g1 == g2 else 0
        k = 20 * (1 + abs(g1 - g2)) ** 0.5
        self.elo[(lig, ev)] += k * (sonuc - beklenen); self.elo[(lig, dep)] -= k * (sonuc - beklenen)


KOLON = ['h_gf', 'h_ga', 'a_gf', 'a_ga', 'n', 'lg_h', 'lg_a', 'elo']


def X(df):
    c = lambda s: np.log(df[s].clip(0.2))
    return np.column_stack([c('h_gf'), c('a_ga'), np.log(df.lg_h), c('a_gf'), c('h_ga'), np.log(df.lg_a), df.elo,
                            *(df.lig == k for k in list(LIGLER)[1:])])


G = np.arange(11)


def olasilik(lh, la, rho=-0.06):
    M = np.outer(poisson.pmf(G, lh), poisson.pmf(G, la))
    M[0, 0] *= 1 - lh * la * rho; M[0, 1] *= 1 + lh * rho; M[1, 0] *= 1 + la * rho; M[1, 1] *= 1 - rho
    M /= M.sum()
    tot = G[:, None] + G[None, :]
    i, j = np.unravel_index(M.argmax(), M.shape)
    return dict(p1=np.tril(M, -1).sum(), px=np.trace(M), p2=np.triu(M, 1).sum(),
                ust=M[tot >= 3].sum(), kg=M[1:, 1:].sum(), skor=f'{i}-{j}', xg1=lh, xg2=la)


def r3(x):
    return None if x is None or (isinstance(x, float) and not np.isfinite(x)) else round(float(x), 3)


def tr_zaman(tarih, saat):
    """football-data saatleri İngiltere saatidir; Türkiye saatine çevir."""
    from zoneinfo import ZoneInfo
    try:
        h, mi = map(int, str(saat)[:5].split(':'))
        dt = datetime(tarih.year, tarih.month, tarih.day, h, mi, tzinfo=ZoneInfo('Europe/London')).astimezone(ZoneInfo('Europe/Istanbul'))
        return dt.strftime('%Y-%m-%d %H:%M')
    except Exception:
        return f'{tarih:%Y-%m-%d}'


def calistir(yerel=None):
    gecmis, fx = veri_al(yerel)
    print('geçmiş maç:', len(gecmis), ' yaklaşan:', len(fx))
    d = Durum(); rows = []
    for r in gecmis.itertuples():
        rows.append(d.ozellik(r.lig, r.ev, r.dep)); d.guncelle(r.lig, r.ev, r.dep, r.gev, r.gdep)
    F = pd.DataFrame(rows, columns=KOLON, index=gecmis.index)
    tr = pd.concat([gecmis, F], axis=1)
    tr = tr[tr.n >= 5]
    mh = PoissonRegressor(alpha=1e-4, max_iter=500).fit(X(tr), tr.gev)
    ma = PoissonRegressor(alpha=1e-4, max_iter=500).fit(X(tr), tr.gdep)

    # yaklaşan maçlar
    bugun = pd.Timestamp(os.environ.get('BUGUN') or datetime.now(TR).date())
    played = set(zip(gecmis.lig, gecmis.ev, gecmis.dep, gecmis.tarih))
    fx = fx[(fx.tarih >= bugun) & ~pd.Series([k in played for k in zip(fx.lig, fx.ev, fx.dep, fx.tarih)], index=fx.index, dtype=bool)].sort_values(['tarih', 'saat'])
    maclar = []
    if len(fx):
        Ff = pd.DataFrame([d.ozellik(r.lig, r.ev, r.dep) for r in fx.itertuples()], columns=KOLON, index=fx.index)
        f2 = pd.concat([fx, Ff], axis=1)
        lh, la = mh.predict(X(f2)), ma.predict(X(f2))
        for (i, r), a, b in zip(f2.iterrows(), lh, la):
            p = olasilik(a, b)
            m = dict(id=f"{r.lig}-{r.tarih:%Y%m%d}-{r.ev}-{r.dep}".replace(' ', '_'), lig=r.lig, lig_ad=LIGLER[r.lig],
                     tarih=f'{r.tarih:%Y-%m-%d}', saat=str(r.saat)[:5] if str(r.saat) not in ('nan', '') else '',
                     ev=r.ev, dep=r.dep, tr=tr_zaman(r.tarih, r.saat), az_veri=bool(r.n < 5),
                     model={k: (r3(v) if k != 'skor' else v) for k, v in p.items()},
                     oran={k: r3(getattr(r, k)) for k in ('o1', 'ox', 'o2', 'oust', 'oalt')})
            maclar.append(m)

    # tahmin geçmişi: yeni tahminleri ekle, sonuçlananları puanla
    yol = os.path.join(DOCS, 'gecmis.json')
    try:
        arsiv = json.load(open(yol, encoding='utf-8'))
    except Exception:
        arsiv = []
    var = {a['id'] for a in arsiv}
    for m in maclar:
        if m['id'] not in var:
            arsiv.append(dict(id=m['id'], lig=m['lig'], tarih=m['tarih'], ev=m['ev'], dep=m['dep'], model=m['model'], oran=m['oran'], skor=None))
        else:  # maç başlamadıysa en güncel tahmini tut
            for a in arsiv:
                if a['id'] == m['id'] and a.get('skor') is None:
                    a['model'], a['oran'] = m['model'], m['oran']
    sonuc = {(r.lig, f'{r.tarih:%Y-%m-%d}', r.ev, r.dep): (int(r.gev), int(r.gdep)) for r in gecmis.itertuples()}
    for a in arsiv:
        if a.get('skor') is None:
            s = sonuc.get((a['lig'], a['tarih'], a['ev'], a['dep']))
            if s:
                a['skor'] = f'{s[0]}-{s[1]}'
    arsiv = arsiv[-5000:]
    json.dump(arsiv, open(yol, 'w', encoding='utf-8'), ensure_ascii=False)

    data = dict(guncelleme=datetime.now(TR).strftime('%Y-%m-%d %H:%M'), ligler=LIGLER, maclar=maclar,
                istatistik=puanla(arsiv), son_veri=f"{gecmis.tarih.max():%Y-%m-%d}" if len(gecmis) else None)
    json.dump(data, open(os.path.join(DOCS, 'data.json'), 'w', encoding='utf-8'), ensure_ascii=False)
    print('yazıldı:', len(maclar), 'maç')


def puanla(arsiv):
    st = {}
    for a in arsiv:
        if not a.get('skor'):
            continue
        g1, g2 = map(int, a['skor'].split('-'))
        m, o = a['model'], a['oran']
        for anahtar in (a['lig'], 'hepsi'):
            s = st.setdefault(anahtar, dict(n=0, ms=0, kg=0, au=0, bahis=0, kar=0.0))
            s['n'] += 1
            y = 'p1' if g1 > g2 else 'px' if g1 == g2 else 'p2'
            s['ms'] += m[y] == max(m['p1'], m['px'], m['p2'])
            s['kg'] += (m['kg'] > .5) == (g1 > 0 and g2 > 0)
            s['au'] += (m['ust'] > .5) == (g1 + g2 >= 3)
            for p, od, w in ((m['p1'], o['o1'], y == 'p1'), (m['px'], o['ox'], y == 'px'), (m['p2'], o['o2'], y == 'p2'),
                             (m['ust'], o['oust'], g1 + g2 >= 3), (1 - m['ust'], o['oalt'], g1 + g2 < 3)):
                if od and p * od > 1.05:
                    s['bahis'] += 1; s['kar'] += (od - 1) if w else -1
    for s in st.values():
        s['kar'] = round(s['kar'], 2)
    return st


if __name__ == '__main__':
    yerel = sys.argv[2] if len(sys.argv) > 2 and sys.argv[1] == '--yerel' else None
    os.makedirs(DOCS, exist_ok=True)
    calistir(yerel)
