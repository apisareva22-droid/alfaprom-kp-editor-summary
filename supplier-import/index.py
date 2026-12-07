"""Yandex Cloud Functions entry point: index.handler."""
import base64
import http.client
import ipaddress
import json
import re
import socket
import ssl
import time
from html import unescape
from html.parser import HTMLParser
from urllib.parse import quote, unquote, urljoin, urlsplit

ORIGIN = "https://apisareva22-droid.github.io"
PHOTO_PATH = re.compile(r"\.(?:jpeg|jpg|png|webp)$", re.I)


def supplier_url(url):
    if not isinstance(url, str) or len(url) > 8192 or re.search(r"[\\\x00-\x1f\x7f]", url):
        raise ValueError("Некорректная ссылка поставщика.")
    parts = urlsplit(url)
    if (parts.scheme not in {"http", "https"} or parts.username is not None
            or not parts.hostname or "." not in parts.hostname or
            parts.port not in {None, 443 if parts.scheme == "https" else 80}):
        raise ValueError("Укажите публичную ссылку HTTP или HTTPS на страницу товара.")
    return url


def fetch(url, limit):
    deadline = time.monotonic() + 11
    for _ in range(5):
        parts = urlsplit(supplier_url(url))
        host = parts.hostname.encode("idna").decode("ascii")
        port = parts.port or (443 if parts.scheme == "https" else 80)
        records = socket.getaddrinfo(host, port, socket.AF_INET, socket.SOCK_STREAM)
        addresses = [ipaddress.ip_address(record[4][0]) for record in records]
        if not addresses or any(not ip.is_global or ip.is_multicast for ip in addresses):
            raise ValueError("Доступны только публичные сайты поставщиков.")
        # Connect to the checked address, retaining the DNS name for TLS and the Host header.
        timeout = min(6, deadline - time.monotonic())
        if timeout <= 0:
            raise TimeoutError()
        conn = http.client.HTTPConnection(host, port, timeout=timeout)
        try:
            conn.sock = socket.create_connection((str(addresses[0]), port), timeout)
            if parts.scheme == "https":
                conn.sock = ssl.create_default_context().wrap_socket(conn.sock, server_hostname=host)
            target = quote(parts.path or "/", safe="/%:@!$&'()*+,;=-._~")
            if parts.query:
                target += "?" + quote(parts.query, safe="/?%:@!$&'()*+,;=-._~")
            conn.request("GET", target, headers={"Host": host, "User-Agent": "Alfaprom-KP-Importer/2.0",
                                                  "Accept-Encoding": "identity"})
            response = conn.getresponse()
            if response.status in {301, 302, 303, 307, 308} and response.getheader("Location"):
                url = urljoin(url, response.getheader("Location"))
                continue
            if response.status != 200:
                raise ValueError(f"Сайт поставщика ответил HTTP {response.status}. Проверьте доступность карточки.")
            content = response.read(limit + 1)
            if len(content) > limit:
                raise ValueError("Файл поставщика превышает допустимый размер.")
            return content, response.headers, url
        finally:
            conn.close()
    raise ValueError("Слишком много перенаправлений на сайте поставщика.")


