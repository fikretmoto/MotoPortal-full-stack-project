import csv
import json
import tempfile
from decimal import Decimal
from io import StringIO
from pathlib import Path
from unittest.mock import ANY, MagicMock, patch

from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import IntegrityError
from django.test import SimpleTestCase, TestCase

from apps.catalog.management.commands.import_product_bundle import (
    Command as ImportBundleCommand,
)
from apps.catalog.models import (
    Attribute,
    AttributeGroup,
    AttributeOption,
    Brand,
    Category,
    CategoryAttribute,
    Product,
    ProductAttributeValue,
    ProductHighlightImage,
    ProductImage,
    ProductResource,
    ProductVariant,
    Tag,
    VehicleModel,
)

from rest_framework.test import APIClient
from rest_framework_simplejwt.tokens import RefreshToken

from apps.accounts.models import User
from apps.accounts.models import UserRole
class ImportProductsCommandTests(TestCase):
    def setUp(self) -> None:
        self.temp_files: list[Path] = []

        self.brand = Brand.objects.create(
            name="RKS",
            slug="rks",
            is_active=True,
        )
        self.category = Category.objects.create(
            name="Scooter",
            slug="scooter",
            is_active=True,
        )
        self.group = AttributeGroup.objects.create(
            name="Motor",
            slug="motor",
            display_order=10,
            is_active=True,
        )

        self.motor_hacmi = Attribute.objects.create(
            group=self.group,
            name="Motor Hacmi",
            slug="motor-hacmi",
            data_type=Attribute.DataType.INTEGER,
            unit="cc",
            display_order=10,
            is_active=True,
        )
        self.sanziman_tipi = Attribute.objects.create(
            group=self.group,
            name="Sanziman Tipi",
            slug="sanziman-tipi",
            data_type=Attribute.DataType.SINGLE_SELECT,
            display_order=20,
            is_active=True,
        )
        self.abs = Attribute.objects.create(
            group=self.group,
            name="ABS",
            slug="abs",
            data_type=Attribute.DataType.BOOLEAN,
            display_order=30,
            is_active=True,
        )

        AttributeOption.objects.create(
            attribute=self.sanziman_tipi,
            value="cvt",
            display_order=10,
            is_active=True,
        )
        AttributeOption.objects.create(
            attribute=self.sanziman_tipi,
            value="manuel",
            display_order=20,
            is_active=True,
        )

        CategoryAttribute.objects.create(
            category=self.category,
            attribute=self.motor_hacmi,
            is_required=True,
            display_order=10,
        )
        CategoryAttribute.objects.create(
            category=self.category,
            attribute=self.sanziman_tipi,
            is_required=False,
            display_order=20,
        )
        CategoryAttribute.objects.create(
            category=self.category,
            attribute=self.abs,
            is_required=False,
            display_order=30,
        )

    def tearDown(self) -> None:
        for path in self.temp_files:
            if path.exists():
                path.unlink()

    def write_csv(
        self,
        headers: list[str],
        rows: list[list[str]],
    ) -> Path:
        temp_file = tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            newline="",
            suffix=".csv",
            delete=False,
        )
        temp_file.close()

        path = Path(temp_file.name)
        self.temp_files.append(path)

        with path.open(
            "w",
            encoding="utf-8",
            newline="",
        ) as handle:
            writer = csv.writer(handle)
            writer.writerow(headers)
            writer.writerows(rows)

        return path

    def test_dry_run_validates_without_writing_database(self) -> None:
        csv_path = self.write_csv(
            headers=[
                "name",
                "slug",
                "brand_slug",
                "category_slug",
                "product_code",
                "price",
                "currency",
                "stock_status",
                "short_description",
                "description",
                "is_featured",
                "is_active",
                "motor-hacmi",
                "sanziman-tipi",
                "abs",
            ],
            rows=[
                [
                    "RKS Freccia 150",
                    "rks-freccia-150",
                    "rks",
                    "scooter",
                    "SKU-001",
                    "125000.50",
                    "TRY",
                    "in_stock",
                    "Kisa aciklama",
                    "Uzun aciklama",
                    "true",
                    "true",
                    "150",
                    "cvt",
                    "true",
                ],
            ],
        )

        stdout = StringIO()
        call_command(
            "import_products",
            str(csv_path),
            "--dry-run",
            stdout=stdout,
        )

        output = stdout.getvalue()
        self.assertIn("Total rows: 1", output)
        self.assertIn("Successful rows: 1", output)
        self.assertIn("Will create: 1", output)
        self.assertIn(
            "Dry run complete. No database changes were made.",
            output,
        )
        self.assertEqual(Product.objects.count(), 0)
        self.assertEqual(
            ProductAttributeValue.objects.count(),
            0,
        )

    def test_import_creates_product_and_missing_attribute_shells(self) -> None:
        csv_path = self.write_csv(
            headers=[
                "name",
                "slug",
                "brand_slug",
                "category_slug",
                "product_code",
                "price",
                "motor-hacmi",
                "sanziman-tipi",
            ],
            rows=[
                [
                    "RKS Freccia 150",
                    "rks-freccia-150",
                    "rks",
                    "scooter",
                    "SKU-001",
                    "125000.50",
                    "150",
                    "cvt",
                ],
            ],
        )

        stdout = StringIO()
        call_command(
            "import_products",
            str(csv_path),
            stdout=stdout,
        )

        product = Product.objects.get(
            slug="rks-freccia-150"
        )
        self.assertEqual(product.brand, self.brand)
        self.assertEqual(product.category, self.category)
        self.assertEqual(
            product.price,
            Decimal("125000.50"),
        )

        attribute_values = {
            value.attribute.slug: value.value
            for value in ProductAttributeValue.objects
            .filter(product=product)
            .select_related("attribute")
        }

        self.assertEqual(attribute_values["motor-hacmi"], "150")
        self.assertEqual(attribute_values["sanziman-tipi"], "cvt")
        self.assertEqual(attribute_values["abs"], "")
        self.assertIn(
            "Import completed successfully.",
            stdout.getvalue(),
        )

    def test_import_updates_existing_product_and_preserves_omitted_attribute(self) -> None:
        product = Product.objects.create(
            name="RKS Freccia 150",
            slug="rks-freccia-150",
            brand=self.brand,
            category=self.category,
            short_description="Eski aciklama",
            is_active=True,
        )
        ProductAttributeValue.objects.create(
            product=product,
            attribute=self.abs,
            value="true",
        )

        csv_path = self.write_csv(
            headers=[
                "name",
                "slug",
                "brand_slug",
                "category_slug",
                "price",
                "short_description",
                "motor-hacmi",
                "sanziman-tipi",
            ],
            rows=[
                [
                    "RKS Freccia 150",
                    "rks-freccia-150",
                    "rks",
                    "scooter",
                    "150000",
                    "Yeni aciklama",
                    "155",
                    "manuel",
                ],
            ],
        )

        call_command(
            "import_products",
            str(csv_path),
        )

        product.refresh_from_db()
        self.assertEqual(
            product.price,
            Decimal("150000"),
        )
        self.assertEqual(
            product.short_description,
            "Yeni aciklama",
        )

        attribute_values = {
            value.attribute.slug: value.value
            for value in ProductAttributeValue.objects
            .filter(product=product)
            .select_related("attribute")
        }

        self.assertEqual(attribute_values["abs"], "true")
        self.assertEqual(attribute_values["motor-hacmi"], "155")
        self.assertEqual(attribute_values["sanziman-tipi"], "manuel")

    def test_invalid_option_raises_error_and_rolls_back(self) -> None:
        csv_path = self.write_csv(
            headers=[
                "name",
                "slug",
                "brand_slug",
                "category_slug",
                "motor-hacmi",
                "sanziman-tipi",
            ],
            rows=[
                [
                    "RKS Freccia 150",
                    "rks-freccia-150",
                    "rks",
                    "scooter",
                    "150",
                    "rocket",
                ],
            ],
        )

        stderr = StringIO()
        with self.assertRaises(CommandError):
            call_command(
                "import_products",
                str(csv_path),
                stderr=stderr,
            )

        self.assertIn(
            "Invalid option for sanziman-tipi: rocket",
            stderr.getvalue(),
        )
        self.assertEqual(Product.objects.count(), 0)

    def test_required_attribute_missing_raises_error(self) -> None:
        csv_path = self.write_csv(
            headers=[
                "name",
                "slug",
                "brand_slug",
                "category_slug",
                "sanziman-tipi",
            ],
            rows=[
                [
                    "RKS Freccia 150",
                    "rks-freccia-150",
                    "rks",
                    "scooter",
                    "cvt",
                ],
            ],
        )

        stderr = StringIO()
        with self.assertRaises(CommandError):
            call_command(
                "import_products",
                str(csv_path),
                "--dry-run",
                stderr=stderr,
            )

        self.assertIn(
            "Required attribute missing: motor-hacmi",
            stderr.getvalue(),
        )
        self.assertEqual(Product.objects.count(), 0)


