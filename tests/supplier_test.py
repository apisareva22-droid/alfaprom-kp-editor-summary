import importlib.util
import unittest
from pathlib import Path
from unittest.mock import patch


spec = importlib.util.spec_from_file_location("supplier", Path(__file__).resolve().parents[1] / "supplier-import/index.py")
supplier = importlib.util.module_from_spec(spec)
spec.loader.exec_module(supplier)
URL = "https://shop.example/item/oven"


class SupplierTest(unittest.TestCase):
    def test_structured_product(self):
        html = '''<script type="application/ld+json">{"@graph":[
          {"@type":"Product","name":"Oven","image":{"url":"https://img.example/media?id=2"},
           "description":"<p>Line one</p><p>Line two</p>","offers":{"@id":"#offer"},
           "additionalProperty":{"name":"Power","value":4}},
          {"@type":"Offer","@id":"#offer","price":320,"priceCurrency":"EUR"}]}</script>'''
        data = supplier.parse_generic(html, URL)
        self.assertEqual((data["price"], data["currency"]), ("320", "EUR"))
        self.assertEqual(data["images"], ["https://img.example/media?id=2"])
        self.assertEqual(data["specsText"], "Power: 4")
        self.assertEqual(data["description"], "Line one\nLine two")

    def test_visible_card_without_price(self):
        html = '''<h1>Печь</h1><section class="product-description">Описание</section>
          <div class="gallery"><img data-src="/media/oven"></div>
          <table><tr><th>Вес</th><td>10 кг</td></tr></table>
          <div class="related"><span class="price">99 ₽</span></div>'''
        data = supplier.parse_generic(html, URL)
        self.assertEqual(data["price"], "")
        self.assertEqual(data["images"], ["https://shop.example/media/oven"])
        self.assertEqual(data["specsText"], "Вес: 10 кг")

    def test_category_is_not_a_product(self):
        with self.assertRaises(ValueError):
            supplier.parse_generic("<h1>Каталог</h1><p>Все товары</p>", URL)

    def test_full_description_and_embedded_specs(self):
        html = '''<h1>Запайщик</h1><meta itemprop="description" content="Запайщик">
          <meta itemprop="price" content="100"><div itemtype="https://schema.org/ImageObject">
          <meta itemprop="description" content="Фото аппарата"></div>
          <div itemprop="description">Ручной аппарат.<br>Размер картонной коробки 670х330х300 мм.<br>
          Потребляемая мощность аппарата: 1000 Ватт, электропитание: однофазное от сети напряжением 220 В.<br>
          Вес 15 кг. Тефлоновое покрытие, размер нагревательного элемента 273 х 200 мм<br>
          Гарантийный срок на предлагаемый аппарат составляет 3 года, включая обслуживание.</div>'''
        data = supplier.parse_generic(html, URL)
        self.assertTrue(data["description"].startswith("Ручной аппарат.\n"))
        self.assertIn("включая обслуживание.", data["description"])
        self.assertEqual(data["specsText"].splitlines(), [
            "Размер картонной коробки: 670х330х300 мм", "Потребляемая мощность аппарата: 1000 Ватт",
            "Электропитание: однофазное от сети напряжением 220 В", "Вес: 15 кг",
            "Размер нагревательного элемента: 273 х 200 мм", "Гарантийный срок: 3 года"])
        table = '<table><tr><td>Масса нетто</td><td>14 кг</td></tr></table>'
        self.assertEqual(supplier.parse_generic(html + table, URL)["specsText"], "Масса нетто: 14 кг")

    def test_removes_supplier_metadata_from_text_and_characteristics(self):
        html = """<h1>Печь MX-21</h1><script type="application/ld+json">
          {"@type":"Product","name":"Печь MX-21","brand":{"name":"Hualian"},
           "manufacturer":{"name":"Example Machinery"},"model":"MX-21","sku":"SUP-998",
           "description":"Печь Hualian модели MX-21, артикул SUP-998. Корпорации «Хуалянь Машинери» можно позвонить, чтобы купить печь. Мощность 5 кВт.",
           "additionalProperty":[{"name":"Материал","value":"Сталь Example Machinery"},
           {"name":"Модель","value":"MX-21"},{"name":"Артикул","value":"SUP-998"}]}
        </script><table><tr><td>Бренд</td><td>Hualian</td></tr></table>"""
        result = supplier.parse_generic(html, URL)
        self.assertIn("MX-21", result["description"])
        self.assertIn("Мощность 5 кВт", result["description"])
        self.assertEqual(result["specsText"], "Материал: Сталь\nМодель: MX-21")
        for identifier in ("Hualian", "Хуалянь", "SUP-998", "Example Machinery"):
            self.assertNotIn(identifier, result["description"] + result["specsText"])

    def test_uses_visible_fields_and_keeps_code_used_as_model(self):
        html = """<h1>Термотоннель AB-12</h1><div class="price">2000 ₽</div>
        <div class="product__description-content"><p>Термотоннель Acme AB-12.</p>
        <p>Производитель: Другой завод</p></div>
        <table><tr><td>Производитель</td><td>Acme</td></tr>
        <tr><td>Артикул поставщика</td><td>AB-12</td></tr>
        <tr><td>Модель</td><td>AB-12</td></tr>
        <tr><td>Мощность</td><td>5 кВт</td></tr></table>"""
        result = supplier.parse_generic(html, URL)
        self.assertEqual(result["description"], "Термотоннель AB-12.")
        self.assertEqual(result["specsText"], "Модель: AB-12\nМощность: 5 кВт")

    def test_removes_store_headings_and_duplicate_spec_pairs_from_description(self):
        description = ("Описание\nХарактеристики\nС этим товаром покупают\n"
                       "Машина предназначена для упаковки.\nВ комплект входит плёнка.\n"
                       "Упаковщик IVP-260/PD - технические характеристики\n"
                       "Бренд\nМощность\n0,37 кВт\nУзнать стоимость\n"
                       "Производительность насоса: 20 л/мин")
        specs = ["Мощность: 0,37 кВт"]
        text, table = supplier.clean_import_fields(description, specs, specs, [])
        self.assertEqual(text, "Машина предназначена для упаковки.\nВ комплект входит плёнка.\n"
                               "Производительность насоса: 20 л/мин")
        self.assertEqual(table, "Мощность: 0,37 кВт")

    def test_elf_limits_import_to_selected_product_sections_and_photos(self):
        raw = ("Меню каталога\nТехнические характеристики:\nМощность, кВт0,8\n"
               "Габариты 750x650x800\nОписание: Автомат ИПКС-123М(Н) формует котлеты.\n"
               "Видео работы оборудования\nПохожее оборудование:\nДругой товар\n"
               "Мощность, кВт: 0,8\nГабариты: 750x650x800\nЧужая характеристика: 99")
        url = "https://www.elf4m.ru/info.html?ide=1595"
        photo = "https://www.elf4m.ru/images/equips/ipks-123mn.jpg"
        html = """<img src="/images/equips/ipks-123mn_mini.jpg">
        <a href="/images/equips/ipks-123mn_2.jpg">Фото</a>
        <div>Технические характеристики:</div><div>Описание:</div>
        <a href="/images/drums/baraban_123m.jpg">Барабан</a>
        <img src="/images/drawings/baraban_dimensions.png" alt="Размеры барабана">
        <div>Похожее оборудование:</div>
        <a href="/images/equips/ipks-123mpn_2.jpg">Чужое фото</a>"""
        result = supplier.clean_elf_product({"specsText": raw, "description": "Краткое",
                                             "images": [photo,photo.replace(".jpg","_mini.jpg")]}, html, url)
        self.assertEqual(result["description"], "Автомат ИПКС-123М(Н) формует котлеты.")
        self.assertEqual(result["specsText"], "Мощность, кВт: 0,8\nГабариты: 750x650x800")
        self.assertEqual(result["images"], [photo,photo.replace(".jpg","_2.jpg"),
            "https://www.elf4m.ru/images/drums/baraban_123m.jpg",
            "https://www.elf4m.ru/images/drawings/baraban_dimensions.png"])

    def test_imports_bitrix_catalog_from_cyrillic_regional_domain(self):
        from email.message import Message
        url = "https://самара.агрозавод.рф/catalog/96326/"
        html = """<div itemtype="http://schema.org/Product">
          <meta itemprop="name" content="Машина FA-655 Foodatlas">
          <link itemprop="url" href="/catalog/96326/">
          <div class="detail-text-wrap" itemprop="description">Машина FA-655 Foodatlas формирует коробки.</div>
          <div itemprop="additionalProperty"><b itemprop="name">Артикул:</b><span itemprop="value">96326</span></div>
          <div itemprop="additionalProperty"><b itemprop="name">Питание:</b><span itemprop="value">220 В</span></div>
        </div>"""
        headers = Message()
        headers["Content-Type"] = "text/html; charset=utf-8"
        with patch.object(supplier, "fetch", return_value=(html.encode(), headers, url)):
            response = supplier.handler({"httpMethod":"GET","queryStringParameters":{"url":url}}, None)
        self.assertEqual(response["statusCode"], 200)
        self.assertIn("Машина FA-655 формирует коробки.", response["body"])
        self.assertIn("Питание: 220 В", response["body"])
        self.assertNotIn("96326", response["body"])

    def test_magikon_product_microdata(self):
        html = """<div itemscope itemtype="http://schema.org/Product">
          <meta itemprop="name" content="Автомат MAGIKON-450AGDTS">
          <link itemprop="url" href="/product/9518/">
          <meta itemprop="sku" content="9518">
          <div class="content detail-text-wrap" itemprop="description">
            <p>Автомат MAGIKON-450AGDTS для упаковки. Артикул 00-00000756.</p>
          </div>
          <div itemprop="additionalProperty"><b itemprop="name">Артикул:</b>
            <span itemprop="value">00-00000756</span></div>
          <div itemprop="additionalProperty"><b itemprop="name">Напряжение:</b>
            <span itemprop="value">220 В</span></div>
          <div class="product-detail-gallery">
            <a class="detail-gallery-big__link" href="/one.jpg">Фото</a>
            <a class="detail-gallery-big__link" href="/two.jpg">Фото</a>
          </div>
          <a class="detail-gallery-big__link" href="/unrelated.jpg">Другая карточка</a>
          <meta itemprop="price" content="12345.50"><meta itemprop="priceCurrency" content="RUB">
        </div>"""
        result = supplier.parse_bitrix_product(html, "https://www.magikon.ru/product/9518/")
        self.assertIn("450AGDTS для упаковки", result["description"])
        self.assertNotIn("MAGIKON", result["description"])
        self.assertNotIn("00-00000756", result["description"])
        self.assertEqual(result["specsText"], "Напряжение: 220 В")
        self.assertEqual(result["price"], "12345.50")
        self.assertEqual(result["images"], ["https://www.magikon.ru/one.jpg", "https://www.magikon.ru/two.jpg"])

    def test_cleans_legacy_parser_output_using_page_metadata(self):
        source = """<script type="application/ld+json">
        {"@type":"Product","name":"Mixer","manufacturer":{"name":"ACME"},"sku":"SUP/11"}
        </script>"""
        legacy = {"description":"Миксер ACME (артикул SUP/11). Объём 25 л.",
                  "specsText":"Brand: ACME\nОбъём: 25 л", "productName":"Mixer",
                  "images":["https://shop.example/one.jpg"]}
        result = supplier.parse_generic(source, URL, legacy)
        self.assertEqual(result["description"], "Миксер. Объём 25 л.")
        self.assertEqual(result["specsText"], "Объём: 25 л")
        self.assertEqual(len(result["images"]), 1)

    def test_product_description_content_overrides_short_metadata(self):
        html = """<h1>Термотоннель</h1>
        <script type="application/ld+json">
        {"@type":"Product","name":"Термотоннель","description":"Купить термотоннель"}
        </script>
        <div class="product__description">
          <h3 class="product__description-title">Описание товара</h3>
          <div class="product__description-content">
            <p>Тоннель предназначен для усадки плёнки.</p>
            <p>Скорость конвейера регулируется.</p>
          </div>
        </div>"""
        self.assertEqual(supplier.parse_generic(html, URL)["description"],
                         "Тоннель предназначен для усадки плёнки.\nСкорость конвейера регулируется.")

    def test_single_structured_photo_excludes_unrelated_gallery(self):
        html = '''<h1>Oven</h1><script type="application/ld+json">
          {"@type":"Product","name":"Oven","image":"/oven.jpg"}
          </script><div class="gallery"><img src="/oven.jpg"><img src="/oven-side.jpg"></div>
          <div class="gallery"><img src="/other.jpg"></div>
          <div class="similar-products"><div class="gallery"><img src="/similar.jpg"></div></div>'''
        data = supplier.parse_generic(html, URL)
        self.assertEqual(data["images"], ["https://shop.example/oven.jpg", "https://shop.example/oven-side.jpg"])

    def test_ambiguous_galleries_do_not_mix(self):
        html = '''<h1>Oven</h1><script type="application/ld+json">
          {"@type":"Product","name":"Oven","image":"/oven.jpg"}
          </script><div class="gallery"><img src="/unrelated.jpg"></div>
          <div class="gallery"><img src="/another.jpg"></div>'''
        self.assertEqual(supplier.parse_generic(html, URL)["images"], ["https://shop.example/oven.jpg"])

    def test_private_destination_rejected_before_connect(self):
        with patch("socket.getaddrinfo", return_value=[(None, None, None, None, ("127.0.0.1", 443))]), \
                patch("socket.create_connection") as connect, self.assertRaises(ValueError):
            supplier.fetch(URL, 1000)
        connect.assert_not_called()


if __name__ == "__main__":
    unittest.main()