class ProductPage(HTMLParser):
    def __init__(self, url):
        super().__init__()
        self.url = url
        self.section = ""
        self.ignore = ""
        self.heading = None
        self.name = ""
        self.parts = {key: [] for key in ("offer", "description", "specsText")}
        self.images = []
        self.image_names = set()
        self.buffer = []

    def flush(self):
        value = " ".join("".join(self.buffer).split())
        self.buffer.clear()
        if value and self.section in self.parts:
            self.parts[self.section].append(value)

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag in {"script", "style", "noscript"}:
            self.ignore = tag
        if self.ignore:
            return
        if tag in {"h1", "h2", "h3"}:
            self.flush()
            self.heading = []
        if tag in {"div", "p", "tr", "td", "th", "li", "br", "dt", "dd", "h4"}:
            self.flush()
        if self.section == "offer" and tag in {"a", "img"}:
            candidates = [attrs.get(k) for k in ("href", "data-large", "data-src", "src")]
            for raw in filter(None, candidates):
                try:
                    image_url = supplier_url(urljoin(self.url, raw))
                    path = urlsplit(image_url).path
                    if "/iblock/" not in path or not PHOTO_PATH.search(path):
                        continue
                except ValueError:
                    continue
                # The gallery repeats each original as WebP and as a thumbnail.
                filename = urlsplit(image_url).path.rsplit("/", 1)[-1].removesuffix(".webp")
                if filename not in self.image_names:
                    self.image_names.add(filename)
                    self.images.append(image_url)
                break

    def handle_data(self, value):
        if self.ignore:
            return
        (self.heading if self.heading is not None else self.buffer).append(value)

    def handle_endtag(self, tag):
        if self.ignore:
            if tag == self.ignore:
                self.ignore = ""
            return
        if tag in {"h1", "h2", "h3"} and self.heading is not None:
            heading = " ".join("".join(self.heading).split())
            self.heading = None
            if tag == "h1":
                self.name, self.section = heading, "offer"
            elif self.name and heading != self.name:
                self.section = {"описание товара": "description",
                                "характеристики товара": "specsText"}.get(heading.lower(), "")
        if tag in {"div", "p", "tr", "td", "th", "li", "dt", "dd", "h4"}:
            self.flush()

    def result(self):
        self.flush()
        if not self.name or not any(self.parts[k] for k in ("description", "specsText")):
            raise ValueError("По ссылке не удалось распознать карточку оборудования.")
        price = re.search(r"Стоимость\s+([\d][\d\s]*(?:[,.]\d{1,2})?)\s*₽",
                          " ".join(self.parts["offer"]), re.I)
        specs = self.parts["specsText"]
        return dict(productName=self.name, description="\n".join(
            x for x in self.parts["description"] if x != "Показать полностью"),
            specsText="\n".join(f"{k}: {v}" for k, v in zip(specs[::2], specs[1::2])),
            price=re.sub(r"\s+", "", price[1]).replace(",", ".") if price else "",
            currency="RUB", images=self.images[:24])


class Element:
    __slots__ = ("tag", "attrs", "children")

    def __init__(self, tag, attrs):
        self.tag = tag
        self.attrs = dict(attrs)
        self.children = []

    def text(self):
        if self.tag in {"script", "style", "noscript", "svg"}:
            return ""
        if self.tag == "br":
            return "\n"
        chunks = [c if isinstance(c, str) else c.text() for c in self.children]
        result = "".join(chunks)
        return result + "\n" if self.tag in {"div", "p", "li", "tr", "dd"} else result


class GenericPage(HTMLParser):
    void = set("area base br col embed hr img input link meta param source track wbr".split())

    def __init__(self):
        super().__init__()
        self.stack = [Element("root", [])]
        self.nodes = []

    def handle_starttag(self, tag, attrs):
        if len(self.nodes) > 80000 or len(self.stack) > 250:
            raise ValueError("Страница поставщика слишком сложна для импорта.")
        if tag in {"li", "p", "tr", "td", "th", "dt", "dd"} and tag == self.stack[-1].tag:
            self.stack.pop()
        node = Element(tag, attrs)
        self.stack[-1].children.append(node)
        self.nodes.append(node)
        if tag not in self.void:
            self.stack.append(node)

    def handle_endtag(self, tag):
        for i in range(len(self.stack) - 1, 0, -1):
            if self.stack[i].tag == tag:
                del self.stack[i:]
                break

    def handle_data(self, data):
        self.stack[-1].children.append(data)


def clean(value):
    if not isinstance(value, (str, float, int)):
        return ""
    lines = (" ".join(line.split()) for line in str(value).splitlines())
    return "\n".join(filter(None, lines)).strip()


def plain_description(value):
    value = clean(value)
    if re.search(r"<[a-zA-Z][^>]*>", value):
        fragment = GenericPage()
        fragment.feed(value)
        return clean(fragment.stack[0].text())
    return unescape(value)


def items(value):
    return value if isinstance(value, list) else [value] if value is not None else []


