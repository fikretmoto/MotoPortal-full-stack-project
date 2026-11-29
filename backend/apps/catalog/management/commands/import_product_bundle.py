from __future__ import annotations

import json
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError
from django.core.validators import URLValidator, validate_slug
from django.db import DatabaseError, connection, transaction
from django.utils.text import slugify

from apps.catalog.models import (
    Attribute,
    Brand,
    Category,
    CategoryAttribute,
    Product,
    ProductAttributeValue,
    ProductCurrency,
    ProductHighlightImage,
    ProductImage,
    ProductResource,
    ProductStockStatus,
    ProductVariant,
    Tag,
    VehicleModel,
)
from apps.catalog.utils.text import normalize_match_value


SUPPORTED_FORMAT_VERSIONS = (1, 2)

MODE_CREATE = "create"
MODE_UPDATE = "update"
MODE_MERGE = "merge"

TRUE_VALUES = {"true", "1", "evet", "yes", "var"}
FALSE_VALUES = {"false", "0", "hayir", "no", "yok"}

TURKISH_TRANSLATION = str.maketrans("çğıöşüÇĞİÖŞÜ", "cgiosuCGIOSU")

# Product alanlari: (alan adi -> max_length). None = sinirsiz.
PRODUCT_TEXT_FIELDS = {
    "name": 150,
    "short_description": 255,
    "description": None,
}
PRODUCT_NULLABLE_TEXT_FIELDS = {
    "product_code": 100,
    "whatsapp_number": 20,
}
PRODUCT_URL_FIELDS = {
    "instagram_url": 255,
    "video_url": 200,
}
PRODUCT_FILE_FIELDS = {
    "cover_image": 100,
}
PRODUCT_DECIMAL_FIELDS = ("price", "discount_price")
PRODUCT_BOOL_FIELDS = ("is_featured", "is_active")
PRODUCT_CHOICE_FIELDS = {
    "currency": ProductCurrency,
    "stock_status": ProductStockStatus,
}

# create / --update modunda JSON'da bos ya da hic verilmeyen alanlarin
# alacagi deger (model varsayilanlari).
PRODUCT_DEFAULTS: dict[str, Any] = {
    "name": "",
    "short_description": "",
    "description": "",
    "product_code": None,
    "whatsapp_number": None,
    "instagram_url": None,
    "video_url": None,
    "cover_image": None,
    "price": None,
    "discount_price": None,
    "currency": ProductCurrency.TRY,
    "stock_status": ProductStockStatus.IN_STOCK,
    "is_featured": False,
    "is_active": True,
}

VARIANT_TEXT_FIELDS = {
    "color": 100,
    "size": 50,
    "trim": 100,
    "capacity": 100,
    "wheel_size": 50,
    "material": 100,
    "bundle": 150,
}
VARIANT_COMBINATION_FIELDS = tuple(VARIANT_TEXT_FIELDS)
VARIANT_DEFAULTS: dict[str, Any] = {
    **{field_name: "" for field_name in VARIANT_TEXT_FIELDS},
    "price": None,
    "stock_quantity": 0,
    "barcode": None,
    "is_default": False,
    "is_active": True,
}


# ----------------------------------------------------------------------
# Deger temizleyiciler. Hepsi "bos" (None, "", sadece bosluk) icin None
# dondurur; hatali deger icin ValueError(mesaj) firlatir.
# ----------------------------------------------------------------------
def is_blank(value: Any) -> bool:
    return value is None or (isinstance(value, str) and value.strip() == "")


def clean_text(value: Any, max_length: int | None, label: str) -> str | None:
    if is_blank(value):
        return None
    if isinstance(value, bool):
        raise ValueError(f"{label}: metin bekleniyordu, boolean geldi")
    if isinstance(value, (int, float, Decimal)):
        value = str(value)
    if not isinstance(value, str):
        raise ValueError(
            f"{label}: metin bekleniyordu, {type(value).__name__} geldi"
        )
    value = value.strip()
    if max_length is not None and len(value) > max_length:
        raise ValueError(
            f"{label}: en fazla {max_length} karakter olabilir "
            f"({len(value)} karakter verildi)"
        )
    return value


def clean_url(value: Any, max_length: int, label: str) -> str | None:
    text = clean_text(value, max_length, label)
    if text is None:
        return None
    try:
        URLValidator()(text)
    except ValidationError as error:
        raise ValueError(f"{label}: gecersiz URL: {text!r}") from error
    return text


def clean_decimal(
    value: Any,
    label: str,
    *,
    max_digits: int = 12,
    decimal_places: int = 2,
    allow_negative: bool = False,
) -> Decimal | None:
    if is_blank(value):
        return None
    if isinstance(value, bool):
        raise ValueError(f"{label}: sayi bekleniyordu, boolean geldi")
    if isinstance(value, (int, float)):
        raw = str(value)
    elif isinstance(value, str):
        raw = value.strip().replace(" ", "")
        if "," in raw and "." not in raw:
            raw = raw.replace(",", ".")
    else:
        raise ValueError(
            f"{label}: sayi bekleniyordu, {type(value).__name__} geldi"
        )

    try:
        number = Decimal(raw)
    except InvalidOperation as error:
        raise ValueError(f"{label}: gecersiz sayi: {value!r}") from error

    if not number.is_finite():
        raise ValueError(f"{label}: gecersiz sayi: {value!r}")
    if not allow_negative and number < 0:
        raise ValueError(f"{label}: negatif olamaz: {value!r}")

    quantum = Decimal(1).scaleb(-decimal_places)
    quantized = number.quantize(quantum)
    if quantized != number:
        raise ValueError(
            f"{label}: en fazla {decimal_places} ondalik basamak "
            f"olabilir: {value!r}"
        )
    if len(quantized.as_tuple().digits) > max_digits:
        raise ValueError(
            f"{label}: en fazla {max_digits} basamak olabilir: {value!r}"
        )
    return quantized


def clean_int(value: Any, label: str, *, min_value: int | None = None) -> int | None:
    if is_blank(value):
        return None
    if isinstance(value, bool):
        raise ValueError(f"{label}: tam sayi bekleniyordu, boolean geldi")
    if isinstance(value, int):
        number = value
    elif isinstance(value, float) and value.is_integer():
        number = int(value)
    elif isinstance(value, str):
        try:
            number = int(value.strip())
        except ValueError as error:
            raise ValueError(
                f"{label}: gecersiz tam sayi: {value!r}"
            ) from error
    else:
        raise ValueError(f"{label}: gecersiz tam sayi: {value!r}")

    if min_value is not None and number < min_value:
        raise ValueError(f"{label}: {min_value} veya daha buyuk olmali: {value!r}")
    return number


