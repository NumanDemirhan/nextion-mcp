# nextion-mcp

[![CI](https://github.com/NumanDemirhan/nextion-mcp/actions/workflows/ci.yml/badge.svg)](https://github.com/NumanDemirhan/nextion-mcp/actions/workflows/ci.yml)
[![Sürüm](https://img.shields.io/github/v/release/NumanDemirhan/nextion-mcp)](https://github.com/NumanDemirhan/nextion-mcp/releases)
[![PyPI](https://img.shields.io/pypi/v/nextion-mcp)](https://pypi.org/project/nextion-mcp/)
[![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-blue.svg)](pyproject.toml)
[![Lisans: MIT](https://img.shields.io/badge/license-MIT-green.svg)](LICENSE)

[English](README.md) | **Türkçe**

Aşağıdaki üç yeteneği tek bir **stdio** MCP sunucusunda birleştiren proje:

1. **Nextion Editor Arayüz Otomasyonu (Windows)** — Nextion Editor'ü başlatma/bağlanma, sayfa ve bileşen yönetme, özellik düzenleme (otomatik `#RRGGBB` → RGB565 dönüşümüyle), event kodu doğrulama ve yazma, resim içe aktarma, derleme, derleme hatalarını ayrıştırma, Debug simülatörünü açma ve doğrudan MCP görseli olarak `PrintWindow` ekran görüntüsü döndürme.
2. **Görsel Üretim ve Script Doğrulama Hattı (Çoklu Platform)** — Mevcut görselleri boyutlandırma/dönüştürme, API anahtarı gerektirmeden Pillow ile arka plan/buton/kart/`button_pair` üretme, isteğe bağlı BYOK Gemini veya OpenAI API anahtarıyla özel görsel üretme ve Nextion event scriptlerini statik olarak doğrulama.
3. **Canlı Seri Port (COM) Kontrolü (Çoklu Platform)** — COM port keşfi, `connect`/`comok` ile otomatik baud tespiti, canlı bileşen okuma/yazma, sayfa değiştirme/okuma ve asenkron dokunma/sistem olaylarını tamponlama ve bekleme.

> **Neden hibrit arayüz otomasyonu?** Nextion Editor (`Nextion Editor.exe`), resmî CLI veya eklenti API'si sunmayan kapalı kaynaklı bir Windows Forms (DotNetBar) uygulamasıdır ve `.HMI` dosyaları özel dahili checksum'lar içerir. `nextion-mcp`; MSAA (`oleacc.dll`), Win32 pencere mesajları, pano tabanlı kod yazımı, `PrintWindow` görsel geri bildirimi ve görsel üretim hattını tek çatıda birleştirir.

---

## Gereksinimler

- **Python** 3.10+
- **[`uv`](https://docs.astral.sh/uv/)**
- `nextion_editor_*` araçları için **Windows** ve **Nextion Editor** (`v1.68.2` üzerinde kalibre edildi)
  *(Görsel üretimi, script doğrulama, RGB565 çevrimi ve canlı seri port kontrolü tüm platformlarda çalışır.)*

## Kurulum

[PyPI](https://pypi.org/project/nextion-mcp/) üzerinden [`uvx`](https://docs.astral.sh/uv/) ile doğrudan çalıştırabilirsiniz (önerilen):

```bash
uvx nextion-mcp
```

Veya `pip` ile kurabilirsiniz:

```bash
pip install nextion-mcp
```

Kaynaktan kurulum:

```bash
git clone https://github.com/NumanDemirhan/nextion-mcp.git
cd nextion-mcp
uv sync
```

## Ortam Değişkenleri (İsteğe Bağlı)

`.env.example` dosyasını `.env` olarak kopyalayıp düzenleyebilir (`.env` dosyasını asla GitHub'a yüklemeyin) veya MCP istemci ayarlarınızda ortam değişkeni olarak tanımlayabilirsiniz:

| Değişken | Açıklama |
| --- | --- |
| `NEXTION_EDITOR_PATH` | `Nextion Editor.exe` tam yolu (boş bırakılırsa standart `Program Files` yolları aranır). |
| `NEXTION_ASSET_DIR` | Üretilen/hazırlanan görsellerin varsayılan kayıt klasörü (boşsa geçici klasör kullanılır). |
| `GEMINI_API_KEY` | `nextion_asset_generate_ai_image` için isteğe bağlı BYOK Gemini (Imagen) anahtarı. |
| `NEXTION_GEMINI_IMAGE_MODEL` | İsteğe bağlı Gemini görsel modeli (varsayılan: `imagen-3.0-generate-002`). |
| `OPENAI_API_KEY` | `nextion_asset_generate_ai_image` için isteğe bağlı BYOK OpenAI anahtarı. |
| `NEXTION_OPENAI_IMAGE_MODEL` | İsteğe bağlı OpenAI görsel modeli (varsayılan: `gpt-image-1`). |

Herhangi bir AI API anahtarı tanımlı değilse ücretsiz yerel `nextion_asset_generate_ui` aracını kullanabilirsiniz.

## MCP İstemci Yapılandırması

PyPI üzerinden `uvx` ile (klonlama gerektirmez). Yerel kaynak klonu için `"command": "uv"` ve `"args": ["--directory", "C:/path/to/nextion-mcp", "run", "nextion-mcp"]` kullanabilirsiniz.

### Antigravity (`~/.gemini/config/mcp_config.json`)

```json
{
  "mcpServers": {
    "nextion": {
      "command": "uvx",
      "args": ["nextion-mcp"]
    }
  }
}
```

### Claude Desktop (`claude_desktop_config.json`)

```json
{
  "mcpServers": {
    "nextion": {
      "command": "uvx",
      "args": ["nextion-mcp"]
    }
  }
}
```

### Cursor (`.cursor/mcp.json`)

```json
{
  "mcpServers": {
    "nextion": {
      "command": "uvx",
      "args": ["nextion-mcp"]
    }
  }
}
```

---

## Araç Referansı (42 Araç)

### Nextion Editor Otomasyonu (25 Araç — Windows)

| Araç | Açıklama |
| --- | --- |
| `nextion_editor_launch` | Nextion Editor'ü başlatır (isteğe bağlı `.HMI` açarak) ve bağlanır. |
| `nextion_editor_attach` | Açık olan Nextion Editor penceresine bağlanır. |
| `nextion_editor_state` | Bağlantı durumunu, pencere başlığını ve tespit edilen panel konumlarını döndürür. |
| `nextion_editor_inspect_ui` | Tüm panellerin veya belirli bir panelin MSAA öğelerini döker (tanılama / kalibrasyon). |
| `nextion_editor_open_project` | Mevcut bir `.HMI` projesini açar. |
| `nextion_editor_new_project` | Yeni Dosya ve Cihaz Ayarı diyalogları üzerinden yeni `.HMI` projesi oluşturur. |
| `nextion_editor_save_project` | Açık projeyi kaydeder. |
| `nextion_editor_compile` | Projeyi derler ve `Output` panelindeki hata/uyarıları ayrıştırır. |
| `nextion_editor_read_output` | `Output` panelindeki ham metni (`RichEdit20W`) okur. |
| `nextion_editor_open_simulator` | Dahili Debug simülatörünü başlatır. |
| `nextion_editor_screenshot` | `PrintWindow` ile pencere veya panel görüntüsü alır (JSON + PNG görsel döndürür). |
| `nextion_editor_list_components` | `Attribute` açılır listesindeki bileşenleri listeler. |
| `nextion_editor_select_component` | Bileşeni tam ad veya ön ek ile seçer. |
| `nextion_editor_add_component` | `Toolbox`'tan bileşen ekler (`text`, `button`, `number`, `picture`, `slider` vb.). |
| `nextion_editor_delete_component` | Belirtilen veya seçili bileşeni siler. |
| `nextion_editor_add_page` | `Page` araç çubuğundan yeni sayfa ekler. |
| `nextion_editor_delete_page` | Seçili sayfayı siler. |
| `nextion_editor_select_page` | Sıfır tabanlı satır indeksine göre sayfa seçer. |
| `nextion_editor_get_attributes` | `Attribute/DataGridView` içindeki açık özellik satırlarını okur. |
| `nextion_editor_set_attributes` | Özellikleri günceller (renk alanlarında `#RRGGBB` otomatik RGB565'e çevrilir). |
| `nextion_editor_set_event_code` | Event scriptini statik doğrulayıp seçili Event sekmesine yapıştırır. |
| `nextion_editor_get_event_code` | Seçili Event sekmesindeki kodu pano üzerinden okur. |
| `nextion_editor_import_picture` | PNG, BMP veya JPEG görseli `Picture` kütüphanesine ekler ve tahmini Picture ID döndürür. |
| `nextion_editor_click_at` | Yedek olarak Nextion Editor içinde koordinata tıklar / çift tıklar. |
| `nextion_editor_send_keys` | Yedek olarak kısayol (`ctrl+s`, `enter` vb.) veya Unicode metin gönderir. |

### Görsel ve Script Araçları (5 Araç — Çoklu Platform)

| Araç | Açıklama |
| --- | --- |
| `nextion_rgb565` | `#RRGGBB` ↔ 16-bit Nextion RGB565 tam sayı dönüşümü yapar. |
| `nextion_validate_script` | Event scriptlerini kapanmamış tırnak/parantez, hatalı kaçış, noktalı virgül ve ondalık sayı gibi hatalara karşı denetler. |
| `nextion_asset_prepare_image` | Görselleri hedef çözünürlüğe (`cover`/`contain`/`stretch`) uyarlar ve PNG/BMP/JPEG formatına çevirir. |
| `nextion_asset_generate_ui` | Pillow ile yerelde `background`, `button`, `button_pair`, `card`, `header` görselleri üretir. |
| `nextion_asset_generate_ai_image` | BYOK Gemini veya OpenAI API anahtarıyla özel görsel üretip hedef boyuta kırpar. |

### Canlı Seri Port Kontrolü (12 Araç — Çoklu Platform)

| Araç | Açıklama |
| --- | --- |
| `nextion_list_ports` | Kullanılabilir seri (COM) portları listeler. |
| `nextion_detect_baud` | `connect` / `comok` el sıkışması ile baud hızını otomatik tespit eder. |
| `nextion_connect` | Porta bağlanır (`baudrate` verilmezse otomatik tespit yapar). |
| `nextion_disconnect` | Aktif seri bağlantıyı kapatır ve arka plan okuyucuyu durdurur. |
| `nextion_status` | Bağlantı durumu, cihaz bilgisi ve kuyruktaki olay sayısını döndürür. |
| `nextion_send_command` | Ham Nextion komutu gönderir. |
| `nextion_set_component` | Canlı ekranda bileşen özelliği yazar (ör. `t0.txt="Hazır"`). |
| `nextion_get_value` | `get` komutuyla metin veya 32-bit tam sayı okur. |
| `nextion_set_page` | Aktif sayfayı değiştirir (`page`). |
| `nextion_get_page` | Aktif sayfa ID'sini okur (`sendme`). |
| `nextion_read_events` | Tampondaki asenkron olayları (dokunma, koordinat, uyku/uyanma, ham) okur. |
| `nextion_wait_for_event` | İsteğe bağlı tür/sayfa/bileşen filtreleriyle olay bekler. |

---

## Notlar ve Sorun Giderme

- **Özel çizimli kontroller ve sürüm farkları**: Nextion Editor `1.68.2` DevComponents DotNetBar kullanır. Araç çubukları, sekmeler, diyaloglar, `Output` (`RichEdit20W`), `Attribute` açılır listesi (`ComboBox`) ve `PrintWindow` görüntüleri doğrudan erişilebilir; `Toolbox`, `Page`, `Attribute/DataGridView` ve `Event` kodu gibi özel çizimli alanlar sürüm ve DPI ölçeğine göre değişebilir. Gerekirse `nextion_editor_screenshot` + `nextion_editor_click_at`/`nextion_editor_send_keys` yedek yollarını kullanabilirsiniz (veya `src/nextion_mcp/editor/controller.py` içinde özel bir `EditorProfile` tanımlayabilirsiniz).
- **Seri `bkcmd` modu**: Varsayılan `bkcmd=2` yalnızca hataları bildirir. Her komutta açık `0x01` onayı için `bkcmd=3` gönderebilirsiniz.
- **Türkçe karakter kodlaması**: Varsayılan `utf-8`'dir; fontunuza göre `encoding="cp1254"` kullanabilirsiniz.
- **Güvenlik**: Toplu düzenleme öncesi `.HMI` dosyalarınızın yedeğini alın, sunucuyu yalnızca güvendiğiniz yapay zekâ istemcileriyle çalıştırın (editör araçları yerel masaüstü arayüzü ve panoyu kullanır) ve `.env` dosyasını asla paylaşmayın.

## Geliştirme ve Test

```bash
uv run ruff check src tests
uv run pytest --cov=nextion_mcp --cov-report=term-missing
```

## Marka ve Bağımsızlık Bildirimi

`nextion-mcp` bağımsız ve resmî olmayan bir açık kaynak projedir; ITEAD Studio veya Nextion ile herhangi bir bağlantısı yoktur ve bunlar tarafından desteklenmez. "Nextion" ve diğer tüm ürün adları/markalar ilgili sahiplerinin mülkiyetindedir.

## Lisans

[MIT](LICENSE)