def specs_from_description(description):
    """Recognize explicit measurements when a supplier publishes specs as prose."""
    number = r"\d+(?:[.,]\d+)?"
    measure = rf"(?:от\s+|до\s+)?{number}(?:\s*(?:[–—-]|до)\s*{number})?"
    dimensions = rf"{number}(?:\s*[хx×]\s*{number}){{1,2}}"
    patterns = [
        (r"размер(?:ы)? (?:картонной коробки|упаковки|нагревательного элемента)",
         dimensions + r"\s*(?:мм|см|м)"),
        (r"(?:потребляемая |номинальная )?мощность(?: аппарата)?",
         measure + r"\s*(?:кВт|Вт|киловатт(?:а|ов)?|ватт(?:а|ов)?)"),
        (r"электропитание", r"(?:однофазное|тр[её]хфазное)(?: от сети)?(?: напряжением)?\s*" + measure + r"\s*В"),
        (r"напряжение(?: питания)?", measure + r"\s*(?:В|вольт(?:а|ов)?)"),
        (r"(?:вес|масса)(?: аппарата| нетто| брутто)?", measure + r"\s*(?:кг|г|т)"),
        (r"гарантийный срок", measure + r"\s*(?:лет|года?|месяц(?:а|ев)?)"),
    ]
    found = []
    for label, value in patterns:
        verb = r"(?:\s+на [\w -]{1,50}?)?\s+составляет\s+" if label == "гарантийный срок" else r"\s+составляет\s+"
        pattern = rf"(?<!\w)({label})(?:{verb}|\s*[:–—-]?\s*)({value})(?!\w)(?=\s*(?:$|[.,;\n]))"
        for match in re.finditer(pattern, description, re.I):
            key, raw = match.groups()
            found.append((match.start(), key[0].upper() + key[1:] + ": " + raw))
    return [row for _, row in sorted(found)]


IMPORT_ID_FIELDS = {
    "brand": "brand", "бренд": "brand", "марка": "brand", "торговая марка": "brand",
    "товарный знак": "brand", "brand name": "brand", "trademark": "brand",
    "manufacturer": "brand", "производитель": "brand", "изготовитель": "brand",
    "завод изготовитель": "brand", "название производителя": "brand", "поставщик": "brand",
    "supplier": "brand", "vendor": "brand",
    "sku": "sku", "артикул": "sku", "артикул поставщика": "sku", "код товара": "sku",
    "код поставщика": "sku", "каталожный номер": "sku", "product code": "sku", "item code": "sku",
    "supplier sku": "sku", "supplier code": "sku", "item number": "sku",
    "model": "model", "модель": "model", "модель оборудования": "model", "модель товара": "model",
}
IMPORT_FIELD_LINE = re.compile(r"^\s*([^:\n]{1,60}?)\s*(?::|[–—]|\s-\s)\s*(.+)$")
IMPORT_BRAND_ALIASES = (
    ("Hualian", "Hualian Machinery", "Хуалянь", "Хуалянь Машинери", "Хуалянь Машинэри"),
)


def import_field_kind(label):
    label = re.sub(r"[\s_()/-]+", " ", label.casefold()).strip()
    return IMPORT_ID_FIELDS.get(label)


IMPORT_STORE_HEADINGS = re.compile(
    r"(?:описание(?: товара)?|(?:технические |основные )?характеристики(?: товара)?|"
    r"с (?:этим|данным) товаром (?:покупают|часто покупают|смотрят)|"
    r"похожие товары|сопутствующие товары|рекомендуемые товары|вам также может понравиться|"
    r"вы недавно смотрели|отзывы(?: о товаре)?(?: \(\d+\))?|доставка и оплата|"
    r"узнать стоимость|уточнить цену|запросить цену|добавить в корзину|купить в один клик|"
    r"frequently bought together|related products|you may also like|recently viewed|"
    r"add to cart|request a quote)", re.I,
)


def clean_store_description(description, specs):
    def normalized(line):
        return clean(line).casefold().strip(" \t:!?.–—")

    spec_pairs = {}
    for line in specs:
        field = IMPORT_FIELD_LINE.match(line)
        if field:
            spec_pairs.setdefault(normalized(field[1]), set()).add(normalized(field[2]))

    lines = description.splitlines()
    kept = []
    skip_value = False
    for index, line in enumerate(lines):
        if skip_value:
            skip_value = False
            continue
        label = normalized(line)
        if IMPORT_STORE_HEADINGS.fullmatch(label):
            continue
        if import_field_kind(label) in {"brand", "sku"}:
            continue
        if index + 1 < len(lines) and normalized(lines[index + 1]) in spec_pairs.get(label, ()):
            skip_value = True
            continue
        if spec_pairs and re.search(r"\s[-–—]\s+технические характеристики$", label):
            continue
        kept.append(line)
    return "\n".join(kept)


