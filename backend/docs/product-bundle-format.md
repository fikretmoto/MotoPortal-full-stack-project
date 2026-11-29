# Ürün paketi (product bundle) JSON formatı

`import_product_bundle` komutu bir JSON dosyasındaki ürünleri, varyantlarını,
teknik özelliklerini ve (isteğe bağlı) medya yollarını içeri aktarır.
`export_product_bundle` aynı formatın v1 halini üretir.

Örnek dosya: [`examples/product-bundle-motosiklet.json`](examples/product-bundle-motosiklet.json)

## Kullanım

```powershell
# Önce kontrol: her şeyi yazar, raporlar, sonunda geri alır
python manage.py import_product_bundle docs/examples/product-bundle-motosiklet.json --dry-run --create-brands

# Yeni ürünleri oluştur (ürün zaten varsa hata verir)
python manage.py import_product_bundle urunler.json

# Var olan ürünleri JSON ile TAM eşitle (JSON'da olmayan alt kayıtlar silinir)
python manage.py import_product_bundle urunler.json --update

# Var olan ürünlerde yalnızca JSON'da dolu verilen alanları güncelle (hiçbir şey silinmez)
python manage.py import_product_bundle urunler.json --merge

# Dışa aktarma (v1, tek ürün)
python manage.py export_product_bundle ornek-marka-blade-250 --output blade.json
```

| Seçenek | Anlamı |
|---|---|
| *(yok)* | Ürünü oluşturur. Slug zaten varsa **hata**. |
| `--update` | Varsa ürünü ve tüm alt kayıtlarını (varyant, görsel, öne çıkan görsel, kaynak, etiket, özellik) JSON'daki hale getirir. **JSON'da olmayanlar silinir**; silinecek kayıtlar önceden uyarı olarak listelenir. Yoksa oluşturur. |
| `--merge` | Varsa yalnızca JSON'da **dolu** verilen alanları günceller. JSON'da olmayan varyant, görsel, özellik, etiket ve kaynaklar **asla silinmez**. Yoksa oluşturur. `--update` ile birlikte kullanılamaz. |
| `--create-brands` | Bulunamayan markayı yalnızca ad + slug ile oluşturur. Ad `product.brand_name`'den, yoksa slug'dan türetilir (`yeni-marka` → `Yeni Marka`). |
| `--dry-run` | Tüm yazımları gerçekten yapar (DB kısıtı hataları da yakalanır), eksik özellik raporunu üretir ve sonunda transaction'ı **geri alır**. |

Admin panelinden görsel/varyant eklenen ürünleri güncellerken `--merge` kullanın.

## Güvenlik ve transaction

1. Komut yalnızca PostgreSQL'e (HOST dolu) karşı çalışır.
2. **Tüm dosya önce doğrulanır.** Bütün ürünlerin bütün hataları tek bir listede
   toplanır; tek bir hata bile varsa veritabanına hiçbir şey yazılmaz.
3. Hata yoksa **tüm dosya tek bir transaction** içinde yazılır. Yazım sırasında
   bir veritabanı hatası olursa önceki ürünler dahil her şey geri alınır.

## Dosya yapısı

### v2 (önerilen, çok ürün)

```json
{
  "format_version": 2,
  "products": [ { "product": {...}, "tags": [], "attributes": {}, "variants": [], "images": [], "highlight_images": [], "resources": [] } ]
}
```

### v1 (export_product_bundle çıktısı, tek ürün)

```json
{ "format_version": 1, "product": {...}, "tags": [], "attribute_values": [{"attribute_slug": "...", "value": "..."}], "variants": [], "images": [], "highlight_images": [], "resources": [] }
```

v1 dosyaları aynen desteklenir. v2 öğelerinde de `attribute_values` listesi
kullanılabilir; `attributes` sözlüğü ile birlikte verilirse birleştirilir.

## `product` alanları

| Alan | Zorunlu | Not |
|---|---|---|
| `slug` | Hayır | Verilmezse `brand_slug` + `name`'den üretilir (Türkçe karakterler çevrilir: `ornek-marka-blade-250`). **Üretilen slug veritabanında zaten varsa hata** verilir — mevcut bir ürünü güncellemek için slug'ı açıkça yazın. |
| `name` | Evet* | max 150 |
| `brand_slug` | Evet* | Marka yoksa hata (`--create-brands` hariç) |
| `brand_name` | Hayır | Sadece `--create-brands` ile yeni marka oluşturulurken kullanılır |
| `category_slug` | Evet* | Kategori yoksa **her zaman hata**; kategoriler otomatik oluşturulmaz (`seed_catalog`) |
| `vehicle_model` | Hayır | `{"brand_slug": "...", "slug": "..."}` veya `null`. Yalnızca **Taşıtlar** (`tasitlar`) altındaki kategorilerde kullanılabilir |
| `product_code` | Hayır | Benzersiz; başka üründe kullanılıyorsa hata |
| `price`, `discount_price` | Hayır | Sayı veya metin (`"189900.00"`), en fazla 2 ondalık, negatif olamaz |
| `currency` | Hayır | `TRY` (varsayılan), `USD`, `EUR` |
| `stock_status` | Hayır | `in_stock` (varsayılan), `out_of_stock`, `pre_order`, `on_request` (Türkçe etiketler de kabul edilir: "Stokta") |
| `short_description` | Hayır | max 255 |
| `description` | Hayır | |
| `instagram_url`, `video_url` | Hayır | Geçerli URL olmalı |
| `whatsapp_number` | Hayır | max 20 |
| `cover_image` | Hayır | Medya depolamasındaki dosya yolu; boş bırakılabilir |
| `is_featured`, `is_active` | Hayır | `true/false` (ayrıca `evet/hayır`, `1/0`) |