class GenerateProductsTemplateXlsxTests(TestCase):
    def setUp(self) -> None:
        self.temp_files: list[Path] = []
        self.motosiklet = Category.objects.create(
            name="Motosiklet",
            slug="motosiklet",
            is_active=True,
        )
        self.scooter = Category.objects.create(
            name="Scooter",
            slug="scooter",
            is_active=True,
        )
        self.group = AttributeGroup.objects.create(
            name="Teknik",
            slug="teknik",
            display_order=10,
            is_active=True,
        )
        self.yakit_sistemi = Attribute.objects.create(
            group=self.group,
            name="Yakit Sistemi",
            slug="yakit-sistemi",
            data_type=Attribute.DataType.SINGLE_SELECT,
            display_order=10,
            is_active=True,
        )
        self.model_yili = Attribute.objects.create(
            group=self.group,
            name="Model Yili",
            slug="model-yili",
            data_type=Attribute.DataType.SINGLE_SELECT,
            display_order=20,
            is_active=True,
        )
        self.renk = Attribute.objects.create(
            group=self.group,
            name="Renk",
            slug="renk",
            data_type=Attribute.DataType.SINGLE_SELECT,
            display_order=30,
            is_active=True,
        )
        self.quickshifter = Attribute.objects.create(
            group=self.group,
            name="Quickshifter",
            slug="quickshifter",
            data_type=Attribute.DataType.BOOLEAN,
            display_order=40,
            is_active=True,
        )

        for display_order, value in enumerate(
            ["benzin", "elektrik"],
            start=10,
        ):
            AttributeOption.objects.create(
                attribute=self.yakit_sistemi,
                value=value,
                display_order=display_order,
                is_active=True,
            )

        for display_order, value in enumerate(
            ["2025", "2026"],
            start=10,
        ):
            AttributeOption.objects.create(
                attribute=self.model_yili,
                value=value,
                display_order=display_order,
                is_active=True,
            )

        for display_order, value in enumerate(
            ["kirmizi", "siyah"],
            start=10,
        ):
            AttributeOption.objects.create(
                attribute=self.renk,
                value=value,
                display_order=display_order,
                is_active=True,
            )

        CategoryAttribute.objects.create(
            category=self.motosiklet,
            attribute=self.yakit_sistemi,
            display_order=10,
        )
        CategoryAttribute.objects.create(
            category=self.motosiklet,
            attribute=self.model_yili,
            display_order=20,
        )
        CategoryAttribute.objects.create(
            category=self.scooter,
            attribute=self.renk,
            display_order=10,
        )

    def tearDown(self) -> None:
        for path in self.temp_files:
            if path.exists():
                path.unlink()

    def write_csv(
        self,
        headers: list[str],
        rows: list[list[str]],
    ) -> Path:
        temp_file = tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            newline="",
            suffix=".csv",
            delete=False,
        )
        temp_file.close()

        path = Path(temp_file.name)
        self.temp_files.append(path)

        with path.open(
            "w",
            encoding="utf-8",
            newline="",
        ) as handle:
            writer = csv.writer(handle)
            writer.writerow(headers)
            writer.writerows(rows)

        return path

    def test_local_template_uses_only_selected_category_attributes(
        self,
    ) -> None:
        from scripts.generate_products_template_xlsx import (
            BASE_PRODUCT_HEADERS,
            load_template_definition_from_local,
        )

        headers, option_map = load_template_definition_from_local(
            "motosiklet"
        )

        self.assertEqual(
            headers,
            [
                *BASE_PRODUCT_HEADERS,
                "yakit-sistemi",
                "model-yili",
            ],
        )
        self.assertNotIn("quickshifter", headers)
        self.assertEqual(
            option_map,
            {
                "yakit-sistemi": [
                    "benzin",
                    "elektrik",
                ],
                "model-yili": [
                    "2025",
                    "2026",
                ],
            },
        )

    def test_sample_rows_filter_by_category_and_generated_headers(
        self,
    ) -> None:
        from scripts.generate_products_template_xlsx import (
            BASE_PRODUCT_HEADERS,
            load_sample_rows,
        )

        csv_path = self.write_csv(
            headers=[
                *BASE_PRODUCT_HEADERS,
                "quickshifter",
                "renk",
            ],
            rows=[
                [
                    "Scooter Ornek",
                    "scooter-ornek",
                    "rks",
                    "scooter",
                    "SKU-001",
                    "100000",
                    "TRY",
                    "in_stock",
                    "Kisa aciklama",
                    "Uzun aciklama",
                    "false",
                    "true",
                    "true",
                    "siyah",
                ],
                [
                    "Motosiklet Ornek",
                    "motosiklet-ornek",
                    "cfmoto",
                    "motosiklet",
                    "SKU-002",
                    "200000",
                    "TRY",
                    "pre_order",
                    "Baska kisa aciklama",
                    "Baska uzun aciklama",
                    "true",
                    "true",
                    "false",
                    "kirmizi",
                ],
            ],
        )

        rows = load_sample_rows(
            headers=[
                *BASE_PRODUCT_HEADERS,
                "renk",
            ],
            target_category_slug="scooter",
            path=csv_path,
        )

        self.assertEqual(
            rows,
            [[
                "Scooter Ornek",
                "scooter-ornek",
                "rks",
                "scooter",
                "SKU-001",
                "100000",
                "TRY",
                "in_stock",
                "Kisa aciklama",
                "Uzun aciklama",
                "false",
                "true",
                "siyah",
            ]],
        )

    def test_category_slug_env_is_used_for_local_templates(
        self,
    ) -> None:
        from scripts import generate_products_template_xlsx

        with patch.dict(
            "os.environ",
            {
                generate_products_template_xlsx.CATALOG_SOURCE_ENV:
                    "local",
                generate_products_template_xlsx.CATEGORY_SLUG_ENV:
                    "scooter",
            },
            clear=False,
        ):
            headers, option_map = (
                generate_products_template_xlsx
                .load_template_definition(
                    generate_products_template_xlsx
                    .get_target_category_slug()
                )
            )

        self.assertEqual(
            headers[-1],
            "renk",
        )
        self.assertEqual(
            headers,
            [
                *generate_products_template_xlsx
                .BASE_PRODUCT_HEADERS,
                "renk",
            ],
        )
        self.assertEqual(
            option_map,
            {
                "renk": [
                    "kirmizi",
                    "siyah",
                ],
            },
        )