def clean_import_fields(description, specs, source_fields, metadata):
    """Strip known supplier identifiers while preserving model and technical text."""
    values = {key: set() for key in ("brand", "sku", "model")}
    for kind, value in metadata:
        value = clean(value).strip(" «»\"“”")
        if value and value not in {"-", "—"}:
            values[kind].add(value)
    for line in [*source_fields, *description.splitlines()]:
        field = IMPORT_FIELD_LINE.match(line)
        if field and (kind := import_field_kind(field[1])):
            value = field[2].strip(" «»\"“”")
            if value and value not in {"-", "—"}:
                values[kind].add(value)
    if re.search(r"\b(?:модель|model)\s*[:№]?\s*[\w-]*\d", description, re.I):
        for sku in values["sku"]:
            if re.search(r"\b(?:модель|model)\s*[:№]?\s*" + re.escape(sku) + r"(?![\w-])", description, re.I):
                values["model"].add(sku)

    brands = values["brand"]
    for aliases in IMPORT_BRAND_ALIASES:
        if {brand.casefold() for brand in brands}.intersection(alias.casefold() for alias in aliases):
            brands.update(aliases)
    models = {value.casefold() for value in values["model"]}
    identifiers = {value for value in brands | values["sku"] if value.casefold() not in models}
    pattern = (re.compile(r"(?<![\w-])(?:"
                          + "|".join(re.escape(value) for value in sorted(identifiers, key=lambda x: (-len(x), x)))
                          + r")(?![\w-])", re.I) if identifiers else None)

    def scrub(line):
        field = IMPORT_FIELD_LINE.match(line)
        kind = import_field_kind(field[1]) if field else None
        if kind in {"brand", "sku"}:
            return ""
        if not pattern or not pattern.search(line):
            return line
        if kind == "model":
            label, value = field.groups()
            if value.casefold() in models:
                return line
        cleaned = []
        for sentence in re.split(r"(?<=[.!?])\s+(?=[A-ZА-ЯЁ«])", line):
            if pattern.search(sentence) and re.search(
                r"\b(?:корпораци\w*|официальн\w* представител\w*|торгов\w* марк\w*|"
                r"бренд\w*|отдел\w* продаж|official distributor|official representative)\b",
                sentence, re.I,
            ) and not field:
                # Promotional sentences are removed, while technical mentions are stripped in place.
                if re.search(r"низк\w* цен\w*|купить|приобрести|представител|representative|distributor|над[её]жн\w* оборудован", sentence, re.I):
                    continue
            sentence = re.sub(r"\b(?:артикул(?:\s+поставщика)?|sku|код товара)\s*[:№]?\s*"
                              + pattern.pattern, "", sentence, flags=re.I)
            sentence = pattern.sub("", sentence)
            sentence = re.sub(r"\s*[«(][\s]*[»)]", "", sentence)
            sentence = re.sub(r"\s{2,}", " ", sentence)
            sentence = re.sub(r"\s+([,.;!?])", r"\1", sentence).strip(" \t,;:–—")
            if any(char.isalnum() for char in sentence):
                cleaned.append(sentence)
        return " ".join(cleaned)

    cleaned_specs = list(dict.fromkeys(filter(None, map(scrub, specs))))
    description = clean_store_description("\n".join(filter(None, map(scrub, description.splitlines()))), cleaned_specs)
    return description, "\n".join(cleaned_specs)