\* `--merge` ile **var olan** bir ürün güncelleniyorsa yalnızca `slug` zorunludur.

**Boş değer:** `null`, `""` veya hiç yazılmamış alan "boş" sayılır.
Oluşturma ve `--update` modunda boş alan model varsayılanını alır;
`--merge` modunda boş alana **dokunulmaz**. `false` boş değildir.

## `attributes` (teknik özellikler)

Anahtar özellik slug'ı, değer tek bir değer ya da (çoklu seçimde) dizidir:

```json
"attributes": {
  "motor-hacmi": 249,
  "maksimum-guc": 26.5,
  "motor-tipi": "Tek Silindir",
  "renk": ["Siyah", "Kırmızı"],
  "abs": true,
  "on-lastik": "110/70-17"
}
```

| Veri tipi | Kabul edilen | Kaydedilen |
|---|---|---|
| `integer` | `249`, `"249"` | `"249"` |
| `decimal` | `26.5`, `"26.5"`, `"26,5"` | `"26.5"` |
| `boolean` | `true/false`, `"evet"/"hayır"`, `1/0` | `"true"` / `"false"` |
| `text` | metin | metin |
| `single_select` | tek seçenek | seçeneğin doğru yazımı |
| `multi_select` | seçenek dizisi (veya tek seçenek) | her seçenek ayrı satır |

**Seçenek eşleştirme** büyük/küçük harf, Türkçe karakter (İ/ı, Ş/ş, Ğ/ğ, Ü/ü,
Ö/ö, Ç/ç), boşluk ve noktalama farklarını tolere eder: `"TEK SİLİNDİR"`,
`"tek silindir"` → `Tek Silindir`. Veritabanına her zaman `AttributeOption`'daki
doğru yazım kaydedilir. Eşleşme yoksa hata verilir ve o özelliğin geçerli
seçenekleri listelenir.

Boş değerler (`null`, `""`, `[]`) "verilmemiş" sayılır.

### ⚠️ Kategori kalıtımı YOKTUR

Bir özelliğin kullanılabilmesi için `CategoryAttribute` bağlantısının **tam olarak
ürünün kategorisinde** bulunması gerekir. Üst kategorinin özellikleri alt
kategoriye, alt kategorinin özellikleri üst kategoriye geçmez.

`seed_catalog` motosiklet özelliklerini `motosiklet`, `naked`, `enduro`,
`adventure`, `touring`, `sport`, `chopper`, `cross`, `cub`, `klasik`
kategorilerinin **her birine ayrı ayrı** bağlar; bu yüzden şu an sorun olmaz.
Ancak admin'den elle yeni bir alt kategori eklenirse, o kategoriye özellik
bağlanmadan yapılan import "Ozellik bu kategoriye bagli degil" hatası verir.

### Eksik özellik raporu

Import (ve dry-run) sonunda her ürün için kategorisine bağlı olup boş kalan
özellikler **uyarı** olarak listelenir. `is_required=True` olan bağlantılar ayrıca
"ZORUNLU" olarak işaretlenir. Bu bir hata değildir; import yine tamamlanır.

## `variants`

| Alan | Not |
|---|---|
| `sku` | **Zorunlu**, tüm ürünlerde benzersiz. Başka üründe kullanılıyorsa hata |
| `color`, `size`, `trim`, `capacity`, `wheel_size`, `material`, `bundle` | Varyant kombinasyonu; aynı üründe aynı kombinasyon iki kez olamaz |
| `price` | Boşsa ürünün ana fiyatı kullanılır |
| `stock_quantity` | ≥ 0, varsayılan 0 |
| `barcode` | Benzersiz, boş olabilir |
| `is_default` | Bir üründe en fazla bir varsayılan varyant |
| `is_active` | Varsayılan `true` |

`--merge` modunda varyantlar `sku` ile eşleşir: var olan varyantın yalnızca dolu
verilen alanları güncellenir, yeni sku'lar eklenir, JSON'da olmayanlar kalır.

## Medya: `images`, `cover_image`, `highlight_images`, `resources`

Görseller **admin panelinden** eklenmek üzere tasarlanmıştır; bu alanların
hepsi boş bırakılabilir (`[]` / `null`). Komut dosya **indirmez veya yüklemez**;
verilen değer yalnızca medya depolamasındaki dosya yoludur ve dosyanın orada
zaten bulunması gerekir.

```json
"images": [{"image": "products/gallery/blade-1.jpg", "alt_text": "", "is_primary": true, "display_order": 0}],
"highlight_images": [{"attribute_slug": "motor-hacmi", "image": "products/highlights/blade.jpg", "title": "", "description": ""}],
"resources": [{"title": "Kullanım Kılavuzu", "file": "products/resources/blade.pdf", "display_order": 0}]
```

Yolu boş bir kayıt uyarı verilerek atlanır. `--merge`'de aynı yoldaki görsel ve
kaynak tekrar eklenmez; öne çıkan görsel özellik başına günceller.

> **Dikkat:** `--update` admin'den eklenmiş görselleri de siler (JSON'da yoksa).
> Admin'den medya eklenen ürünlerde `--merge` kullanın.

## Diğer kategoriler (kask, mont, …)

Şablon aynıdır; yalnızca `category_slug` ve `attributes` içindeki slug'lar
değişir (`category_attributes/<kategori>.py`). Taşıtlar dışındaki kategorilerde
`vehicle_model` `null` olmalıdır. Varyantlarda kask/mont için genellikle
`size` + `color`, akü için `capacity` kullanılır.
