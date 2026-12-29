# CS2 Fragmovie

Bir CS2 demosundaki killerini bulup 120 FPS fragmovie ya da ayrı klipler üreten yerel araç.

```
.dem(.zst) ─> parser.py ─> plan.json ─> recorder.py ─> ham kayıtlar ─> assembler.py ─> .mp4
```

## Web sitesi

Siteden inen `CS2-Fragmovie-Kur.exe` bir kez çalıştırılır; sonra sitedeki **Programı başlat** düğmesi yeter
(`cs2fragmovie://` adresi, `fragmovie/install.py`). Kaynak koddan çalıştırmak için `baslat.bat`'a çift tıkla; site <http://127.0.0.1:8777> adresinde açılır. Demoyu sürükle, oyuncuyu ve
sahneleri seç, **Videoyu çıkar**'a bas. Demoların ve videoların bilgisayarında kalır.

- Açılan siyah pencere sitenin kendisidir; kapatırsan site ve süren kayıt durur.
- İşler sırayla yapılır. Yarım kalan iş "Tekrar dene" ile kaldığı sahneden sürer.
- Aynı demodan yeni klip çıkarırken daha önce kaydedilmiş sahneler tekrar çekilmez. Ses, ekran veya
  çözünürlük değişirse yeniden kaydedilir; dosya boyutu ve geçiş değişirse kaydedilmez.
- Videolar `output_dir/web`, demolar ve ham kayıtlar `work_dir` altındadır. Demoyu siteden silince ham
  kayıtları da silinir, bitmiş videolar kalır.

### Video türleri

| Tür | Ne çekilir |
|---|---|
| Tüm killer | Aynı round'daki killer tek sahnedir; aralarındaki uzun boşluklar kesilir |
| 3K / 4K ve üstü | Bir oyuncunun o kadar kill aldığı round'lar |
| Entry killer | Round'un ilk kill'i |
| Entry denemeleri | Round'un ilk düellosu, kazanılsa da kaybedilse de |
| Clutchlar | Oyuncunun takımında tek kaldığı andan round sonuna kadar, alınsa da kaybedilse de |

Oyuncu yerine **Herkes** seçilirse "Tüm killer" her round'u kill sırasıyla, her kill'i alanın gözünden çeker.

### Görüntü

Tam HUD, radar, X-Ray, oyuncu adı, 120/90/60 FPS ve hareket bulanıklığı sitedeki ayarlardan seçilir. Rakip
gözünden çekilen parçaların ilk 2 saniyesinde "Enemy POV" yazar. Ad ve yazılar video birleştirilirken eklenir,
bunlar için yeniden kayıt gerekmez; FPS, HUD ve radar değişince sahneler yeniden kaydedilir.

Radar sınırları oyunun kendi dosyalarındandır: boyut 0,8-1,3, yakınlık 0,25-1.

**Pro oyuncunun ayarları:** Ayarların üstündeki kutuya prosettings.net oyuncu linki yapıştırılınca program o sayfayı
indirip crosshair, viewmodel, HUD, radar, çözünürlük, ölçekleme ve grafik ayarlarını doldurur; X-Ray'i kapatır.
Seçilen crosshair yalnız oyuncunun sahnelerindedir, Enemy POV'da rakibin demodaki crosshair'i kalır. Parlaklık, tam
ekran modu, V-Sync, Reflex ve digital vibrance kaydedilen görüntüyü değiştirmediği için alınmaz. Grafik ayarları
yalnız kayıtta kullanılan ayrı CS2 profiline yazılır.

Oyuncunun 3K, 4K ve ACE yaptığı round'ların solunda yıldız vardır.

## İnternette yayınlama (Vercel)

Vercel yalnızca sayfayı barındırır. CS2, HLAE ve ekran kartı gerektiği için videoyu her kullanıcının kendi
bilgisayarındaki program çıkarır; sayfa tarayıcıdan ona (`127.0.0.1:8777`) bağlanır. Program, adresini
kullanıcının onaylamadığı hiçbir siteyi kabul etmez.

1. Bu dosyaları GitHub'da **herkese açık** bir depoya yükle.
2. Depoda **Releases > Create a new release**: etiket `v2`, dosya olarak `CS2-Fragmovie-Kur.exe` ekle, yayınla.
   Dosya adı aynen böyle olmalı; sitedeki "Programı indir" bağlantısı onu arar.