def parse_generic(source, url, legacy=None):
    page = GenericPage()
    page.feed(source)
    page.close()
    meta, props, products, graph = {}, {}, [], {}
    headings, descriptions, images, rows, visible_prices = [], [], [], [], []
    visible_descriptions = []
    product_description_content = []
    gallery = False
    # Keep the selected product gallery separate from other page imagery.
    gallery_groups = {}

    def walk(node, in_gallery=False, in_image=False, gallery_root=None):
        nonlocal gallery
        a, tag = node.attrs, node.tag
        in_image = in_image or str(a.get("itemtype", "")).rstrip("/").endswith("/ImageObject")
        label = (str(a.get("id", "")) + " " + str(a.get("class", ""))).lower()
        if tag in {"nav", "footer", "aside", "style", "noscript", "svg", "template"} or re.search(
                r"recommend|related|upsell|cross[-_ ]?sell|also[-_ ]?bought|viewed[-_ ]?products|similar|analogs?|accessor|carousel[-_ ]?products|product[-_ ]?(?:list|grid|slider|card)|soput|pohozh|похож|сопутств|banner|logo", label):
            return
        if tag == "script":
            if str(a.get("type", "")).split(";")[0].strip().lower() == "application/ld+json":
                try:
                    queue = items(json.loads("".join(node.children).strip().lstrip("\ufeff")))
                    while queue:
                        obj = queue.pop(0)
                        if not isinstance(obj, dict):
                            continue
                        if isinstance(obj.get("@id"), str):
                            graph[obj["@id"]] = obj
                        if any(str(t).rsplit("/", 1)[-1] == "Product" for t in items(obj.get("@type"))):
                            products.append(obj)
                        queue.extend(items(obj.get("@graph")) + items(obj.get("mainEntity")))
                except (ValueError, RecursionError):
                    pass
            return
        if tag == "meta":
            key = a.get("property") or a.get("name")
            if key and a.get("content"):
                meta.setdefault(key.lower(), a["content"])
        if tag == "h1":
            headings.append(clean(node.text()))
        if tag in {"span", "div", "strong", "b", "p"} and "price" in label and not re.search(
                r"old|previous|cross|installment|credit|monthly|wholesale", label):
            if not any(isinstance(c, Element) and c.tag in {"del", "s", "div"} for c in node.children):
                price_text = clean(node.text())
                match = re.fullmatch(r"(?:Цена\s*:?\s*)?(\d[\d\s]*(?:[.,]\d{1,2})?)\s*(₽|руб\.?|RUB|USD|EUR|€)", price_text, re.I)
                if match:
                    visible_prices.append((match[1], match[2].upper()))
        for prop in (a.get("itemprop") or "").split():
            if prop in {"image", "price", "priceCurrency", "description", "brand", "manufacturer", "sku", "model"}:
                if prop == "description" and in_image:
                    continue
                val = a.get("content") or a.get("href") or a.get("data-src") or a.get("src") or clean(node.text())
                if val:
                    props.setdefault(prop, []).append(val)
                    if prop == "description" and tag not in {"meta", "link"}:
                        visible_descriptions.append(val)
        if tag in {"div", "section", "article", "p"} and "product__description-content" in label.split():
            product_description_content.append(clean(node.text()))
        elif tag in {"div", "section", "article", "p"} and re.search(
                r"(?:product|item|detail|tab)[\w-]*(?:descr|opisanie)|(?:^|\s)(?:description|opisanie)(?:\s|$)", label):
            descriptions.append(clean(node.text()))
        if tag == "tr":
            cells = [clean(c.text()) for c in node.children if isinstance(c, Element) and c.tag in {"td", "th"}]
            if len(cells) == 2 and all(cells):
                rows.append(": ".join(cells))
        if tag == "dl":
            key = ""
            for c in node.children:
                if isinstance(c, Element) and c.tag == "dt":
                    key = clean(c.text())
                elif isinstance(c, Element) and c.tag == "dd" and key:
                    rows.append(key + ": " + clean(c.text()))
                    key = ""
        if not in_gallery and re.search(r"gallery|product[\w-]*(?:photo|image)|detail[\w-]*picture", label):
            gallery_root = id(node)
            in_gallery = True
        if in_gallery and tag in {"a", "img"}:
            raw = a.get("data-zoom-image") or a.get("data-large") or a.get("data-src") or a.get("src")
            if tag == "a" and PHOTO_PATH.search((a.get("href") or "").split("?")[0]):
                raw = a["href"]
            if raw:
                gallery = True
                images.append(raw)
                gallery_groups.setdefault(gallery_root, []).append(raw)
        for c in node.children:
            if isinstance(c, Element):
                walk(c, in_gallery, in_image, gallery_root)

    walk(page.stack[0])
    h1 = next(filter(None, headings), "")
    product = next((p for p in products if clean(p.get("name")).casefold() == h1.casefold()), None)
    if product is None:
        product = products[0] if len(products) == 1 else {}
    if len(products) > 1 and not product and legacy is None:
        raise ValueError("На странице несколько товаров. Вставьте ссылку на конкретное оборудование.")
    def first(prop):
        return next(iter(props.get(prop, [])), "")

    def resolve(obj):
        return graph.get(obj.get("@id"), obj) if isinstance(obj, dict) and len(obj) == 1 else obj

    def market(obj):
        if not isinstance(obj, dict):
            return "", ""
        return clean(obj.get("price")), clean(obj.get("priceCurrency"))

    amount, currency = "", ""
    offers = [resolve(o) for o in items(product.get("offers"))]
    if len(offers) == 1 and isinstance(offers[0], dict):
        amount, currency = market(offers[0])
        if not amount:
            amount, currency = market(resolve(offers[0].get("priceSpecification")))
    amount = amount or first("price") or meta.get("product:price:amount", "") or meta.get("og:price:amount", "")
    currency = currency or first("priceCurrency") or meta.get("product:price:currency", "") or meta.get("og:price:currency", "")
    if not amount and len(set(visible_prices)) == 1:
        amount, currency = visible_prices[0]
        currency = {"₽": "RUB", "РУБ": "RUB", "РУБ.": "RUB", "€": "EUR"}.get(currency, currency)
    name = clean(product.get("name") or h1 or meta.get("og:title"))
    candidates = [*product_description_content, *visible_descriptions, product.get("description"), *descriptions,
                  *props.get("description", []), meta.get("og:description"), meta.get("description")]
    description = next((value for value in map(plain_description, candidates)
                        if value and value.casefold() != name.casefold()), "")
    if legacy is None and (not name or not (product or amount or meta.get("og:type", "").startswith("product") or
                        (h1 and (rows or gallery) and (description or images)))):
        raise ValueError("Не удалось распознать карточку. Проверьте, что ссылка ведёт на открытый товар.")
    specs = []
    for entry in items(product.get("additionalProperty")):
        entry = resolve(entry)
        if isinstance(entry, dict) and clean(entry.get("name")) and clean(entry.get("value")):
            specs.append(clean(entry["name"]) + ": " + clean(entry["value"]))
    metadata = []
    for key, kind in (("brand", "brand"), ("manufacturer", "brand"), ("sku", "sku"), ("model", "model")):
        for entry in items(product.get(key)) + props.get(key, []) + [meta.get("product:" + key)]:
            entry = resolve(entry)
            metadata.append((kind, entry.get("name") if isinstance(entry, dict) else entry))
    all_specs = [*specs, *rows]
    if legacy is not None:
        legacy_specs = legacy["specsText"].splitlines()
        legacy["description"], legacy["specsText"] = clean_import_fields(
            legacy["description"], legacy_specs, [*all_specs, *legacy_specs], metadata)
        return legacy
    description, specs_text = clean_import_fields(
        description, specs or rows or specs_from_description(description), all_specs, metadata)
    photos = []
    structured_images = items(product.get("image"))
    def image_key(entry):
        entry = resolve(entry)
        if isinstance(entry, dict):
            entry = entry.get("contentUrl") or entry.get("url")
        return urljoin(url, entry.strip()) if isinstance(entry, str) and entry.strip() else ""
    anchors = {image_key(entry) for entry in structured_images + [meta.get("og:image")]}
    anchors.discard("")
    matched = [group for group in gallery_groups.values() if anchors.intersection(map(image_key, group))]
    if structured_images:
        candidates = structured_images + (matched[0] if len(matched) == 1 and len(structured_images) == 1 else [])
    elif len(matched) == 1:
        candidates = matched[0]
    elif len(gallery_groups) == 1:
        candidates = next(iter(gallery_groups.values())) if not anchors else [meta.get("og:image")]
    else:
        candidates = [meta.get("og:image")]
    for entry in candidates:
        entry = resolve(entry)
        if isinstance(entry, dict):
            entry = entry.get("contentUrl") or entry.get("url")
        if isinstance(entry, str) and entry.strip():
            try:
                absolute = supplier_url(urljoin(url, entry.strip()))
            except ValueError:
                continue
            if absolute not in photos:
                photos.append(absolute)
    amount = re.sub(r"\s", "", str(amount)).replace(",", ".")
    return dict(productName=name, description=description[:100000],
                specsText=specs_text[:60000],
                price=amount if re.fullmatch(r"\d+(?:\.\d+)?", amount) else "",
                currency=currency.strip().upper(), images=photos[:24])