def clean_bool(value: Any, label: str) -> bool | None:
    if is_blank(value):
        return None
    if isinstance(value, bool):
        return value
    if isinstance(value, int) and value in (0, 1):
        return bool(value)
    if isinstance(value, str):
        key = normalize_match_value(value)
        if key in TRUE_VALUES:
            return True
        if key in FALSE_VALUES:
            return False
    raise ValueError(
        f"{label}: gecersiz evet/hayir degeri: {value!r} "
        "(true/false, evet/hayir, 1/0 kullanin)"
    )


def clean_choice(value: Any, choices, label: str) -> str | None:
    text = clean_text(value, None, label)
    if text is None:
        return None
    for choice_value, choice_label in choices.choices:
        if text == choice_value:
            return choice_value
    key = normalize_match_value(text)
    for choice_value, choice_label in choices.choices:
        if key in (
            normalize_match_value(choice_value),
            normalize_match_value(str(choice_label)),
        ):
            return choice_value
    valid = ", ".join(choice_value for choice_value, _ in choices.choices)
    raise ValueError(f"{label}: gecersiz deger {text!r}. Gecerli degerler: {valid}")


def generate_product_slug(brand_slug: str, name: str) -> str:
    text = f"{brand_slug} {name}".translate(TURKISH_TRANSLATION)
    return slugify(text)[:180].strip("-")


# ----------------------------------------------------------------------
# Plan nesneleri: validasyonun ciktisi, yazma asamasinin girdisi.
# ----------------------------------------------------------------------
@dataclass
class VariantPlan:
    sku: str
    # Sadece JSON'da anahtari bulunan alanlar. None = bos verilmis.
    fields: dict[str, Any] = field(default_factory=dict)


@dataclass
class ItemPlan:
    index: int
    label: str
    slug: str | None = None
    slug_generated: bool = False
    existing: Product | None = None
    partial: bool = False  # --merge + mevcut urun
    fields: dict[str, Any] = field(default_factory=dict)
    brand: Brand | None = None
    brand_slug_to_create: str | None = None
    category: Category | None = None
    vehicle_model: VehicleModel | None = None
    tags: list[Tag] = field(default_factory=list)
    attributes: list[tuple[Attribute, list[str]]] = field(default_factory=list)
    variants: list[VariantPlan] = field(default_factory=list)
    images: list[dict[str, Any]] = field(default_factory=list)
    highlight_images: list[tuple[Attribute, dict[str, Any]]] = field(
        default_factory=list
    )
    resources: list[dict[str, Any]] = field(default_factory=list)
    product: Product | None = None


@dataclass
class Report:
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


class _ItemMessages:
    """Bir urune ait hata/uyarilari, etiket (slug) belli olunca
    on ek ile rapora aktarir."""

    def __init__(self) -> None:
        self.errors: list[str] = []
        self.warnings: list[str] = []

    def error(self, message: str) -> None:
        self.errors.append(message)

    def warn(self, message: str) -> None:
        self.warnings.append(message)

    def flush(self, label: str, report: Report) -> None:
        report.errors.extend(f"{label}: {message}" for message in self.errors)
        report.warnings.extend(f"{label}: {message}" for message in self.warnings)