3. Vercel'de **Add New > Project** ile depoyu seç, ayarlara dokunmadan **Deploy** de.

İndirme bağlantısı çıkmazsa Vercel'de `PROGRAM_URL` ortam değişkenine kurulum dosyasının adresini yaz ve yeniden yayınla.
Güncellemede `paketle.py` hepsini yeniden üretir: kaynak depoya, `CS2-Fragmovie-Kur.exe` yeni bir Release'e.

```powershell
.venv\Scripts\python.exe paketle.py
```

## Komut satırı

`config.json`'da `demo_path` ve `player` ayarlıyken tüm adımlar:

```powershell
.venv\Scripts\python.exe -m fragmovie
```

Adımlar ayrı ayrı da çalışır:

| Komut | Ne yapar |
|---|---|
| `-m fragmovie.parser` | Killeri bulur, planı yazar ve özetler |
| `-m fragmovie.parser --list-players` | Demodaki oyuncuları listeler |
| `-m fragmovie.recorder` | CS2'yi açıp eksik parçaları kaydeder |
| `-m fragmovie.recorder --dry-run` | Oyunu açmadan kayıt betiğini yazar |
| `-m fragmovie.assembler` | Kayıtları videoya çevirir |

Kayıt yarıda kesilirse aynı komut yalnızca eksik parçaları kaydeder.

## Gerekenler

- **Counter-Strike 2** (Steam). Yeri kendiliğinden bulunur; bulunmazsa `paths.cs2_exe`.
- **HLAE** 2.190 veya üstü: <https://github.com/advancedfx/advancedfx/releases>. Zip'i bir klasöre
  aç, `paths.hlae_exe`'ye `HLAE.exe` yolunu yaz.
- **NVENC açabilen bir FFmpeg.** FFmpeg 9 en az 610 sürücüsü ister. GTX 10 serisinin son sürücü
  ailesi 580 olduğu için o kartlarda FFmpeg 7.1 kullan (`paths.ffmpeg_exe`).
- Python 3.14 (`.zst` açmak için) ve paketler:

```powershell
py -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements.txt
```

## Durum

| Parça | Nasıl denendi |
|---|---|
| parser | Gerçek Faceit demosunda; kill ve ölüm sayısı skor tablosuyla aynı |
| Entry, clutch, Herkes, round birleştirme | İki gerçek demonun planında; **oyunda henüz kaydedilmedi** |
| assembler | Gerçek kayıtlarla ve yapay görüntülerle |
| recorder | Gerçek CS2 + HLAE 2.194.0'da; 18 parçanın 2'sinde dürbün görüntüsü dondu, yeniden kayıtta düzeldi. Donma artık kendiliğinden bulunup yeniden kaydedilir (`quality.py`) |

## Bilinmesi gerekenler

- **CS2 kayıtta `-insecure` ile açılır.** HLAE oyuna eklendiği için bu şarttır. Bu oturumda VAC'lı
  sunucuya girilemez; kayıt bitince oyun kapanır, sonraki normal açılış etkilenmez.
- **Kendi CS2 ayarların değişmez.** Kayıt oturumu `work_dir/cs2-profile` altında ayrı ayar tutar.
- **Rakip POV'u bir tekrardır.** `spec_player` ölü oyuncuya geçemediği için aynı an kurbanın gözünden
  baştan gösterilir (3 sn önce, 0,5 sn sonra). Yeri `opponent_pov_placement` ile seçilir; filmdeki sayısını
  `opponent_pov_max_count` sınırlar.
- **Yanlış kamera kaydedilmez.** Betik her parçadan önce kimin gözünden bakıldığını SteamID ile
  doğrular; dört denemede düzelmezse parçayı atlayıp bildirir.
- **Slot ve ses numaraları farklıdır.** `spec_slot` (1 tabanlı) `spec_player` içindir; `user_id`
  (0 tabanlı) `tv_listen_voice_indices` bit'idir.
- **Etiketler round'a göredir.** Aynı round'daki killer, araları ne kadar açık olursa olsun tek sahnedir (`round_5_4K`).
- **Öldükten sonra gelen kill** (molotof, bomba) kurbanın gözünden gösterilir; ölü oyuncu izlenemez.

## Test

```powershell
.venv\Scripts\python.exe -m pytest -q
```