class ReportProductionAttributeLinksCommandTests(
    SimpleTestCase
):
    def test_command_requires_production_database_url(
        self,
    ) -> None:
        from apps.catalog.management.commands import (
            report_production_attribute_links,
        )

        with patch.dict(
            "os.environ",
            {},
            clear=True,
        ):
            with self.assertRaisesMessage(
                CommandError,
                "PRODUCTS_TEMPLATE_PROD_DATABASE_URL is required.",
            ):
                (
                    report_production_attribute_links
                    .fetch_category_attribute_links(
                        "quickshifter"
                    )
                )

    def test_command_reports_links_with_read_only_connection(
        self,
    ) -> None:
        cursor = MagicMock()
        cursor.__enter__.return_value = cursor
        cursor.fetchall.return_value = [
            (
                41,
                "Quickshifter",
                "quickshifter",
                "Motosiklet",
                "motosiklet",
            ),
            (
                73,
                "Quickshifter",
                "quickshifter",
                "ATV",
                "atv",
            ),
        ]
        connection = MagicMock()
        connection.__enter__.return_value = connection
        connection.cursor.return_value = cursor

        with patch.dict(
            "os.environ",
            {
                "PRODUCTS_TEMPLATE_PROD_DATABASE_URL":
                    "postgres://readonly",
            },
            clear=False,
        ):
            with patch(
                "apps.catalog.management.commands."
                "report_production_attribute_links."
                "psycopg.connect",
                return_value=connection,
            ) as connect_mock:
                stdout = StringIO()
                call_command(
                    "report_production_attribute_links",
                    stdout=stdout,
                )

        output = stdout.getvalue()
        self.assertIn(
            "Attribute name: Quickshifter",
            output,
        )
        self.assertIn(
            "Attribute slug: quickshifter",
            output,
        )
        self.assertIn(
            "Category name: Motosiklet",
            output,
        )
        self.assertIn(
            "Category slug: motosiklet",
            output,
        )
        self.assertIn(
            "CategoryAttribute id: 41",
            output,
        )
        self.assertIn(
            "- motosiklet: linked (CategoryAttribute id: 41)",
            output,
        )
        self.assertIn(
            "- scooter: not linked",
            output,
        )

        connect_mock.assert_called_once_with(
            "postgres://readonly",
            autocommit=True,
        )
        self.assertEqual(
            cursor.execute.call_args_list[0].args,
            ("SET default_transaction_read_only = on",),
        )
        self.assertEqual(
            cursor.execute.call_args_list[1].args,
            ("BEGIN READ ONLY",),
        )
        self.assertIn(
            "WHERE attribute.slug = %s",
            cursor.execute.call_args_list[2].args[0],
        )
        self.assertEqual(
            cursor.execute.call_args_list[2].args[1],
            ["quickshifter"],
        )
        self.assertEqual(
            cursor.execute.call_args_list[-1].args,
            ("ROLLBACK",),
        )


