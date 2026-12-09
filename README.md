# Mevzuat Takip

Resmî Gazete'yi her gün tarar; yeni kanun, karar, yönetmelik ve tebliğ başlıklarını
arşivler, **konulara** (vergi, SGK, İSG, enerji, gümrük…) göre etiketler ve aranabilir
bir web sayfası üretir. Yalnızca Python 3.9+ gerekir, ek kurulum yoktur.

## İlk çalıştırma

```bash
python mevzuat_takip.py update --backfill 30   # son 30 günü çek
# çıktı: site/index.html  (tarayıcıda açın)
```

Konuları ve anahtar kelimeleri `config.json` içinde düzenleyin (ilk çalıştırmada oluşur).
Sayfayı yeniden üretmek için: `python mevzuat_takip.py build`

## Her gün otomatik güncelleme

**Seçenek A — GitHub (bilgisayarınız kapalıyken de çalışır, ücretsiz)**
1. Bu klasörü bir GitHub deposuna yükleyin.
2. Settings → Pages → Source: **GitHub Actions**.
3. Actions sekmesinden "Günlük mevzuat güncellemesi" iş akışını bir kez elle çalıştırın
   (backfill: 30). Sonra her sabah 06:30'da kendiliğinden güncellenir ve sayfa yayınlanır.
   Not: Pages sayfası, depo özel olsa bile ücretsiz planda herkese açık yayınlanır; `site/` içeriği
   zaten kamuya açık mevzuat başlıklarıdır, ancak `config.json` (izlediğiniz konular) depoda görünür.

**Seçenek B — Kendi bilgisayarınızda**
- Linux/macOS: `crontab -e` → `30 6 * * * cd /yol/mevzuat-takip && python3 mevzuat_takip.py update`
- Windows: Görev Zamanlayıcı → Temel görev oluştur → Günlük → Program: `python`,
  Bağımsız değişken: `mevzuat_takip.py update`, Başlangıç: klasör yolu.

## Sayfa yapısı değişirse

Çekici, sayfa alındığı hâlde madde ayrıştıramazsa hata koduyla çıkar (GitHub'da iş akışı
kırmızı olur ve e-posta gelir). Ayrıştırıcıyı kaydettiğiniz bir sayfayla denemek için:

```bash
python mevzuat_takip.py parse kayit.html --date 2026-12-05
python -m unittest discover -s tests
```

## Sınırlar

- Yalnızca **başlıkları** ve resmî bağlantıları toplar; metin analizi/özet yapmaz.
- İlan bölümü varsayılan olarak hariçtir (`config.json` → `include_ilan`).
- Konu etiketleri anahtar kelime eşleşmesidir; kaçırabilir veya fazla eşleştirebilir.
- Bağlayıcı olan yalnızca Resmî Gazete'deki yayındır; bu araç hukuki görüş vermez.
