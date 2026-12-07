# Maç Konseyi

Süper Lig, Premier Lig, La Liga, Serie A, Bundesliga ve Ligue 1 maçları için MS 1X2, KG Var ve 2.5 Alt/Üst tahminleri.

- Veriler her gün football-data.co.uk'tan otomatik alınır (GitHub Actions, ücretsiz).
- Tahminleri Elo + Poisson istatistik modeli yapar; Claude kullanım hakkı harcanmaz.
- Site: GitHub Pages, `docs/` klasörü.
- Bir maç için "22 ajana sor" düğmesi maçı kopyalar ve Claude'daki 22 ajanlı konsey sayfasını açar (yalnızca o zaman Claude hakkı kullanılır).

Elle güncellemek: Actions → "Verileri güncelle" → Run workflow.