class ProductCreateUpdateAuthTests(TestCase):
    def setUp(self) -> None:
        self.client = APIClient()

        self.brand = Brand.objects.create(
            name="Test Marka",
            slug="test-marka",
        )
        self.category = Category.objects.create(
            name="Motosiklet",
            slug="motosiklet",
        )

        self.user = User.objects.create_user(
            email="tester@motoportal.com",
            password="Str0ngPassw0rd!",
        )

        self.access_token = str(
            RefreshToken.for_user(self.user).access_token
        )

        self.create_url = "/api/products/create/"

        self.existing_product = Product.objects.create(
            name="Mevcut Ürün",
            slug="mevcut-urun",
            brand=self.brand,
            category=self.category,
            price="100000.00",
        )
        self.update_url = (
            f"/api/products/{self.existing_product.slug}/edit/"
        )

    def base_payload(self, slug):
        return {
            "name": "Yeni Ürün",
            "slug": slug,
            "brand": self.brand.id,
            "category": self.category.id,
            "price": "150000.00",
        }

    def test_create_without_authentication_returns_401(self):
        response = self.client.post(
            self.create_url,
            data=self.base_payload("yeni-urun-1"),
            format="json",
        )
        self.assertEqual(response.status_code, 401)

    def test_update_without_authentication_returns_401(self):
        response = self.client.patch(
            self.update_url,
            data={"name": "Güncellenmiş İsim"},
            format="json",
        )
        self.assertEqual(response.status_code, 401)

    def test_create_with_valid_token_succeeds(self):
        self.client.credentials(
            HTTP_AUTHORIZATION=f"Bearer {self.access_token}",
        )
        response = self.client.post(
            self.create_url,
            data=self.base_payload("yeni-urun-2"),
            format="json",
        )
        self.assertEqual(response.status_code, 201)

    def test_update_with_valid_token_succeeds(self):
        self.client.credentials(
            HTTP_AUTHORIZATION=f"Bearer {self.access_token}",
        )
        response = self.client.patch(
            self.update_url,
            data={"name": "Güncellenmiş İsim"},
            format="json",
        )
        self.assertEqual(response.status_code, 200)
        self.existing_product.refresh_from_db()
        self.assertEqual(
            self.existing_product.name,
            "Güncellenmiş İsim",
        )