class Command(BaseCommand):
    help = (
        "JSON urun paketini (format_version 1: tek urun, export_product_bundle "
        "ciktisi; format_version 2: 'products' dizisi) natural key'lere "
        "(slug) dayanarak ice aktarir. Once TUM dosya dogrulanir; tek bir "
        "hata bile varsa HICBIR SEY YAZILMAZ. Tum dosya tek transaction "
        "icinde yazilir. Ayrintilar: backend/docs/product-bundle-format.md"
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "json_path",
            type=str,
            help="Ice aktarilacak JSON dosyasinin yolu.",
        )
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help=(
                "Tum yazimlari gercekten yapar, raporu uretir ve sonunda "
                "transaction'i geri alir. Veritabaninda hicbir sey kalmaz."
            ),
        )
        mode_group = parser.add_mutually_exclusive_group()
        mode_group.add_argument(
            "--update",
            action="store_true",
            help=(
                "Urun slug'i zaten varsa urunu ve tum alt kayitlarini "
                "(variant/gorsel/highlight/kaynak/etiket/ozellik degeri) "
                "JSON'daki haliyle TAM ESITLE -- JSON'da olmayanlar silinir."
            ),
        )
        mode_group.add_argument(
            "--merge",
            action="store_true",
            help=(
                "Urun zaten varsa YALNIZCA JSON'da dolu verilen alanlari "
                "gunceller; JSON'da olmayan varyant, gorsel, ozellik, "
                "etiket ve kaynaklari asla silmez."
            ),
        )
        parser.add_argument(
            "--create-brands",
            action="store_true",
            help=(
                "Bulunamayan markalari sadece ad ve slug ile olusturur "
                "(ad: product.brand_name, yoksa slug'dan turetilir). "
                "Kategoriler hicbir zaman otomatik olusturulmaz."
            ),
        )

    # ------------------------------------------------------------------
    # Giris noktasi
    # ------------------------------------------------------------------
    def handle(self, *args, **options):
        json_path = Path(options["json_path"]).expanduser()
        dry_run: bool = options["dry_run"]
        create_brands: bool = options["create_brands"]

        if options["merge"]:
            mode = MODE_MERGE
        elif options["update"]:
            mode = MODE_UPDATE
        else:
            mode = MODE_CREATE

        if not json_path.exists():
            raise CommandError(f"JSON dosyasi bulunamadi: {json_path}")
        if not json_path.is_file():
            raise CommandError(f"JSON yolu bir dosya degil: {json_path}")

        self._check_database()

        try:
            bundle = json.loads(json_path.read_text(encoding="utf-8-sig"))
        except json.JSONDecodeError as error:
            raise CommandError(
                f"JSON okunamadi (satir {error.lineno}, sutun {error.colno}): "
                f"{error.msg}"
            ) from error

        raw_items = self._extract_items(bundle)

        report = Report()
        plans = self._build_plans(
            raw_items=raw_items,
            mode=mode,
            create_brands=create_brands,
            report=report,
        )

        for warning_message in report.warnings:
            self.stdout.write(self.style.WARNING(f"UYARI: {warning_message}"))

        if report.errors:
            self.stdout.write(
                self.style.ERROR(
                    f"{len(report.errors)} hata bulundu -- HICBIR SEY YAZILMADI:"
                )
            )
            for error_message in report.errors:
                self.stdout.write(f"  - {error_message}")
            raise CommandError(
                f"{len(report.errors)} hata nedeniyle import durduruldu. "
                "Veritabaninda hicbir degisiklik yapilmadi."
            )

        self._print_plan_summary(plans=plans, mode=mode)

        current_label = "-"
        try:
            with transaction.atomic():
                current_label = "marka olusturma"
                self._create_pending_brands(plans)

                for plan in plans:
                    current_label = plan.label
                    plan.product = self._apply_plan(plan)

                current_label = "eksik ozellik raporu"
                self._report_missing_attributes(plans)

                if dry_run:
                    transaction.set_rollback(True)
        except (DatabaseError, ValidationError) as error:
            raise CommandError(
                f"Yazim sirasinda veritabani hatasi ({current_label}): {error}. "
                "Transaction geri alindi, HICBIR SEY KAYDEDILMEDI."
            ) from error

        if dry_run:
            self.stdout.write(
                self.style.SUCCESS(
                    f"Dry run tamamlandi: {len(plans)} urun yazildi ve "
                    "transaction GERI ALINDI. Veritabaninda hicbir "
                    "degisiklik yok."
                )
            )
        else:
            self.stdout.write(
                self.style.SUCCESS(f"Import tamamlandi: {len(plans)} urun.")
            )

    # ------------------------------------------------------------------
    # Ortam ve format kontrolleri
    # ------------------------------------------------------------------
    def _check_database(self) -> None:
        # import_products_production.py'deki ile ayni guvenlik deseni:
        # SQLite'a ya da bos host'a karsi calismayi engelle.
        engine = connection.settings_dict.get("ENGINE", "")
        host = connection.settings_dict.get("HOST", "")
        database_name = connection.settings_dict.get("NAME", "")

        if "postgresql" not in engine:
            raise CommandError(
                "IMPORT BLOCKED: Django PostgreSQL'e bagli degil. "
                f"Mevcut engine: {engine or '(bos)'}"
            )
        if not host:
            raise CommandError("IMPORT BLOCKED: PostgreSQL HOST bos.")

        self.stdout.write(
            self.style.SUCCESS(
                "Veritabani dogrulandi: "
                f"engine={engine} host={host} db={database_name}"
            )
        )

    def _extract_items(self, bundle: Any) -> list[Any]:
        if not isinstance(bundle, dict):
            raise CommandError("JSON kok degeri bir nesne ({...}) olmali.")

        version = bundle.get("format_version")
        if version not in SUPPORTED_FORMAT_VERSIONS:
            raise CommandError(
                f"Desteklenmeyen format_version: {version!r} "
                f"(desteklenenler: {', '.join(map(str, SUPPORTED_FORMAT_VERSIONS))})"
            )

        if version == 1:
            if not isinstance(bundle.get("product"), dict):
                raise CommandError("format_version 1: 'product' nesnesi eksik.")
            return [bundle]

        products = bundle.get("products")
        if not isinstance(products, list) or not products:
            raise CommandError(
                "format_version 2: 'products' bos olmayan bir dizi olmali."
            )
        return products

    # ------------------------------------------------------------------
    # Validasyon -- hicbir yazma islemi yapmaz.
    # ------------------------------------------------------------------
    def _build_plans(
        self,
        *,
        raw_items: list[Any],
        mode: str,
        create_brands: bool,
        report: Report,
    ) -> list[ItemPlan]:
        plans: list[ItemPlan] = []
        # brand_slug -> olusturulacak marka adi (ilk gelen ad kazanir).
        pending_brands: dict[str, str] = {}
        self._pending_brand_names = pending_brands

        for index, item in enumerate(raw_items, start=1):
            plan = self._build_plan(
                index=index,
                item=item,
                mode=mode,
                create_brands=create_brands,
                pending_brands=pending_brands,
                report=report,
            )
            if plan is not None:
                plans.append(plan)

        self._check_duplicates_within_file(plans, report)
        return plans

    def _check_duplicates_within_file(
        self,
        plans: list[ItemPlan],
        report: Report,
    ) -> None:
        def check(kind: str, owners: dict[str, list[str]]) -> None:
            for key, labels in owners.items():
                if len(labels) > 1:
                    report.errors.append(
                        f"Dosya icinde tekrar eden {kind}: {key!r} "
                        f"({', '.join(labels)})"
                    )

        slugs: dict[str, list[str]] = {}
        codes: dict[str, list[str]] = {}
        skus: dict[str, list[str]] = {}
        barcodes: dict[str, list[str]] = {}

        for plan in plans:
            if plan.slug:
                slugs.setdefault(plan.slug, []).append(plan.label)
            code = plan.fields.get("product_code")
            if code:
                codes.setdefault(code, []).append(plan.label)
            for variant in plan.variants:
                skus.setdefault(variant.sku, []).append(plan.label)
                barcode = variant.fields.get("barcode")
                if barcode:
                    barcodes.setdefault(barcode, []).append(plan.label)

        check("urun slug'i", slugs)
        check("product_code", codes)
        # Ayni urun icindeki tekrarlar urun bazinda zaten raporlanir;
        # burada sadece urunler arasi tekrarlar.
        check("varyant sku'su", {k: v for k, v in skus.items() if len(set(v)) > 1})
        check(
            "varyant barkodu",
            {k: v for k, v in barcodes.items() if len(set(v)) > 1},
        )

    def _build_plan(
        self,
        *,
        index: int,
        item: Any,
        mode: str,
        create_brands: bool,
        pending_brands: dict[str, str],
        report: Report,
    ) -> ItemPlan | None:
        messages = _ItemMessages()
        plan = ItemPlan(index=index, label=f"Urun #{index}")

        if not isinstance(item, dict) or not isinstance(item.get("product"), dict):
            report.errors.append(f"{plan.label}: 'product' nesnesi eksik.")
            return None

        product_data: dict[str, Any] = item["product"]

        # --- Temel kimlik alanlari -----------------------------------
        name = self._clean(messages, clean_text, product_data.get("name"), 150, "name")
        brand_slug = self._clean(
            messages, clean_text, product_data.get("brand_slug"), 120, "brand_slug"
        )
        category_slug = self._clean(
            messages, clean_text, product_data.get("category_slug"), 120, "category_slug"
        )

        explicit_slug = self._clean(
            messages, clean_text, product_data.get("slug"), 180, "slug"
        )
        if explicit_slug is not None:
            try:
                validate_slug(explicit_slug)
                plan.slug = explicit_slug
            except ValidationError:
                messages.error(
                    f"slug gecersiz: {explicit_slug!r} (sadece kucuk harf, "
                    "rakam, '-' ve '_' kullanilabilir)"
                )
        elif brand_slug and name:
            plan.slug = generate_product_slug(brand_slug, name)
            plan.slug_generated = True
            if not plan.slug:
                messages.error("slug marka ve urun adindan uretilemedi.")
        else:
            messages.error(
                "slug verilmemis; otomatik uretim icin brand_slug ve name zorunlu."
            )

        if plan.slug:
            plan.label = f"Urun #{index} [{plan.slug}]"
            if plan.slug_generated:
                plan.label += " (otomatik slug)"

        existing = None
        if plan.slug:
            existing = (
                Product.objects
                .select_related("brand", "category", "vehicle_model")
                .filter(slug=plan.slug)
                .first()
            )

        if existing is not None and plan.slug_generated:
            messages.error(
                f"Otomatik uretilen slug zaten kullaniliyor: {plan.slug!r} "
                f"(mevcut urun: {existing.name}). Bu urunu guncellemek "
                "istiyorsaniz slug'i JSON'da acikca verin; farkli bir "
                "urunse farkli bir slug verin."
            )
            existing = None
        elif existing is not None and mode == MODE_CREATE:
            messages.error(
                "Urun zaten var. Guncellemek icin --update (tam esitleme) "
                "veya --merge (sadece dolu alanlar) kullanin."
            )

        plan.existing = existing
        plan.partial = mode == MODE_MERGE and existing is not None

        if name is None and not plan.partial:
            messages.error("name zorunlu.")

        # --- Duz urun alanlari ---------------------------------------
        plan.fields = self._clean_product_fields(product_data, messages)

        # --- Marka ---------------------------------------------------
        if brand_slug:
            plan.brand = Brand.objects.filter(slug=brand_slug).first()
            if plan.brand is None:
                if create_brands:
                    self._plan_brand_creation(
                        plan=plan,
                        brand_slug=brand_slug,
                        product_data=product_data,
                        pending_brands=pending_brands,
                        messages=messages,
                    )
                else:
                    messages.error(
                        f"Marka bulunamadi: slug={brand_slug} "
                        "(--create-brands ile otomatik olusturulabilir)"
                    )
        elif not plan.partial:
            messages.error("brand_slug zorunlu.")

        # --- Kategori ------------------------------------------------
        if category_slug:
            plan.category = Category.objects.filter(slug=category_slug).first()
            if plan.category is None:
                messages.error(
                    f"Kategori bulunamadi: slug={category_slug} (kategoriler "
                    "otomatik olusturulmaz; once seed_catalog calistirin)"
                )
        elif not plan.partial:
            messages.error("category_slug zorunlu.")

        effective_category = plan.category or (
            existing.category if plan.partial else None
        )

        # --- Arac modeli ---------------------------------------------
        self._plan_vehicle_model(
            plan=plan,
            product_data=product_data,
            brand_slug=brand_slug,
            effective_category=effective_category,
            messages=messages,
        )

        # --- product_code benzersizligi ------------------------------
        product_code = plan.fields.get("product_code")
        if product_code:
            conflict = Product.objects.filter(product_code=product_code)
            if existing is not None:
                conflict = conflict.exclude(pk=existing.pk)
            other = conflict.first()
            if other is not None:
                messages.error(
                    f"product_code zaten baska bir urunde kullaniliyor: "
                    f"{product_code!r} (urun: {other.slug})"
                )

        # --- Etiketler, ozellikler, alt kayitlar ---------------------
        self._plan_tags(plan, item, messages)
        self._plan_attributes(plan, item, effective_category, messages)
        self._plan_variants(plan, item, messages)
        self._plan_media(plan, item, messages)

        if mode == MODE_UPDATE and existing is not None:
            self._warn_update_deletions(plan, messages)

        messages.flush(plan.label, report)
        return plan

    def _clean(self, messages: _ItemMessages, cleaner, value, *args):
        try:
            return cleaner(value, *args)
        except ValueError as error:
            messages.error(str(error))
            return None

    def _clean_product_fields(
        self,
        product_data: dict[str, Any],
        messages: _ItemMessages,
    ) -> dict[str, Any]:
        fields: dict[str, Any] = {}

        def put(field_name: str, cleaner, *args) -> None:
            if field_name not in product_data:
                return
            try:
                fields[field_name] = cleaner(product_data[field_name], *args)
            except ValueError as error:
                messages.error(str(error))

        for field_name, max_length in PRODUCT_TEXT_FIELDS.items():
            put(field_name, clean_text, max_length, field_name)
        for field_name, max_length in PRODUCT_NULLABLE_TEXT_FIELDS.items():
            put(field_name, clean_text, max_length, field_name)
        for field_name, max_length in PRODUCT_URL_FIELDS.items():
            put(field_name, clean_url, max_length, field_name)
        for field_name, max_length in PRODUCT_FILE_FIELDS.items():
            put(field_name, clean_text, max_length, field_name)
        for field_name in PRODUCT_DECIMAL_FIELDS:
            put(field_name, clean_decimal, field_name)
        for field_name in PRODUCT_BOOL_FIELDS:
            put(field_name, clean_bool, field_name)
        for field_name, choices in PRODUCT_CHOICE_FIELDS.items():
            put(field_name, clean_choice, choices, field_name)

        price = fields.get("price")
        discount_price = fields.get("discount_price")
        if price is not None and discount_price is not None and discount_price > price:
            messages.warn(
                f"discount_price ({discount_price}) ana fiyattan ({price}) buyuk."
            )

        return fields

    def _plan_brand_creation(
        self,
        *,
        plan: ItemPlan,
        brand_slug: str,
        product_data: dict[str, Any],
        pending_brands: dict[str, str],
        messages: _ItemMessages,
    ) -> None:
        try:
            validate_slug(brand_slug)
        except ValidationError:
            messages.error(f"brand_slug gecersiz: {brand_slug!r}")
            return

        brand_name = self._clean(
            messages, clean_text, product_data.get("brand_name"), 100, "brand_name"
        )
        if brand_name is None:
            brand_name = brand_slug.replace("-", " ").replace("_", " ").title()
            messages.warn(
                f"brand_name verilmedi; yeni marka adi slug'dan turetildi: "
                f"{brand_name!r}"
            )

        if brand_slug in pending_brands:
            if pending_brands[brand_slug] != brand_name:
                messages.warn(
                    f"Ayni marka slug'i icin farkli ad verildi; ilk ad "
                    f"kullanilacak: {pending_brands[brand_slug]!r}"
                )
        else:
            name_owner = Brand.objects.filter(name=brand_name).first()
            if name_owner is not None:
                messages.error(
                    f"Yeni marka olusturulamaz: {brand_name!r} adi zaten "
                    f"slug={name_owner.slug} markasinda kullaniliyor."
                )
                return
            pending_brands[brand_slug] = brand_name
            messages.warn(
                f"Marka OLUSTURULACAK: {brand_name!r} (slug={brand_slug})"
            )

        plan.brand_slug_to_create = brand_slug

    def _plan_vehicle_model(
        self,
        *,
        plan: ItemPlan,
        product_data: dict[str, Any],
        brand_slug: str | None,
        effective_category: Category | None,
        messages: _ItemMessages,
    ) -> None:
        vehicle_model_data = product_data.get("vehicle_model")

        if vehicle_model_data in (None, "", {}):
            pass
        elif not isinstance(vehicle_model_data, dict):
            messages.error(
                "vehicle_model bir nesne olmali: "
                '{"brand_slug": "...", "slug": "..."} veya null'
            )
        else:
            vm_brand_slug = vehicle_model_data.get("brand_slug") or brand_slug
            vm_slug = vehicle_model_data.get("slug")
            if not vm_brand_slug or not vm_slug:
                messages.error("vehicle_model icin brand_slug ve slug zorunlu.")
            else:
                plan.vehicle_model = (
                    VehicleModel.objects
                    .select_related("brand")
                    .filter(brand__slug=vm_brand_slug, slug=vm_slug)
                    .first()
                )
                if plan.vehicle_model is None:
                    messages.error(
                        "Arac modeli bulunamadi: "
                        f"brand_slug={vm_brand_slug} slug={vm_slug}"
                    )
                elif brand_slug and plan.vehicle_model.brand.slug != brand_slug:
                    messages.warn(
                        f"Arac modelinin markasi ({plan.vehicle_model.brand.slug}) "
                        f"urunun markasindan ({brand_slug}) farkli."
                    )

        effective_vehicle_model = plan.vehicle_model or (
            plan.existing.vehicle_model if plan.partial else None
        )
        if (
            effective_vehicle_model is not None
            and effective_category is not None
            and not effective_category.is_vehicle_category()
        ):
            messages.error(
                f"Arac modeli sadece Tasitlar kategorisindeki urunlerde "
                f"kullanilabilir (kategori: {effective_category.slug})."
            )

    def _plan_tags(
        self,
        plan: ItemPlan,
        item: dict[str, Any],
        messages: _ItemMessages,
    ) -> None:
        raw_tags = item.get("tags") or []
        if not isinstance(raw_tags, list) or not all(
            isinstance(tag, str) for tag in raw_tags
        ):
            messages.error("tags bir slug dizisi olmali: [\"kampanyali\", ...]")
            return

        tag_slugs = list(dict.fromkeys(tag.strip() for tag in raw_tags if tag.strip()))
        tags_by_slug = {tag.slug: tag for tag in Tag.objects.filter(slug__in=tag_slugs)}

        for tag_slug in tag_slugs:
            tag = tags_by_slug.get(tag_slug)
            if tag is None:
                messages.error(f"Etiket bulunamadi: slug={tag_slug}")
                continue
            if not tag.is_active:
                messages.warn(f"Etiket pasif ama yine de baglanacak: slug={tag_slug}")
            plan.tags.append(tag)

    # --- Ozellikler ----------------------------------------------------
    def _collect_attribute_entries(
        self,
        item: dict[str, Any],
        messages: _ItemMessages,
    ) -> dict[str, list[Any]]:
        """v2 'attributes' sozlugu ve v1/v2 'attribute_values' listesini
        tek bir {slug: [ham deger, ...]} yapisinda birlestirir."""
        grouped: dict[str, list[Any]] = {}

        attributes_dict = item.get("attributes")
        if attributes_dict is not None:
            if not isinstance(attributes_dict, dict):
                messages.error(
                    "attributes bir nesne olmali: {\"ozellik-slug\": deger, ...}"
                )
            else:
                for attribute_slug, raw_value in attributes_dict.items():
                    values = raw_value if isinstance(raw_value, list) else [raw_value]
                    grouped.setdefault(str(attribute_slug).strip(), []).extend(values)

        attribute_values = item.get("attribute_values")
        if attribute_values is not None:
            if not isinstance(attribute_values, list):
                messages.error("attribute_values bir dizi olmali.")
            else:
                for position, entry in enumerate(attribute_values, start=1):
                    if not isinstance(entry, dict) or not entry.get("attribute_slug"):
                        messages.error(
                            f"attribute_values[{position}]: 'attribute_slug' "
                            "ve 'value' iceren bir nesne olmali."
                        )
                        continue
                    raw_value = entry.get("value")
                    values = raw_value if isinstance(raw_value, list) else [raw_value]
                    grouped.setdefault(
                        str(entry["attribute_slug"]).strip(), []
                    ).extend(values)

        return grouped

    def _plan_attributes(
        self,
        plan: ItemPlan,
        item: dict[str, Any],
        effective_category: Category | None,
        messages: _ItemMessages,
    ) -> None:
        grouped = self._collect_attribute_entries(item, messages)
        if not grouped:
            return

        attributes_by_slug = {
            attribute.slug: attribute
            for attribute in (
                Attribute.objects
                .filter(slug__in=list(grouped))
                .prefetch_related("options")
            )
        }
        linked_attribute_ids: set[int] = set()
        if effective_category is not None:
            linked_attribute_ids = set(
                CategoryAttribute.objects
                .filter(category=effective_category)
                .values_list("attribute_id", flat=True)
            )

        for attribute_slug, raw_values in grouped.items():
            attribute = attributes_by_slug.get(attribute_slug)
            if attribute is None:
                messages.error(f"Ozellik bulunamadi: slug={attribute_slug}")
                continue

            if (
                effective_category is not None
                and attribute.id not in linked_attribute_ids
            ):
                messages.error(
                    f"Ozellik bu kategoriye bagli degil: "
                    f"category={effective_category.slug} "
                    f"attribute={attribute_slug} (kategori kalitimi yoktur; "
                    "baglanti tam olarak bu kategoride olmali)"
                )
                continue

            try:
                values = self._clean_attribute_values(attribute, raw_values)
            except ValueError as error:
                messages.error(f"ozellik {attribute_slug}: {error}")
                continue

            if values:
                plan.attributes.append((attribute, values))

    def _clean_attribute_values(
        self,
        attribute: Attribute,
        raw_values: list[Any],
    ) -> list[str]:
        values = [value for value in raw_values if not is_blank(value)]
        if not values:
            return []

        data_type = attribute.data_type
        if data_type != Attribute.DataType.MULTI_SELECT and len(values) > 1:
            raise ValueError(
                f"tek deger bekleniyordu ({attribute.get_data_type_display()}), "
                f"{len(values)} deger verildi: {values!r}"
            )

        cleaned: list[str] = []
        for value in values:
            if data_type == Attribute.DataType.INTEGER:
                cleaned.append(str(clean_int(value, "deger")))
            elif data_type == Attribute.DataType.DECIMAL:
                cleaned.append(self._clean_attribute_decimal(value))
            elif data_type == Attribute.DataType.BOOLEAN:
                cleaned.append("true" if clean_bool(value, "deger") else "false")
            elif data_type in (
                Attribute.DataType.SINGLE_SELECT,
                Attribute.DataType.MULTI_SELECT,
            ):
                cleaned.append(self._match_option(attribute, value))
            else:
                cleaned.append(clean_text(value, None, "deger"))

        return list(dict.fromkeys(cleaned))

    def _clean_attribute_decimal(self, value: Any) -> str:
        if isinstance(value, bool):
            raise ValueError("ondalikli sayi bekleniyordu, boolean geldi")
        raw = str(value).strip().replace(" ", "")
        if "," in raw and "." not in raw:
            raw = raw.replace(",", ".")
        try:
            number = Decimal(raw)
        except InvalidOperation as error:
            raise ValueError(f"gecersiz ondalikli sayi: {value!r}") from error
        if not number.is_finite():
            raise ValueError(f"gecersiz ondalikli sayi: {value!r}")
        return raw

    def _match_option(self, attribute: Attribute, value: Any) -> str:
        if isinstance(value, bool) or not isinstance(value, (str, int, float)):
            raise ValueError(f"secenek metni bekleniyordu: {value!r}")
        text = str(value).strip()
        options = list(attribute.options.all())

        for option in options:
            if option.value == text:
                return option.value

        key = normalize_match_value(text)
        matches = [
            option
            for option in options
            if key and normalize_match_value(option.value) == key
        ]
        active_matches = [option for option in matches if option.is_active]
        candidates = active_matches or matches

        if len(candidates) == 1:
            return candidates[0].value

        valid_values = [option.value for option in options if option.is_active]
        if len(candidates) > 1:
            raise ValueError(
                f"{text!r} birden fazla secenekle eslesiyor: "
                f"{', '.join(option.value for option in candidates)}"
            )
        if not valid_values:
            raise ValueError(
                f"{text!r} eslesmedi; bu ozellik icin tanimli secenek yok "
                "(seed_options calistirin)."
            )
        raise ValueError(
            f"gecersiz secenek {text!r}. Gecerli secenekler: "
            f"{', '.join(valid_values)}"
        )

    # --- Varyantlar ----------------------------------------------------
    def _plan_variants(
        self,
        plan: ItemPlan,
        item: dict[str, Any],
        messages: _ItemMessages,
    ) -> None:
        raw_variants = item.get("variants") or []
        if not isinstance(raw_variants, list):
            messages.error("variants bir dizi olmali.")
            return

        for position, raw in enumerate(raw_variants, start=1):
            label = f"variants[{position}]"
            if not isinstance(raw, dict):
                messages.error(f"{label}: nesne olmali.")
                continue

            sku = self._clean(messages, clean_text, raw.get("sku"), 120, f"{label}.sku")
            if sku is None:
                messages.error(f"{label}: sku zorunlu.")
                continue

            label = f"varyant {sku}"
            variant = VariantPlan(sku=sku)

            def put(field_name: str, cleaner, *args, **kwargs) -> None:
                if field_name not in raw:
                    return
                try:
                    variant.fields[field_name] = cleaner(
                        raw[field_name], *args, **kwargs
                    )
                except ValueError as error:
                    messages.error(f"{label}: {error}")

            for field_name, max_length in VARIANT_TEXT_FIELDS.items():
                put(field_name, clean_text, max_length, field_name)
            put("price", clean_decimal, "price")
            put("stock_quantity", clean_int, "stock_quantity", min_value=0)
            put("barcode", clean_text, 50, "barcode")
            put("is_default", clean_bool, "is_default")
            put("is_active", clean_bool, "is_active")

            plan.variants.append(variant)

        if not plan.variants:
            return

        # Ayni urun icinde tekrar eden sku / barkod
        seen_skus: set[str] = set()
        seen_barcodes: set[str] = set()
        for variant in plan.variants:
            if variant.sku in seen_skus:
                messages.error(f"sku urun icinde tekrar ediyor: {variant.sku!r}")
            seen_skus.add(variant.sku)
            barcode = variant.fields.get("barcode")
            if barcode:
                if barcode in seen_barcodes:
                    messages.error(f"barkod urun icinde tekrar ediyor: {barcode!r}")
                seen_barcodes.add(barcode)

        # Baska urunlerde kullanilan sku / barkod
        other_variants = ProductVariant.objects.select_related("product")
        if plan.existing is not None:
            other_variants = other_variants.exclude(product=plan.existing)

        for other in other_variants.filter(sku__in=seen_skus):
            messages.error(
                f"sku baska bir urunde kullaniliyor: {other.sku!r} "
                f"(urun: {other.product.slug})"
            )
        if seen_barcodes:
            for other in other_variants.filter(barcode__in=seen_barcodes):
                messages.error(
                    f"barkod baska bir urunde kullaniliyor: {other.barcode!r} "
                    f"(urun: {other.product.slug})"
                )

        # Sonuc durumu: kombinasyon benzersizligi ve tek varsayilan varyant
        final_state: dict[str, dict[str, Any]] = {}
        if plan.partial:
            for existing_variant in plan.existing.variants.all():
                final_state[existing_variant.sku] = {
                    **{
                        name: getattr(existing_variant, name)
                        for name in VARIANT_COMBINATION_FIELDS
                    },
                    "is_default": existing_variant.is_default,
                }

        for variant in plan.variants:
            state = final_state.get(variant.sku) or {
                **{name: VARIANT_DEFAULTS[name] for name in VARIANT_COMBINATION_FIELDS},
                "is_default": VARIANT_DEFAULTS["is_default"],
            }
            for name in (*VARIANT_COMBINATION_FIELDS, "is_default"):
                value = variant.fields.get(name)
                if value is not None:
                    state[name] = value
            final_state[variant.sku] = state

        combinations: dict[tuple, list[str]] = {}
        for sku, state in final_state.items():
            combination = tuple(state[name] for name in VARIANT_COMBINATION_FIELDS)
            combinations.setdefault(combination, []).append(sku)
        for combination, skus in combinations.items():
            if len(skus) > 1:
                described = " / ".join(part for part in combination if part) or "(bos)"
                messages.error(
                    f"Ayni varyant kombinasyonu birden fazla sku'da: "
                    f"{described} -> {', '.join(sorted(skus))}"
                )

        default_skus = sorted(
            sku for sku, state in final_state.items() if state["is_default"]
        )
        if len(default_skus) > 1:
            messages.error(
                "Birden fazla varsayilan varyant (is_default=true): "
                f"{', '.join(default_skus)}"
            )

    # --- Gorsel / highlight / kaynak ----------------------------------
    def _plan_media(
        self,
        plan: ItemPlan,
        item: dict[str, Any],
        messages: _ItemMessages,
    ) -> None:
        def as_list(key: str) -> list[Any]:
            value = item.get(key) or []
            if not isinstance(value, list):
                messages.error(f"{key} bir dizi olmali.")
                return []
            return value

        for position, raw in enumerate(as_list("images"), start=1):
            label = f"images[{position}]"
            if not isinstance(raw, dict):
                messages.error(f"{label}: nesne olmali.")
                continue
            image = self._clean(messages, clean_text, raw.get("image"), 100, f"{label}.image")
            if image is None:
                messages.warn(f"{label}: image yolu bos, kayit atlandi.")
                continue
            plan.images.append(
                {
                    "image": image,
                    "alt_text": self._clean(
                        messages, clean_text, raw.get("alt_text"), 180, f"{label}.alt_text"
                    ) or "",
                    "is_primary": bool(
                        self._clean(messages, clean_bool, raw.get("is_primary"), f"{label}.is_primary")
                    ),
                    "display_order": self._clean_order(messages, raw, label),
                }
            )

        raw_highlights = as_list("highlight_images")
        highlight_slugs = {
            raw.get("attribute_slug")
            for raw in raw_highlights
            if isinstance(raw, dict) and raw.get("attribute_slug")
        }
        highlight_attributes = {
            attribute.slug: attribute
            for attribute in Attribute.objects.filter(slug__in=highlight_slugs)
        }
        seen_highlight_slugs: set[str] = set()
        for position, raw in enumerate(raw_highlights, start=1):
            label = f"highlight_images[{position}]"
            if not isinstance(raw, dict):
                messages.error(f"{label}: nesne olmali.")
                continue
            attribute_slug = raw.get("attribute_slug")
            attribute = highlight_attributes.get(attribute_slug)
            if attribute is None:
                messages.error(f"{label}: ozellik bulunamadi: slug={attribute_slug}")
                continue
            if attribute_slug in seen_highlight_slugs:
                messages.error(f"{label}: ayni ozellik icin ikinci highlight: {attribute_slug}")
                continue
            seen_highlight_slugs.add(attribute_slug)
            image = self._clean(messages, clean_text, raw.get("image"), 100, f"{label}.image")
            if image is None:
                messages.warn(f"{label}: image yolu bos, kayit atlandi.")
                continue
            plan.highlight_images.append(
                (
                    attribute,
                    {
                        "image": image,
                        "title": self._clean(
                            messages, clean_text, raw.get("title"), 100, f"{label}.title"
                        ),
                        "description": self._clean(
                            messages, clean_text, raw.get("description"), None, f"{label}.description"
                        ),
                    },
                )
            )

        for position, raw in enumerate(as_list("resources"), start=1):
            label = f"resources[{position}]"
            if not isinstance(raw, dict):
                messages.error(f"{label}: nesne olmali.")
                continue
            file_path = self._clean(messages, clean_text, raw.get("file"), 100, f"{label}.file")
            if file_path is None:
                messages.warn(f"{label}: file yolu bos, kayit atlandi.")
                continue
            title = self._clean(messages, clean_text, raw.get("title"), 150, f"{label}.title")
            if title is None:
                messages.error(f"{label}: title zorunlu.")
                continue
            plan.resources.append(
                {
                    "title": title,
                    "file": file_path,
                    "display_order": self._clean_order(messages, raw, label),
                }
            )

    def _clean_order(self, messages: _ItemMessages, raw: dict[str, Any], label: str) -> int:
        try:
            value = clean_int(
                raw.get("display_order"), f"{label}.display_order", min_value=0
            )
        except ValueError as error:
            messages.error(str(error))
            return 0
        return value or 0

    def _warn_update_deletions(self, plan: ItemPlan, messages: _ItemMessages) -> None:
        product = plan.existing
        json_skus = {variant.sku for variant in plan.variants}
        json_images = {image["image"] for image in plan.images}
        json_highlights = {attribute.id for attribute, _ in plan.highlight_images}
        json_resources = {resource["file"] for resource in plan.resources}

        counts = {
            "varyant": product.variants.exclude(sku__in=json_skus).count(),
            "gorsel": sum(
                1 for image in product.images.all() if image.image.name not in json_images
            ),
            "one cikan ozellik gorseli": product.highlight_images.exclude(
                attribute_id__in=json_highlights
            ).count(),
            "kaynak": sum(
                1
                for resource in product.resources.all()
                if resource.file.name not in json_resources
            ),
        }
        removed = [f"{count} {kind}" for kind, count in counts.items() if count]
        if removed:
            messages.warn(
                "--update tam esitleme: JSON'da olmadigi icin SILINECEK: "
                f"{', '.join(removed)}. Admin'den eklenenleri korumak "
                "icin --merge kullanin."
            )

    # ------------------------------------------------------------------
    # Ozet
    # ------------------------------------------------------------------
    def _print_plan_summary(self, *, plans: list[ItemPlan], mode: str) -> None:
        for plan in plans:
            if plan.existing is None:
                action = "OLUSTURULACAK"
            elif mode == MODE_MERGE:
                action = "BIRLESTIRILECEK (merge: sadece dolu alanlar)"
            else:
                action = "GUNCELLENECEK (tam esitleme)"

            self.stdout.write(f"{plan.label} -> {action}")
            self.stdout.write(
                f"  ozellik: {len(plan.attributes)}, varyant: {len(plan.variants)}, "
                f"gorsel: {len(plan.images)}, one cikan: {len(plan.highlight_images)}, "
                f"kaynak: {len(plan.resources)}, etiket: {len(plan.tags)}"
            )

    # ------------------------------------------------------------------
    # Yazma -- sadece hata yoksa, transaction.atomic() icinde cagrilir.
    # ------------------------------------------------------------------
    def _create_pending_brands(self, plans: list[ItemPlan]) -> None:
        created: dict[str, Brand] = {}
        for plan in plans:
            brand_slug = plan.brand_slug_to_create
            if not brand_slug:
                continue
            if brand_slug not in created:
                created[brand_slug] = Brand.objects.create(
                    name=self._pending_brand_names[brand_slug],
                    slug=brand_slug,
                )
                self.stdout.write(
                    self.style.SUCCESS(
                        f"Marka olusturuldu: {created[brand_slug].name} "
                        f"(slug={brand_slug})"
                    )
                )
            plan.brand = created[brand_slug]

    def _apply_plan(self, plan: ItemPlan) -> Product:
        product = plan.existing or Product()
        product.slug = plan.slug

        if plan.partial:
            for field_name, value in plan.fields.items():
                if value is not None:
                    setattr(product, field_name, value)
            if plan.brand is not None:
                product.brand = plan.brand
            if plan.category is not None:
                product.category = plan.category
            if plan.vehicle_model is not None:
                product.vehicle_model = plan.vehicle_model
        else:
            for field_name, default in PRODUCT_DEFAULTS.items():
                value = plan.fields.get(field_name)
                setattr(product, field_name, default if value is None else value)
            product.brand = plan.brand
            product.category = plan.category
            product.vehicle_model = plan.vehicle_model

        product.save()

        if plan.partial:
            if plan.tags:
                product.tags.add(*plan.tags)
        else:
            product.tags.set(plan.tags)

        self._write_attributes(plan, product)
        self._write_variants(plan, product)
        self._write_media(plan, product)
        return product

    def _write_attributes(self, plan: ItemPlan, product: Product) -> None:
        rows = [
            ProductAttributeValue(product=product, attribute=attribute, value=value)
            for attribute, values in plan.attributes
            for value in values
        ]

        if plan.partial:
            # Sadece JSON'da verilen ozelliklerin degerleri degisir;
            # digerlerine dokunulmaz.
            ProductAttributeValue.objects.filter(
                product=product,
                attribute__in=[attribute for attribute, _ in plan.attributes],
            ).delete()
        else:
            ProductAttributeValue.objects.filter(product=product).delete()

        ProductAttributeValue.objects.bulk_create(rows)

    def _write_variants(self, plan: ItemPlan, product: Product) -> None:
        if not plan.partial:
            ProductVariant.objects.filter(product=product).delete()
            ProductVariant.objects.bulk_create(
                [
                    ProductVariant(
                        product=product,
                        sku=variant.sku,
                        **self._variant_values(variant),
                    )
                    for variant in plan.variants
                ]
            )
            return

        existing_by_sku = {variant.sku: variant for variant in product.variants.all()}
        for variant in plan.variants:
            target = existing_by_sku.get(variant.sku)
            if target is None:
                ProductVariant.objects.create(
                    product=product,
                    sku=variant.sku,
                    **self._variant_values(variant),
                )
                continue
            changed = False
            for field_name, value in variant.fields.items():
                if value is not None:
                    setattr(target, field_name, value)
                    changed = True
            if changed:
                target.save()

    def _variant_values(self, variant: VariantPlan) -> dict[str, Any]:
        values = dict(VARIANT_DEFAULTS)
        for field_name, value in variant.fields.items():
            if value is not None:
                values[field_name] = value
        return values

    def _write_media(self, plan: ItemPlan, product: Product) -> None:
        if not plan.partial:
            ProductImage.objects.filter(product=product).delete()
            ProductHighlightImage.objects.filter(product=product).delete()
            ProductResource.objects.filter(product=product).delete()

            ProductImage.objects.bulk_create(
                [ProductImage(product=product, **image) for image in plan.images]
            )
            ProductHighlightImage.objects.bulk_create(
                [
                    ProductHighlightImage(
                        product=product,
                        attribute=attribute,
                        image=data["image"],
                        title=data["title"] or "",
                        description=data["description"] or "",
                    )
                    for attribute, data in plan.highlight_images
                ]
            )
            ProductResource.objects.bulk_create(
                [ProductResource(product=product, **resource) for resource in plan.resources]
            )
            return

        # --merge: hicbir sey silinmez, sadece eksikler eklenir.
        existing_images = {image.image.name for image in product.images.all()}
        ProductImage.objects.bulk_create(
            [
                ProductImage(product=product, **image)
                for image in plan.images
                if image["image"] not in existing_images
            ]
        )

        existing_highlights = {
            highlight.attribute_id: highlight
            for highlight in product.highlight_images.all()
        }
        for attribute, data in plan.highlight_images:
            highlight = existing_highlights.get(attribute.id) or ProductHighlightImage(
                product=product,
                attribute=attribute,
            )
            highlight.image = data["image"]
            if data["title"] is not None:
                highlight.title = data["title"]
            if data["description"] is not None:
                highlight.description = data["description"]
            highlight.save()

        existing_resources = {resource.file.name for resource in product.resources.all()}
        ProductResource.objects.bulk_create(
            [
                ProductResource(product=product, **resource)
                for resource in plan.resources
                if resource["file"] not in existing_resources
            ]
        )

    # ------------------------------------------------------------------
    # Eksik ozellik raporu (uyari, hata degil)
    # ------------------------------------------------------------------
    def _report_missing_attributes(self, plans: list[ItemPlan]) -> None:
        for plan in plans:
            product = plan.product
            linked = list(
                CategoryAttribute.objects
                .filter(category=product.category)
                .select_related("attribute")
                .order_by("display_order", "attribute__name")
            )
            if not linked:
                continue

            filled = set(
                ProductAttributeValue.objects
                .filter(product=product)
                .exclude(value="")
                .values_list("attribute_id", flat=True)
            )
            missing = [link for link in linked if link.attribute_id not in filled]
            if not missing:
                continue

            required = [link.attribute.slug for link in missing if link.is_required]
            if required:
                self.stdout.write(
                    self.style.WARNING(
                        f"UYARI: {plan.label}: ZORUNLU ozellik(ler) bos: "
                        f"{', '.join(required)}"
                    )
                )
            self.stdout.write(
                self.style.WARNING(
                    f"UYARI: {plan.label}: kategoriye ({product.category.slug}) "
                    f"bagli {len(missing)}/{len(linked)} ozellik bos: "
                    f"{', '.join(link.attribute.slug for link in missing)}"
                )
            )