def parse_bitrix_product(source, url):
    page = GenericPage()
    page.feed(source)
    page.close()

    def descendants(node):
        for child in node.children:
            if isinstance(child, Element):
                yield child
                yield from descendants(child)

    def property_value(node):
        return clean(node.attrs.get("content") or node.text())

    def has_class(node, name):
        return name in (node.attrs.get("class") or "").split()

    path = urlsplit(url).path.rstrip("/")
    for product in page.nodes:
        if (product.attrs.get("itemtype") or "").rstrip("/").rsplit("/", 1)[-1] != "Product":
            continue
        nodes = list(descendants(product))
        if any(node.attrs.get("itemprop") == "url"
               and urlsplit(urljoin(url, node.attrs.get("href") or "")).path.rstrip("/") == path
               for node in nodes):
            break
    else:
        raise ValueError("Не удалось распознать карточку поставщика.")

    name = next((property_value(node) for node in nodes
                 if node.tag == "meta" and node.attrs.get("itemprop") == "name"), "")
    description = next((clean(node.text()) for node in nodes
                        if has_class(node, "detail-text-wrap") and node.attrs.get("itemprop") == "description"), "")
    specs = []
    for node in nodes:
        if node.attrs.get("itemprop") != "additionalProperty":
            continue
        fields = {child.attrs["itemprop"]: property_value(child) for child in descendants(node)
                  if child.attrs.get("itemprop") in {"name", "value"}}
        if fields.get("name") and fields.get("value"):
            specs.append(f'{fields["name"].rstrip(": ")}: {fields["value"]}')

    host = urlsplit(url).hostname or ""
    if host in {"magikon.ru", "www.magikon.ru"}:
        metadata = [("brand", "MAGIKON"), ("brand", "Магикон")]
        description = re.sub(r"\b(?:magikon|магикон)[\-‑–—](?=[A-ZА-Я0-9])", "", description, flags=re.I)
    else:
        metadata = [("brand", "Foodatlas"), ("brand", "Фудатлас"), ("brand", "Агроресурс")]
    metadata.extend(("sku", property_value(node)) for node in nodes if node.attrs.get("itemprop") == "sku")
    description, specs_text = clean_import_fields(description, specs, specs, metadata)
    if not name or not (description or specs_text):
        raise ValueError("Не удалось распознать карточку поставщика.")

    photos = []
    gallery = next((node for node in nodes if has_class(node, "product-detail-gallery")), None)
    if gallery is not None:
        for node in descendants(gallery):
            href = node.attrs.get("href") or ""
            if node.tag == "a" and has_class(node, "detail-gallery-big__link") and PHOTO_PATH.search(urlsplit(href).path):
                absolute = supplier_url(urljoin(url, href))
                if absolute not in photos:
                    photos.append(absolute)

    def offer_value(prop):
        return next((property_value(node) for node in nodes
                     if node.attrs.get("itemprop") == prop), "")

    amount = offer_value("price")
    return dict(productName=name, description=description[:100000], specsText=specs_text[:60000],
                price=amount if re.fullmatch(r"\d+(?:\.\d+)?", amount) else "",
                currency=offer_value("priceCurrency").upper(), images=photos[:24])


