# Entegre Tüketici Hakları ve Ürün Analiz Platformu - Backend API

Bu proje, tüketicilerin hak arama süreçlerini kolaylaştıran ve gıda/tüketim ürünlerinin içeriklerini analiz eden entegre mobil/web uygulamasının backend servisidir.

FastAPI ile modüler bir mimaride geliştirilmiştir. Gelecekte eklenecek tüm modüller (Görsel Kusur Analizi, Hak ve Mevzuat Analizi, Dilekçe Paketi vb.) bu yapı üzerine kolayca entegre edilecektir.

---

## 📱 Proje Modülleri Yol Haritası

| Modül | Durum | Açıklama |
| :--- | :---: | :--- |
| **Ürün ve İçerik Analizi (Barkod)** | ✅ **Tamamlandı** | Kamera/barkod ile okutulan ürünün Open Food Facts üzerinden besin, içerik, alerjen ve sağlık skorlarını analiz eder. |
| **Hakkım Var (Tüketici Danışmanı AI Chat)** | ✅ **Tamamlandı** | Çoklu sağlayıcı havuzu (Gemini ➔ Groq ➔ OpenRouter) ve anahtar rotasyonuyla çalışan, hafızalı tüketici hakları danışmanı. |
| **Görsel Kusur Analizi** | ✅ Uygulandı | Ürün fotoğrafını destekleyen sohbet uç noktası, Gemini analizi ve Supabase geçmişi. |
| **Dilekçe ve Kanıt Paketi** | ⏳ Planlandı | Tüketici Hakem Heyeti için başvuru dilekçesi ve kanıt dosyasını PDF olarak üretir. |
| **Firma Bilgileri ve Ön İhtar** | ⏳ Planlandı | Faturadan firma bilgilerini okuyarak noter/mail ön ihtar metni hazırlar. |
| **TÜBİS Başvuru Rehberi** | ⏳ Planlandı | E-devlet TÜBİS sistemine adım adım başvuru kılavuzu sunar. |

---

## 🚀 Kurulum ve Çalıştırma

### 1. Gereksinimleri Yükleme
```bash
pip install -r requirements.txt
```

### 2. Sunucuyu Başlatma
```bash
uvicorn app.main:app --reload --host 0.0.0.0 --port 8000
```
> Mobil cihazdan test ediyorsanız bilgisayarınızın yerel IP adresini kullanabilirsiniz (Örn: `http://192.168.1.XX:8000`).