class ProductRoleAuthorizationTests(TestCase):
    def setUp(self) -> None:
        self.client = APIClient()

        self.brand = Brand.objects.create(
            name="Rol Test Marka",
            slug="rol-test-marka",
        )
        self.category = Category.objects.create(
            name="Rol Test Kategori",
            slug="rol-test-kategori",
        )

        self.existing_product = Product.objects.create(
            name="Rol Test Ürün",
            slug="rol-test-urun",
            brand=self.brand,
            category=self.category,
            price="100000.00",
        )

        self.create_url = "/api/products/create/"
        self.update_url = (
            f"/api/products/{self.existing_product.slug}/edit/"
        )

        self.users_by_role = {
            role: User.objects.create_user(
                email=f"tester-{role}@motoportal.com",
                password="Str0ngPassw0rd!",
                role=role,
            )
            for role in (
                UserRole.SUPER_ADMIN,
                UserRole.ADMIN,
                UserRole.EDITOR,
                UserRole.DEALER,
                UserRole.CUSTOMER,
            )
        }

    def authenticate_as(self, role):
        user = self.users_by_role[role]
        access_token = str(
            RefreshToken.for_user(user).access_token
        )
        self.client.credentials(
            HTTP_AUTHORIZATION=f"Bearer {access_token}",
        )

    def create_payload(self, slug):
        return {
            "name": "Yeni Rol Testi Ürünü",
            "slug": slug,
            "brand": self.brand.id,
            "category": self.category.id,
            "price": "120000.00",
        }

    # 1. Anonymous -> create -> 401
    def test_anonymous_create_returns_401(self):
        response = self.client.post(
            self.create_url,
            data=self.create_payload("anon-create"),
            format="json",
        )
        self.assertEqual(response.status_code, 401)

    # 2. Anonymous -> update -> 401
    def test_anonymous_update_returns_401(self):
        response = self.client.patch(
            self.update_url,
            data={"name": "Anon Güncelleme"},
            format="json",
        )
        self.assertEqual(response.status_code, 401)

    # 3. customer -> create -> 403
    def test_customer_create_returns_403(self):
        self.authenticate_as(UserRole.CUSTOMER)
        response = self.client.post(
            self.create_url,
            data=self.create_payload("customer-create"),
            format="json",
        )
        self.assertEqual(response.status_code, 403)

    # 4. customer -> update -> 403
    def test_customer_update_returns_403(self):
        self.authenticate_as(UserRole.CUSTOMER)
        response = self.client.patch(
            self.update_url,
            data={"name": "Customer Güncelleme"},
            format="json",
        )
        self.assertEqual(response.status_code, 403)

    # 5 & 6. dealer -> create/update -> başarılı
    def test_dealer_create_succeeds(self):
        self.authenticate_as(UserRole.DEALER)
        response = self.client.post(
            self.create_url,
            data=self.create_payload("dealer-create"),
            format="json",
        )
        self.assertEqual(response.status_code, 201)

    def test_dealer_update_succeeds(self):
        self.authenticate_as(UserRole.DEALER)
        response = self.client.patch(
            self.update_url,
            data={"name": "Dealer Güncelleme"},
            format="json",
        )
        self.assertEqual(response.status_code, 200)

    # 7 & 8. editor -> create/update -> başarılı
    def test_editor_create_succeeds(self):
        self.authenticate_as(UserRole.EDITOR)
        response = self.client.post(
            self.create_url,
            data=self.create_payload("editor-create"),
            format="json",
        )
        self.assertEqual(response.status_code, 201)

    def test_editor_update_succeeds(self):
        self.authenticate_as(UserRole.EDITOR)
        response = self.client.patch(
            self.update_url,
            data={"name": "Editor Güncelleme"},
            format="json",
        )
        self.assertEqual(response.status_code, 200)

    # 9. admin -> create/update -> başarılı
    def test_admin_create_succeeds(self):
        self.authenticate_as(UserRole.ADMIN)
        response = self.client.post(
            self.create_url,
            data=self.create_payload("admin-create"),
            format="json",
        )
        self.assertEqual(response.status_code, 201)

    def test_admin_update_succeeds(self):
        self.authenticate_as(UserRole.ADMIN)
        response = self.client.patch(
            self.update_url,
            data={"name": "Admin Güncelleme"},
            format="json",
        )
        self.assertEqual(response.status_code, 200)

    # 10. super_admin -> create/update -> başarılı
    def test_super_admin_create_succeeds(self):
        self.authenticate_as(UserRole.SUPER_ADMIN)
        response = self.client.post(
            self.create_url,
            data=self.create_payload("super-admin-create"),
            format="json",
        )
        self.assertEqual(response.status_code, 201)

    def test_super_admin_update_succeeds(self):
        self.authenticate_as(UserRole.SUPER_ADMIN)
        response = self.client.patch(
            self.update_url,
            data={"name": "Super Admin Güncelleme"},
            format="json",
        )
        self.assertEqual(response.status_code, 200)