def clean_elf_product(result, source, url):
    # This catalog nests the product inside two-column tables that also contain
    # the navigation, news and related products. Keep only the product section.
    raw = result["specsText"]
    section = re.search(
        r"(?im)^\s*технические характеристики\s*:\s*\n(.*?)^\s*описание\s*:\s*",
        raw, re.S | re.M,
    )
    if section:
        def key(value):
            return re.sub(r"[\W_]+", "", value.casefold())

        table_keys = {key(line) for line in section[1].splitlines() if clean(line)}
        rows = [line for line in raw.splitlines()
                if ":" in line and not line.startswith("*") and key(line) in table_keys]
        end = re.search(
            r"(?im)видео работы|^\s*(?:похожее оборудование|полный перечень похожего оборудования|"
            r"новости предприятия|отзывы наших (?:дилеров|клиентов))\s*[:(]|"
            r"перейти на страницу с обзором",
            raw[section.end():],
        )
        description = raw[section.end():section.end() + end.start()] if end else raw[section.end():]
        result["description"], result["specsText"] = clean_import_fields(
            description.strip(), rows, rows, [("brand", "Эльф 4М"), ("brand", "Эльф 4M")])
    else:
        # A wrapper table is not a trustworthy fallback for technical fields.
        result["specsText"] = ""

    def image_stem(link):
        filename = unquote(urlsplit(link).path).rsplit("/", 1)[-1]
        return filename.rsplit(".", 1)[0].casefold()

    # Start with the selected product's main photo and collect the matching
    # gallery variants. Do not mix in photos of neighbouring catalog entries.
    photos = result["images"]
    first = next((photo for photo in photos if not image_stem(photo).endswith("_mini")), "")
    if first:
        base = image_stem(first)
        variants = re.compile(re.escape(base) + r"(?:[-_]\d+)*$")
        model_family = re.match(r"[a-z]+-\d+", base)
        page = GenericPage()
        page.feed(source)
        page.close()
        candidates = dict.fromkeys([first])
        description_started = False
        product_started = False
        for node in page.nodes:
            if node.tag in {"script", "style", "noscript"}:
                continue
            own_text = clean("".join(child for child in node.children if isinstance(child, str)))
            if re.match(r"^технические характеристики\s*:", own_text, re.I):
                product_started = True
            if product_started and re.match(r"^описание\s*:", own_text, re.I):
                description_started = True
            if description_started and re.search(
                r"видео работы|похожее оборудование|новости предприятия|отзывы наших", own_text, re.I
            ):
                description_started = False
                product_started = False
            if node.tag not in {"a", "img", "link"}:
                continue

            label = " ".join((node.attrs.get("alt") or "", node.attrs.get("title") or "", own_text))
            for attr in ("href", "data-src", "data-original", "src"):
                link = node.attrs.get(attr) or ""
                path = urlsplit(link).path
                if not PHOTO_PATH.search(path):
                    continue
                stem = image_stem(link)
                if re.search(r"(?:[_-](?:mini|thumb|small)|(?:logo|spacer|banner|pixel))$", stem):
                    continue
                normalized_link = unquote(link).casefold()
                is_product_photo = "/images/equips/" in normalized_link and variants.fullmatch(stem)
                is_drum_photo = bool(re.search(r"барабан|baraban|формующ|черт[её]ж|(?:габаритн\w* )?размер\w*|drum|dimension",
                                               label + " " + normalized_link, re.I))
                image_family = re.match(r"[a-z]+-\d+", stem)
                if model_family and image_family and model_family[0] != image_family[0]:
                    continue
                if not (is_product_photo or (product_started and (description_started or is_drum_photo))):
                    continue
                try:
                    photo = supplier_url(urljoin(url, link))
                except ValueError:
                    continue
                if not is_product_photo and urlsplit(photo).hostname not in {"elf4m.ru", "www.elf4m.ru"}:
                    continue
                candidates.setdefault(photo, None)
        result["images"] = list(candidates)[:24]
    return result