### 3. Swagger Dokümantasyon Arayüzü
Sunucuyu başlattıktan sonra tarayıcınızdan interaktif API dökümanına ulaşabilirsiniz:
- **Swagger UI:** [http://localhost:8000/docs](http://localhost:8000/docs)
- **ReDoc:** [http://localhost:8000/redoc](http://localhost:8000/redoc)

---

## 📡 Frontend (Mobil) Entegrasyon Kılavuzu

### 1. Barkod Analizi Endpoint'i (POST)

Mobil taraf yalnızca okunan barkod numarasını POST gövdesinde gönderir:

```http
POST /api/v1/products/analyze
Content-Type: application/json

{
  "barcode": "8690504135913",
  "include_raw": false
}
```

> **İpucu:** Eğer Open Food Facts'in 240+ ham alanının hiçbir filtreden geçmemiş orijinal halini de görmek isterseniz `"include_raw": true` gönderebilirsiniz. Bu durumda tüm orijinal veri `data.raw_openfoodfacts` altında gelecektir.

Standart yanıt ürün adı, marka, gramaj, kategori, fotoğraflar, içindekiler, besin değerleri, Nutri-Score, NOVA işlenme grubu ve katkı maddelerini içerir. Kaynakta ilave şeker değeri varsa `data.nutrition.added_sugars_100g` ve `data.nutrition.added_sugars_serving` alanlarında görünür. Eksik değer `null` olarak döner.

#### Yanıt Durum Kodları:
- **`400 Bad Request`**: Barkod boş veya rakam dışı karakter içeriyor.
- **`200 OK`**: Ürün bulundu ve başarıyla analiz edildi (`success: true`).
- **`404 Not Found`**: Bu barkoda ait ürün bulunamadı (`success: false`).
- **`502 Bad Gateway`**: Dış servis (Open Food Facts) yanıt vermedi (`success: false`).
- **`500 Internal Server Error`**: Beklenmeyen analiz hatası.

---

### 2. Sağlık Kontrolü (HEAD & GET)
- **`GET /health`** ve **`HEAD /health`**: Uptime/Render servis kontrolleri için her iki HTTP metodunu da destekler.

---

### 2. Örnek JSON Yanıtı ve Frontend Kullanımı

```json
{
  "success": true,
  "message": "Ürün bilgileri başarıyla getirildi ve analiz edildi.",
  "barcode": "8690504135913",
  "data": {
    "barcode": "8690504135913",
    "product_name": "ülker çikolata",
    "brand": "Ülker",
    "quantity": "36 g",
    "quantity_value": 36,
    "quantity_unit": "g",
    "categories": [
      "Stuffed Wafers",
      "Candy Chocolate Bars",
      "Chocolate Biscuity Bars"
    ],
    "images": {
      "front_url": "https://images.openfoodfacts.org/images/products/869/050/413/5913/front_tr.81.400.jpg",
      "ingredients_url": "https://images.openfoodfacts.org/images/products/869/050/413/5913/ingredients_tr.58.400.jpg",
      "nutrition_url": "https://images.openfoodfacts.org/images/products/869/050/413/5913/nutrition_tr.11.400.jpg",
      "packaging_url": null,
      "thumbnail_url": null,
      "all_images": {}
    },
    "nutrition": {
      "serving_size": "1 serving (36 g)",
      "energy_kcal_100g": 543.0,
      "energy_kcal_serving": 195.0,
      "fat_100g": 31.0,
      "fat_serving": 11.2,
      "saturated_fat_100g": 14.0,
      "saturated_fat_serving": 5.04,
      "carbohydrates_100g": 58.0,
      "carbohydrates_serving": 20.9,
      "sugars_100g": 38.0,
      "sugars_serving": 13.7,
      "added_sugars_100g": 38,
      "added_sugars_serving": 13.7,
      "fiber_100g": 2.4,
      "fiber_serving": 0.864,
      "proteins_100g": 6.5,
      "proteins_serving": 2.34,
      "salt_100g": 0.26,
      "salt_serving": 0.0936,
      "sodium_100g": 0.104,
      "levels": {
        "fat": { "raw_level": "high", "label_tr": "Yüksek", "color": "red" },
        "saturated_fat": { "raw_level": "high", "label_tr": "Yüksek", "color": "red" },
        "sugars": { "raw_level": "high", "label_tr": "Yüksek", "color": "red" },
        "salt": { "raw_level": "low", "label_tr": "Düşük", "color": "green" }
      }
    },
    "ingredients": {
      "raw_text": "Şeker, Buğday unu, bitkisel yağlar...",
      "items": [
        "Şeker",
        "Buğday unu",
        "bitkisel yağlar (palm",
        "tam hidrojenize palm",
        "fındık püresi (%10)",
        "süt tozu"
      ],
      "has_palm_oil": true,
      "is_vegan": false,
      "is_vegetarian": null
    },
    "health_scores": {
      "nutriscore_grade": "E",
      "nutriscore_score": null,
      "nutriscore_description": "Çok düşük besin kalitesi (Sık veya fazla tüketilmesi önerilmez)",
      "nova_group": 4,
      "nova_description": "Aşırı işlenmiş gıda"
    },
    "safety_alerts": {
      "additives": [],
      "additives_count": 0
    }
  }
}
```

---

### 3. Mobil UI İçin Eşleme Tablosu

| Mobil Ekran Öğesi | Backend Alanı | Açıklama |
| :--- | :--- | :--- |
| **Ürün Başlığı & Marka** | `data.product_name` / `data.brand` | Ürünün adı ve üreticisi |
| **Kapak Fotoğrafı** | `data.images.front_url` | Ön yüz yüksek kaliteli fotoğraf |
| **İçindekiler Fotoğrafı** | `data.images.ingredients_url` | Etiket/içerik fotoğrafı (modal veya galeri) |
| **Besin Tablosu Fotoğrafı** | `data.images.nutrition_url` | Orijinal besin tablosu fotoğrafı |
| **Nutri-Score Rozeti** | `data.health_scores.nutriscore_grade` | 'A', 'B', 'C', 'D', 'E' harfli badge |
| **Trafik Işıkları (Riskler)** | `data.nutrition.levels` | Şeker, Tuz, Yağ için `color` ('red', 'yellow', 'green') ve `label_tr` |
| **Gramaj ve kategori** | `data.quantity` / `data.categories` | Etiketteki net miktar ve kategori listesi |
| **İlave şeker** | `data.nutrition.added_sugars_100g` / `added_sugars_serving` | 100 g ve porsiyon başına bildirilen gram |
| **Gıda işleme** | `data.health_scores.nova_group` | NOVA grubu (1–4) |
| **Katkı maddeleri** | `data.safety_alerts.additives` | Kaynakta listelenen katkı maddeleri |
| **Palm Yağı / Vegan Uyarıları** | `data.ingredients.has_palm_oil` / `is_vegan` | Boolean değerlerine göre ikon/uyarı rozeti |

---

---

## 🤖 2. Modül: "Hakkım Var" Tüketici Danışmanı AI Asistanı

Bu modül, kullanıcıların yaşadığı ayıplı mal, cayma hakkı, garanti, iade ve tüketici uyuşmazlıklarında rehberlik eden yapay zeka asistanıdır.

### 🧠 Mimari Özellikleri:
1. **Sohbet hafızası:** Sunucu sonraki turda özel `model_summary` alanını bağlam olarak modele verir. Kullanıcıya gösterilen `user_summary`, önceki olayların sonuna yeni gelişmelerin eklendiği Markdown zaman çizelgesidir. Devam eden sohbetlerde istemci `chat_id` gönderir.
2. **Çoklu Sağlayıcı Öncelik Havuzu (Multi-Provider Priority):**
   * **1. Öncelik:** Google Gemini (`gemini-2.0-flash`, `gemini-1.5-flash`, `gemini-1.5-pro`)
   * **2. Öncelik:** Groq (`llama-3.3-70b-versatile`, `llama-3.1-8b-instant`)
   * **3. Öncelik:** OpenRouter (Ücretsiz modeller havuzu)
3. **Yönetmen (Director) Anahtar Rotasyonu:**
   * Çevre değişkenlerinde virgülle ayrılmış birden fazla API anahtarı tanımlanabilir (Örn: `GEMINI_API_KEYS="key1,key2,key3,key4,key5"`).
   * Herhangi bir anahtar kota hatası (`HTTP 429`) verdiğinde Yönetmen anında sonraki anahtara geçer; tüm anahtarlar biterse sıradaki modele, ardından sıradaki sağlayıcıya (Gemini ➔ Groq ➔ OpenRouter) geçiş yapar.
4. **İstek Telemetrisi:**
   * Her yanıtta `metrics` objesi altında kullanılan sağlayıcı, model, giriş/çıkış token sayıları, istek süresi (ms) ve deneme sayısı raporlanır.

---

### Kayıt, giriş ve sohbet oturumu

- `POST /api/v1/auth/register` alanları: `full_name` (ad soyad), `email`, `age` (tam sayı), `gender` ve `password` (en az 8 karakter). Profil bilgileri Supabase Auth kullanıcı meta verisine kaydedilir. E-posta doğrulaması açıksa yanıt `email_confirmation_required: true` ve `session: null` içerir.
- `POST /api/v1/auth/login` alanları: `email` ve `password`. Başarılı yanıt `access_token`, `refresh_token`, `expires_in` ve `user` içerir.
- `POST /api/v1/auth/refresh` isteği son tokenı `{"refresh_token":"<refresh_token>"}` JSON gövdesinde alır. Bearer erişim tokenı gerekmez. Başarılı yanıt, girişle aynı oturum şemasını kullanır ve `access_token`, `refresh_token`, `expires_in`, `token_type` ve `user` döndürür.
- Mobil istemci oturum tokenlarını güvenli depolamada tutar ve korumalı isteklere `Authorization: Bearer <access_token>` ekler. Erişim tokenı dolduğunda tek bir yenileme isteği başlatın. Başarılı olursa iki tokenı birlikte güncelleyip 401 alan isteği bir kez yeniden gönderin. Yenilemenin kendisi 401 dönerse tekrar girişe yönlendirin. Geçici servis ve bağlantı hatalarında mevcut oturumu koruyun.
- Girişten sonra `GET /api/v1/chat/chats` çağrılır. Yeni sohbette `chat_id` atlanır, takip mesajlarında dönen `chat_id` kullanılır. Hesap değiştirirken eski sohbet listesi ve seçili sohbet kimliği temizlenir.
- Yeni sohbetin sahibi sunucuda doğrulanan hesabın kimliğidir. Eski sahipsiz sohbetler otomatik olarak bir hesaba atanmaz.

#### Supabase kurulumu

Supabase Auth'ta **Email** sağlayıcısını etkinleştirin. Backend ortamında `SUPABASE_URL` (proje URL'si), `SUPABASE_AUTH_PUBLIC_KEY` (publishable veya legacy anon anahtarı) ve mevcut sunucuya özel `SUPABASE_KEY` (service_role) ayarlanmalıdır. `SUPABASE_KEY` mobil uygulamayla paylaşılmaz. E-posta doğrulaması için Auth e-posta ve yönlendirme ayarlarını mobil giriş akışına göre yapılandırın.

Mevcut Supabase projesinde `supabase_auth_migration.sql` dosyasını uygulayın. Yeni projede `supabase_schema.sql` erişim kurallarını zaten içerir. Sohbet ekranı kayıt/giriş ile birlikte yayımlanmalıdır çünkü kullanıcıya özel sohbet istekleri artık oturum gerektirir.

`supabase_profiles.sql`, mevcut ve yeni Supabase projelerinde `public.profiles` tablosunu kurar. Auth kullanıcı kaydı ve e-posta/profil bilgisi değişiklikleri tabloya eşitlenir. Mevcut Auth hesapları da doldurulur. Oturum açan kullanıcı yalnızca kendi profilini okuyabilir ve profil değişiklikleri Supabase Auth üzerinden yapılır. Şifre Supabase Auth tarafından yönetilir.

### 📡 Chat API Kullanımı

#### Mesaj Gönderme

Metin mesajları için mevcut JSON sözleşmesi korunur:

```http
POST /api/v1/chat/message
Content-Type: application/json
Authorization: Bearer <access_token>

{
  "message": "Satın aldığım telefon 3 gün sonra arızalandı, satıcı iade almıyor. Ne yapabilirim?",
  "chat_id": "b2c3d4e5-f6a7-..."
}
```

Tek görselli mesajlar `multipart/form-data` ile gönderilir. JPEG, PNG ve WebP kabul edilir; üst sınır 8 MB'dir:

```bash
curl -X POST http://localhost:8000/api/v1/chat/message \
  -H "Authorization: Bearer <access_token>" \
  -F "message=Telefon ekranındaki hasarı inceleyebilir misin?" \
  -F "chat_id=b2c3d4e5-f6a7-..." \
  -F "image=@telefon-hasari.jpg;type=image/jpeg"
```

Multipart isteğinde `chat_id` yerine `conversation_id` da kabul edilir. Yalnızca görsel göndermek için `message` alanını atlayabilirsiniz. Swagger, JSON için `ChatMessageRequest`, multipart için `ChatMultipartMessageRequest` şemasını gösterir. Eski JSON istemcilerinin `image_base64` ve `image_url` alanları desteklenmeye devam eder. Yeni görsel yüklemelerinde `image` dosya alanını kullanın.

#### Örnek JSON Yanıtı
```json
{
  "success": true,
  "response": "6502 sayılı Tüketicinin Korunması Hakkında Kanun'un 11. maddesi uyarınca, ayıplı mal tesliminde bedel iadesi, ayıp oranında indirim, ücretsiz onarım veya ayıpsız misli ile değişim olmak üzere 4 seçimlik hakkınız mevcuttur...",
  "user_summary": "## Süreç\n\n- **Ürün:** Telefon arızası bildirildi.\n- İade seçenekleri açıklandı.",
  "summary": "## Süreç\n\n- **Ürün:** Telefon arızası bildirildi.\n- İade seçenekleri açıklandı.",
  "actions": [],
  "chat_id": "b2c3d4e5-f6a7-...",
  "metrics": {
    "provider": "gemini",
    "model": "gemini-2.0-flash",
    "input_tokens": 142,
    "output_tokens": 96,
    "total_tokens": 238,
    "latency_ms": 1050.4,
    "status": "success",
    "error_type": null,
    "attempts_count": 1
  },
  "attachments": []
}
```

Görselli yanıtlarda `attachments` alanı dosya kimliğini, MIME türünü, boyutunu, süreli imzalı URL'yi ve kaydedilen analiz sonucunu içerir. Eski bir sohbetin mesajları listelendiğinde bu URL Storage üzerinden yeniden üretilir; veritabanında signed URL saklanmaz.

Sohbet yanıtı ve sohbet listesi, kullanıcıya gösterilecek güncel zaman çizelgesini `user_summary` alanında döndürür. Eski istemciler için `summary` aynı değeri taşır. Özel `model_summary` sunucuda kalır. Arayüz, `response` ve `user_summary` alanlarını Markdown olarak görüntüleyebilir. `actions` listesi en fazla iki öğe içerir. Arayüz her öğeyi `type` alanına göre render edebilir.

- `input` gerekli bilgileri `fields` içinde listeler.
- `contact_form` şirket mesajını hazırlar. Doğrulanamayan adres ve iletişim alanları `null` dönebilir.
- `flowchart` adımları `steps` içinde verir. `step` sırası 1'den başlar ve mevcut `title` alanı da döner.
- `petition_draft` muhatap, konu, Markdown taslak, kişisel bilgi yer tutucuları ve varsa resmî başvuru bağlantısını verir.
- Genel yanıtlar `actions: []` döndürür. `input` tek başına kullanılır. İkinci aksiyon, istenen ayrı bir adımı karşılıyorsa `flowchart` ile bir taslak birlikte dönebilir.
- Sohbet geçmişinde her aksiyon yine ayrı bir `type: "action"` kaydıdır. Kayıt sırası yanıttaki listenin sırasını izler.

#### Sağlayıcı Havuzu Durumu
```http
GET /api/v1/chat/providers
```
Kayıtlı Gemini, Groq ve OpenRouter anahtarlarının havuz durumunu listeler.

---

## 🗄️ Supabase Veritabanı Kurulumu
Projedeki `supabase_schema.sql` dosyasını Supabase SQL Editöründe çalıştırarak şu tabloları oluşturabilirsiniz:
* **`chats`**: Mevcut projede önce `supabase_chat_summaries.sql` geçişini uygulayın. Eski `summary` ve `assistant_summary` sütunlarındaki bağlamı ve geçici çift özetleri taşır. Önceki sütunları kaldırmadan önce bu geçişi ve yeni backend dağıtımını tamamlayın. Yeni projelerde `supabase_schema.sql` doğrudan `model_summary` ve `user_summary` sütunlarını oluşturur.
* **`messages`**: `chat_id`, `role` (user/assistant), `content`, `sequence`.
* **`ai_request_logs`**: AI sağlayıcısı, model, harcanan tokenlar, istek süresi ve kota hata logları.
* **`attachments`**: Mesaj ve sohbetle ilişkili görsel metadata bilgileri ile kalıcı `storage_path`.
* **`attachment_analyses`**: Görsel için kullanılan model ve yapılandırılmış analiz sonucu.

Şema özel `chat-images` Storage bucket'ını ve 8 MB/MIME sınırlarını oluşturur. Görsel işlemleri için backend'de `SUPABASE_KEY` olarak Supabase `service_role` anahtarı kullanın ve anahtarı istemciye vermeyin. Sohbet API'sinde kullanıcı bazlı yetkilendirme eklenene kadar gerçek kanıt fotoğraflarıyla herkese açık ortamda kullanmayın.

Görsel analizinde önce `gemini-3.6-flash`, ardından `gemini-3.5-flash-lite` denenir. Yoğunluk veya zaman aşımı durumunda backend sıradaki modele geçer. `GEMINI_VISION_MODELS` ayarlanırsa virgülle ayrılmış özel model listesi kullanılır.

---

## 🧪 Testleri Çalıştırma
```bash
python tests/test_product_analysis.py   # Barkod modülü testleri
python tests/test_chat_assistant.py      # Chat ve Yönetmen rotasyon testleri (6/6)
python tests/test_chat_image.py          # Görsel doğrulama, yönlendirme ve kalıcı kayıt testleri
```
