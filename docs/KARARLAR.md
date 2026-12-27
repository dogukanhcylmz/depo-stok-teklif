# Kararlar
 
## 1. En önemli üç karar
 
1.Stoğu hareketlerden baştan hesaplamak.
Yeni bir hareket gelince o şirketteki o ürünün bütün hareketlerini tarih sırasıyla baştan oynatıyorum. Böylece geç, tekrarlı veya sırası bozuk gelen hareketler ayrı kod gerektirmeden doğru sonuç veriyor. Depo bazında hesabı eledim, çünkü transfer iki depoyu bağlıyor ve kaynağın FIFO sırası değişince hedefin maliyeti de değişiyor. Artımlı güncelleme ve geri sarmayı da eledim; karmaşıktı ve iki günde güvenle test edilemezdi. Bedeli, geçmiş uzadıkça hesabın pahalılaşması.
 
2.Asenkron işlemeyi PostgreSQL kuyruğuyla yapmak.
Hareket ve hesap işi aynı transaction'da yazılıyor, yanıt commit'ten sonra dönüyor; 2xx dönen hareket kaybolmuyor. İşleyici her API kopyasının içinde çalışıyor, biri çökerse iş kuyrukta kalıyor ve diğeri devam ediyor. Redis/RabbitMQ fazladan altyapı, ayrı worker konteyneri de fazladan parça olacağı için elendi. Bedeli, stoğun kısa bir gecikmeyle güncellenmesi.
 
3.Para hesabını kesirle (Fraction) yapmak.
33.63 / 12 gibi bölmeler sonsuz ondalık üretiyor. Yalnızca en sonda yuvarlamak için maliyeti motorda kesir, veritabanında pay/payda olarak tutuyorum. float yuvarlama hatası, Decimal ise bölmede kesinlik kaybı yüzünden elendi.
 
## 2. Gereksinim boşlukları ve varsayımlar
 
- Aynı tarihli hareketler `movementId` sırasıyla işlenir.
- Aynı `movementId` veya `quoteId` farklı içerikle gelirse ilk kayıt geçerlidir.
- Girişi gelmemiş çıkış reddedilmez, borç olarak tutulur; sonraki giriş önce borcu kapatır.
- Dizideki geçersiz hareket nedeniyle birlikte kaydedilir, diğerleri işlenir.
- Saat dilimi olmayan tarih reddedilir, çünkü sıralaması belirsizdir.
- Marj, maliyet üzerine kâr oranıdır; eşitlik yeterlidir, onay gerekmez.
- Aynı ürün birden çok satırdaysa stok kontrolü toplam miktara yapılır.
- Teklif oluştururken eldeki stoktan rezerv düşülmez.
- Kabul edilmiş teklif iptal edilebilir, rezervasyonu serbest kalır.
- Eldekinden fazla Hold sınırlanmaz, çünkü geç gelen bir girişten önce işlenmiş olabilir. Kullanılabilir stok eksiye düşerse 0 gösterilir.
- Transfer karantinayı taşımaz, karantina kaynak depoda kalır.
 
## 3. Bilinen eksikler ve 10 kat yük
 
- Kabul, aynı anda gelen Hold'dan önce kilidi alırsa karantinayı görmeden onaylanır.
- Bekleyen hesap hata verirse teklif ve kabul son yazılmış stokla devam eder.
- Teklif karantinayı hesaba katmaz (belge gereği); onay gerekmeyen bir teklif kabulde 409 alabilir.
- Yük testi 3 ürünle, tek bilgisayarda ve kısa süreli yapıldı. Çok ürünlü veride yalnızca hesap sorgusunu ölçtüm (203 ürün, indeks kullanılıyor, 0,36 ms); yük altındaki davranışı ölçmedim.
 
10 kat yükte ilk zorlanan yer POST /movements oldu: p95 süresi 72 msden 725 msye çıktı, hedeflenen snde 100 istek yerine 91,7'de kaldı. Teklif ve stok okuma etkilenmedi. Olası neden, aynı ürün hesaplanırken kuyruğa eklemenin beklemesi; bunu ayrıca ölçmedim.
 
Asıl risk ise uzun geçmişli ürünler. 10 bin hareketli bir üründe stoğun güncellenmesi 3 saniye sürdü ve bunun yalnızca 5,9 ms si SQL'di, yani maliyet Python'daki hesapta. İlk iyileştirmem, ürün başına ara kayıt tutup hesabı baştan değil, uygun son kayıttan başlatmak olurdu.