def handler(event, context):
    headers = {"Access-Control-Allow-Origin": ORIGIN, "Access-Control-Allow-Methods": "GET, OPTIONS",
               "Content-Type": "application/json; charset=utf-8"}
    def reply(status, value):
        return {"statusCode": status, "headers": headers, "body": json.dumps(value, ensure_ascii=False)}
    if event.get("httpMethod") == "OPTIONS":
        return reply(200, {})
    if event.get("httpMethod") != "GET":
        return reply(405, {"error": "Требуется GET."})
    try:
        args = event.get("queryStringParameters") or {}
        image = args.get("type") == "image"
        url = supplier_url(args.get("url", ""))
        data, meta, url = fetch(url, 2_000_000 if image else 3_000_000)
        if image:
            mime = meta.get_content_type()
            valid = {"image/jpeg": data.startswith(b"\xff\xd8\xff"), "image/png": data.startswith(b"\x89PNG\r\n\x1a\n"),
                     "image/webp": data.startswith(b"RIFF") and data[8:12] == b"WEBP"}
            if not valid.get(mime):
                raise ValueError("Формат изображения не поддерживается.")
            return {**reply(200, {}), "headers": {**headers, "Content-Type": mime},
                    "isBase64Encoded": True, "body": base64.b64encode(data).decode("ascii")}
        if meta.get_content_type() not in {"text/html", "application/xhtml+xml"}:
            raise ValueError("По ссылке ожидается HTML-страница товара.")
        declared = re.search(rb"""<meta\b[^>]*charset\s*=\s*["']?([\w-]+)""", data[:8192], re.I)
        encoding = meta.get_content_charset() or (declared[1].decode("ascii") if declared else "utf-8")
        try:
            source = data.decode(encoding, errors="replace")
        except (LookupError, ValueError):
            source = data.decode("utf-8", errors="replace")
        host = (urlsplit(url).hostname or "").encode("idna").decode("ascii")
        if (host in {"magikon.ru", "www.magikon.ru", "xn--80aagchp2cdn.xn--p1ai"}
                or host.endswith(".xn--80aagchp2cdn.xn--p1ai")):
            try:
                return reply(200, parse_bitrix_product(source, url))
            except ValueError:
                pass
        if urlsplit(url).hostname in {"hmru.ru", "www.hmru.ru"}:
            parser = ProductPage(url)
            parser.feed(source)
            parser.close()
            try:
                legacy = parser.result()
                return reply(200, parse_generic(source, url, legacy))
            except ValueError:
                pass
        result = parse_generic(source, url)
        if host in {"elf4m.ru", "www.elf4m.ru"}:
            result = clean_elf_product(result, source, url)
        return reply(200, result)
    except ValueError as exc:
        return reply(400, {"error": str(exc)})
    except (http.client.HTTPException, OSError):
        return reply(502, {"error": "Поставщик не ответил. Попробуйте позже."})