class ImportProductBundleCommandTests(TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)

        self.brand = Brand.objects.create(name="Ornek Marka", slug="ornek-marka")
        self.tasitlar = Category.objects.create(name="Taşıtlar", slug="tasitlar")
        self.motosiklet = Category.objects.create(
            name="Motosiklet", slug="motosiklet", parent=self.tasitlar
        )
        self.naked = Category.objects.create(
            name="Naked", slug="naked", parent=self.motosiklet
        )
        self.kask = Category.objects.create(name="Kask", slug="kask")
        self.vehicle_model = VehicleModel.objects.create(
            brand=self.brand, name="Blade 250", slug="blade-250"
        )
        self.tag = Tag.objects.create(name="Kampanyalı", slug="kampanyali")

        group = AttributeGroup.objects.create(name="Motor", slug="motor")

        def attribute(slug, data_type, options=()):
            created = Attribute.objects.create(
                group=group, name=slug, slug=slug, data_type=data_type
            )
            for order, value in enumerate(options):
                AttributeOption.objects.create(
                    attribute=created, value=value, display_order=order
                )
            return created

        self.motor_hacmi = attribute("motor-hacmi", Attribute.DataType.INTEGER)
        self.maksimum_guc = attribute("maksimum-guc", Attribute.DataType.DECIMAL)
        self.motor_tipi = attribute(
            "motor-tipi",
            Attribute.DataType.SINGLE_SELECT,
            ["Tek Silindir", "Paralel İkiz"],
        )
        self.renk = attribute(
            "renk", Attribute.DataType.MULTI_SELECT, ["Siyah", "Kırmızı"]
        )
        self.abs = attribute("abs", Attribute.DataType.BOOLEAN)
        self.on_lastik = attribute("on-lastik", Attribute.DataType.TEXT)
        self.sogutma = attribute(
            "sogutma-sistemi",
            Attribute.DataType.SINGLE_SELECT,
            ["Sıvı Soğutmalı"],
        )

        for linked in (
            self.motor_hacmi,
            self.maksimum_guc,
            self.motor_tipi,
            self.renk,
            self.abs,
            self.on_lastik,
        ):
            CategoryAttribute.objects.create(category=self.naked, attribute=linked)
        CategoryAttribute.objects.create(
            category=self.naked, attribute=self.sogutma, is_required=True
        )

    # --- yardımcılar ---------------------------------------------------
    def write_bundle(self, data, name="bundle.json") -> str:
        path = Path(self.temp_dir.name) / name
        path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        return str(path)

    def run_import(self, data, *args) -> str:
        out = StringIO()
        call_command(
            "import_product_bundle", self.write_bundle(data), *args, stdout=out
        )
        return out.getvalue()

    def run_import_expect_error(self, data, *args) -> str:
        out = StringIO()
        with self.assertRaises(CommandError):
            call_command(
                "import_product_bundle", self.write_bundle(data), *args, stdout=out
            )
        return out.getvalue()

    def motorcycle_item(self, **product_overrides):
        product = {
            "name": "Blade 250",
            "brand_slug": "ornek-marka",
            "category_slug": "naked",
            "vehicle_model": {"brand_slug": "ornek-marka", "slug": "blade-250"},
            "price": "189900.00",
            "currency": "TRY",
            "stock_status": "in_stock",
            "video_url": "https://cdn.example.com/blade.mp4",
            "description": "Aciklama",
        }
        product.update(product_overrides)
        return {
            "product": product,
            "tags": ["kampanyali"],
            "attributes": {
                "motor-hacmi": "249",
                "maksimum-guc": 26.5,
                "motor-tipi": "TEK SİLİNDİR",
                "renk": ["siyah", "KIRMIZI"],
                "abs": "evet",
                "on-lastik": "110/70-17",
            },
            "variants": [
                {
                    "sku": "BLD250-SYH",
                    "color": "Siyah",
                    "stock_quantity": 3,
                    "is_default": True,
                },
            ],
            "images": [],
            "highlight_images": [],
            "resources": [],
        }

    def v2(self, *items):
        return {"format_version": 2, "products": list(items)}

    def make_existing_product(self, slug="blade-250-mevcut") -> Product:
        product = Product.objects.create(
            name="Mevcut Blade",
            slug=slug,
            brand=self.brand,
            category=self.naked,
            price=Decimal("100000.00"),
            description="Admin aciklamasi",
        )
        ProductImage.objects.create(
            product=product, image="products/gallery/admin.jpg"
        )
        ProductVariant.objects.create(product=product, sku="ADMIN-SKU", color="Mavi")
        ProductResource.objects.create(
            product=product, title="Kilavuz", file="products/resources/kilavuz.pdf"
        )
        ProductHighlightImage.objects.create(
            product=product,
            attribute=self.motor_hacmi,
            image="products/highlights/motor.jpg",
        )
        ProductAttributeValue.objects.create(
            product=product, attribute=self.on_lastik, value="100/80-17"
        )
        ProductAttributeValue.objects.create(
            product=product, attribute=self.abs, value="false"
        )
        return product

    def values_of(self, product, attribute):
        return sorted(
            ProductAttributeValue.objects
            .filter(product=product, attribute=attribute)
            .values_list("value", flat=True)
        )

    # --- başarılı import -----------------------------------------------
    def test_v2_import_creates_product_with_auto_slug_and_tolerant_options(self):
        output = self.run_import(self.v2(self.motorcycle_item()))

        product = Product.objects.get(slug="ornek-marka-blade-250")
        self.assertEqual(product.video_url, "https://cdn.example.com/blade.mp4")
        self.assertEqual(product.vehicle_model, self.vehicle_model)
        self.assertEqual(product.price, Decimal("189900.00"))
        self.assertEqual(list(product.tags.all()), [self.tag])
        # Seçenekler AttributeOption'daki doğru yazımla kaydedilir.
        self.assertEqual(self.values_of(product, self.motor_tipi), ["Tek Silindir"])
        self.assertEqual(self.values_of(product, self.renk), ["Kırmızı", "Siyah"])
        self.assertEqual(self.values_of(product, self.abs), ["true"])
        self.assertEqual(self.values_of(product, self.motor_hacmi), ["249"])
        self.assertEqual(self.values_of(product, self.maksimum_guc), ["26.5"])
        self.assertEqual(product.variants.get().sku, "BLD250-SYH")
        # Kategoriye bağlı boş özellikler uyarı olarak raporlanır.
        self.assertIn("ZORUNLU ozellik(ler) bos: sogutma-sistemi", output)
        self.assertIn("1/7 ozellik bos: sogutma-sistemi", output)
        self.assertIn("Import tamamlandi: 1 urun.", output)

    def test_v1_export_import_roundtrip_keeps_video_url(self):
        self.run_import(self.v2(self.motorcycle_item(slug="blade-v1")))
        export_path = Path(self.temp_dir.name) / "export.json"
        call_command(
            "export_product_bundle",
            "blade-v1",
            "--output",
            str(export_path),
            stdout=StringIO(),
        )
        exported = json.loads(export_path.read_text(encoding="utf-8"))
        self.assertEqual(exported["format_version"], 1)
        self.assertEqual(
            exported["product"]["video_url"], "https://cdn.example.com/blade.mp4"
        )

        Product.objects.filter(slug="blade-v1").delete()
        call_command("import_product_bundle", str(export_path), stdout=StringIO())

        product = Product.objects.get(slug="blade-v1")
        self.assertEqual(product.video_url, "https://cdn.example.com/blade.mp4")
        self.assertEqual(self.values_of(product, self.renk), ["Kırmızı", "Siyah"])

    # --- doğrulama ve rollback -----------------------------------------
    def test_all_errors_are_collected_and_nothing_is_written(self):
        good = self.motorcycle_item(slug="iyi-urun")
        bad = self.motorcycle_item(slug="kotu-urun", currency="GBP")
        bad["attributes"]["motor-tipi"] = "Dort Zamanli"
        bad["attributes"]["motor-hacmi"] = "abc"
        bad["variants"] = [{"sku": "BLD250-SYH"}]  # dosya içinde tekrar

        output = self.run_import_expect_error(self.v2(good, bad))

        self.assertEqual(Product.objects.count(), 0)
        self.assertIn("HICBIR SEY YAZILMADI", output)
        self.assertIn(
            "gecersiz secenek 'Dort Zamanli'. Gecerli secenekler: "
            "Tek Silindir, Paralel İkiz",
            output,
        )
        self.assertIn("gecersiz tam sayi: 'abc'", output)
        self.assertIn("currency: gecersiz deger 'GBP'", output)
        self.assertIn(
            "Dosya icinde tekrar eden varyant sku'su: 'BLD250-SYH'", output
        )

    def test_database_error_during_write_rolls_back_whole_file(self):
        first = self.motorcycle_item(
            slug="ilk", brand_slug="yeni-marka", vehicle_model=None
        )
        second = self.motorcycle_item(slug="ikinci", vehicle_model=None)
        second["variants"] = [{"sku": "IKINCI-1"}]

        original = ImportBundleCommand._write_media
        calls = {"count": 0}

        def failing_write_media(command, plan, product):
            calls["count"] += 1
            if calls["count"] == 2:
                raise IntegrityError("simule edilen hata")
            return original(command, plan, product)

        with patch.object(ImportBundleCommand, "_write_media", failing_write_media):
            self.run_import_expect_error(self.v2(first, second), "--create-brands")

        self.assertEqual(calls["count"], 2)
        self.assertFalse(
            Product.objects.filter(slug__in=["ilk", "ikinci"]).exists()
        )
        self.assertFalse(Brand.objects.filter(slug="yeni-marka").exists())

    def test_dry_run_writes_then_rolls_back(self):
        item = self.motorcycle_item(
            slug="dry",
            brand_slug="yeni-marka",
            brand_name="Yeni Marka",
            vehicle_model=None,
        )
        output = self.run_import(self.v2(item), "--dry-run", "--create-brands")

        self.assertFalse(Product.objects.filter(slug="dry").exists())
        self.assertFalse(Brand.objects.filter(slug="yeni-marka").exists())
        self.assertIn("Marka olusturuldu: Yeni Marka", output)
        self.assertIn("ozellik bos: sogutma-sistemi", output)
        self.assertIn("transaction GERI ALINDI", output)

    def test_missing_brand_fails_without_flag_and_is_created_with_flag(self):
        item = self.motorcycle_item(
            slug="m", brand_slug="yok-marka", vehicle_model=None
        )
        output = self.run_import_expect_error(self.v2(item))
        self.assertIn("Marka bulunamadi: slug=yok-marka", output)

        self.run_import(self.v2(item), "--create-brands")
        brand = Brand.objects.get(slug="yok-marka")
        self.assertEqual(brand.name, "Yok Marka")
        self.assertEqual(Product.objects.get(slug="m").brand, brand)

    def test_missing_category_is_never_created(self):
        item = self.motorcycle_item(slug="c", category_slug="olmayan")
        output = self.run_import_expect_error(self.v2(item), "--create-brands")
        self.assertIn("Kategori bulunamadi: slug=olmayan", output)
        self.assertFalse(Category.objects.filter(slug="olmayan").exists())

    def test_vehicle_model_on_non_vehicle_category_fails(self):
        item = self.motorcycle_item(slug="kask-1", category_slug="kask")
        item["attributes"] = {}
        output = self.run_import_expect_error(self.v2(item))
        self.assertIn("sadece Tasitlar kategorisindeki", output)

    def test_attribute_not_linked_to_exact_category_fails(self):
        # Üst kategori (motosiklet) alt kategorinin (naked) özelliklerini
        # devralmaz: kategori kalıtımı yok.
        item = self.motorcycle_item(slug="mc", category_slug="motosiklet")
        output = self.run_import_expect_error(self.v2(item))
        self.assertIn(
            "Ozellik bu kategoriye bagli degil: category=motosiklet", output
        )

    def test_sku_and_product_code_used_by_other_product_fail(self):
        other = self.make_existing_product(slug="baska")
        other.product_code = "KOD-1"
        other.save()
        item = self.motorcycle_item(slug="yeni", product_code="KOD-1")
        item["variants"] = [{"sku": "ADMIN-SKU"}]

        output = self.run_import_expect_error(self.v2(item))
        self.assertIn("sku baska bir urunde kullaniliyor: 'ADMIN-SKU'", output)
        self.assertIn("product_code zaten baska bir urunde kullaniliyor", output)

    def test_multiple_default_variants_fail(self):
        item = self.motorcycle_item(slug="v")
        item["variants"] = [
            {"sku": "A", "color": "Siyah", "is_default": True},
            {"sku": "B", "color": "Kirmizi", "is_default": True},
        ]
        output = self.run_import_expect_error(self.v2(item))
        self.assertIn("Birden fazla varsayilan varyant", output)

    # --- tekrar import davranışı ---------------------------------------
    def test_existing_product_without_mode_flag_fails(self):
        self.make_existing_product()
        item = self.motorcycle_item(slug="blade-250-mevcut")
        output = self.run_import_expect_error(self.v2(item))
        self.assertIn("Urun zaten var", output)

    def test_auto_slug_collision_fails_even_with_update(self):
        self.make_existing_product(slug="ornek-marka-blade-250")
        output = self.run_import_expect_error(
            self.v2(self.motorcycle_item()), "--update"
        )
        self.assertIn("Otomatik uretilen slug zaten kullaniliyor", output)

    def test_update_fully_syncs_and_deletes_missing_children(self):
        product = self.make_existing_product()
        item = self.motorcycle_item(slug="blade-250-mevcut", description=None)

        output = self.run_import(self.v2(item), "--update")

        product.refresh_from_db()
        self.assertIn("SILINECEK", output)
        self.assertEqual(product.name, "Blade 250")
        self.assertEqual(product.description, "")
        self.assertEqual(
            list(product.variants.values_list("sku", flat=True)), ["BLD250-SYH"]
        )
        self.assertFalse(product.images.exists())
        self.assertFalse(product.resources.exists())
        self.assertFalse(product.highlight_images.exists())
        self.assertEqual(self.values_of(product, self.on_lastik), ["110/70-17"])

    def test_merge_updates_only_given_fields_and_never_deletes(self):
        product = self.make_existing_product()
        item = {
            "product": {
                "slug": "blade-250-mevcut",
                "price": "120000",
                "description": "",  # boş: dokunulmaz
                "video_url": "https://cdn.example.com/yeni.mp4",
            },
            "tags": ["kampanyali"],
            "attributes": {"motor-hacmi": 250, "abs": True},
            "variants": [
                {"sku": "ADMIN-SKU", "stock_quantity": 7},
                {"sku": "YENI-SKU", "color": "Siyah"},
            ],
            "images": [{"image": "products/gallery/yeni.jpg"}],
        }

        output = self.run_import(self.v2(item), "--merge")

        product.refresh_from_db()
        self.assertIn("BIRLESTIRILECEK", output)
        self.assertEqual(product.name, "Mevcut Blade")
        self.assertEqual(product.description, "Admin aciklamasi")
        self.assertEqual(product.price, Decimal("120000.00"))
        self.assertEqual(product.video_url, "https://cdn.example.com/yeni.mp4")
        self.assertEqual(product.category, self.naked)

        # Admin'den eklenen görsel, varyant, kaynak ve highlight duruyor.
        self.assertEqual(
            sorted(product.images.values_list("image", flat=True)),
            ["products/gallery/admin.jpg", "products/gallery/yeni.jpg"],
        )
        admin_variant = product.variants.get(sku="ADMIN-SKU")
        self.assertEqual(admin_variant.color, "Mavi")
        self.assertEqual(admin_variant.stock_quantity, 7)
        self.assertTrue(product.variants.filter(sku="YENI-SKU").exists())
        self.assertTrue(product.resources.filter(title="Kilavuz").exists())
        self.assertTrue(product.highlight_images.exists())

        # Verilmeyen özellik korunur, verilenler güncellenir.
        self.assertEqual(self.values_of(product, self.on_lastik), ["100/80-17"])
        self.assertEqual(self.values_of(product, self.motor_hacmi), ["250"])
        self.assertEqual(self.values_of(product, self.abs), ["true"])
        self.assertEqual(list(product.tags.all()), [self.tag])

    def test_merge_twice_does_not_duplicate_images(self):
        product = self.make_existing_product()
        item = {
            "product": {"slug": "blade-250-mevcut"},
            "images": [{"image": "products/gallery/admin.jpg"}],
        }
        self.run_import(self.v2(item), "--merge")
        self.run_import(self.v2(item), "--merge")
        self.assertEqual(product.images.count(), 1)

    def test_update_and_merge_are_mutually_exclusive(self):
        with self.assertRaises(CommandError):
            call_command(
                "import_product_bundle",
                self.write_bundle(self.v2(self.motorcycle_item())),
                "--update",
                "--merge",
                stdout=StringIO(),
                stderr=StringIO(),
            )