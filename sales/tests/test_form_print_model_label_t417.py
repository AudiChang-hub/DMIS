"""T-417（使用者 2026-12-04 選方案 A）：信封與套表列印列表的車型改印「車種（型號）」。

車種＝機種主檔名稱（沒有機種主檔用車型名稱），和報表中心 T-410 同口徑；
沒有型號、型號和車種相同、Excel 匯入對不到主檔的佔位車型都照舊只印一次。
電車交車確認表等其他套表仍印純型號；簽收單 T-419（使用者 2026-12-04 核准）起比照印「車種（型號）」。
"""
from datetime import date
from decimal import Decimal
from io import BytesIO

from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from pypdf import PdfReader

from sales.models import SalesOrder, VehicleModel, VehicleModelFamily
from sales.services import form_print, form_print_preview
from sales.tests import test_order_lifecycle as lifecycle
from sales.tests.test_form_print import docx_document, docx_text


def squash(text):
    return "".join((text or "").split())


class ModelLabelTests(TestCase):
    make_order = lifecycle.OrderLifecycleTests.make_order

    def setUp(self):
        lifecycle.OrderLifecycleTests.setUp(self)
        self.order, _vehicle = self.make_order(deposit=Decimal("5000"))

    def use_model(self, order=None, **fields):
        order = order or self.order
        model = VehicleModel.objects.create(**{
            "brand": "SUZUKI", "name": "76 Belt", "model_number": "EV076SZV", "model_year": 2026,
            "energy_type": VehicleModel.EnergyType.ELECTRIC, **fields,
        })
        SalesOrder.objects.filter(pk=order.pk).update(vehicle_model=model)
        return SalesOrder.objects.select_related("vehicle_model__family", "source", "color", "operations").get(pk=order.pk)

    def label(self, **fields):
        return form_print.form_values(self.use_model(**fields))["model_label"]

    def test_family_name_with_model_number(self):
        self.assertEqual(self.label(), "76 Belt（EV076SZV）")

    def test_renamed_family_name_is_used(self):
        order = self.use_model()
        VehicleModelFamily.objects.filter(pk=order.vehicle_model.family_id).update(name="76 Belt 皮帶版")
        order.vehicle_model.family.refresh_from_db()
        self.assertEqual(form_print.form_values(order)["model_label"], "76 Belt 皮帶版（EV076SZV）")

    def test_without_family_uses_model_name(self):
        order = self.use_model()
        VehicleModel.objects.filter(pk=order.vehicle_model_id).update(family=None)
        order = SalesOrder.objects.select_related("vehicle_model__family").get(pk=order.pk)
        self.assertEqual(form_print.form_values(order)["model_label"], "76 Belt（EV076SZV）")

    def test_kept_once_when_number_missing_or_same_as_name(self):
        self.assertEqual(self.label(model_number=""), "76 Belt")
        self.assertEqual(self.label(name="ev076szv", model_number="EV076SZV"), "ev076szv")
        self.assertEqual(self.label(name="SUI 125", model_number="SUI125"), "SUI 125")

    def test_legacy_placeholder_keeps_original_text(self):
        # legacy_import._placeholder_model：品牌「歷史資料」，名稱就是原始型號文字；空白時名稱「未辨識車型」、型號 UNKNOWN。
        self.assertEqual(self.label(brand="歷史資料", name="EV076SZV", model_number="EV076SZV", model_year=None), "EV076SZV")
        self.assertEqual(self.label(brand="歷史資料", name="未辨識車型", model_number="UNKNOWN", model_year=None), "UNKNOWN")

    def test_envelope_word_and_pdf_print_family_label(self):
        order = self.use_model()

        word = docx_text(docx_document(form_print.build_envelopes_docx([order])))
        pdf = PdfReader(BytesIO(form_print_preview.build_envelope_print_pdf([order]))).pages[0].extract_text()

        self.assertIn("車型：76 Belt（EV076SZV）", word)
        self.assertIn("車型：76Belt（EV076SZV）", squash(pdf))

    def test_receipt_prints_family_with_model_number(self):
        # T-419：簽收單「機種」改印「SUZUKI機車 76 Belt（EV076SZV）」；model_number 鍵仍是純型號。
        order = self.use_model()

        values = form_print.form_values(order)
        receipt = squash(PdfReader(BytesIO(form_print.build_forms_pdf(
            [form_print.PrintJob(order, "receipt")], today=date(2026, 12, 4)))).pages[0].extract_text())

        self.assertEqual(values["model_number"], "EV076SZV")
        self.assertIn("SUZUKI機車76Belt（EV076SZV）", receipt)

    def test_ev_delivery_keeps_pure_model_number(self):
        # T-419 只改簽收單：電車交車確認表「型號：」仍印純型號。
        order = self.use_model(brand="eReady", name="Fun", model_number="EV060L")
        self.assertTrue(form_print.ev_delivery_applies(order))

        sheet = squash(PdfReader(BytesIO(form_print.build_forms_pdf(
            [form_print.PrintJob(order, "ev_delivery")]))).pages[0].extract_text())

        self.assertIn("EV060L", sheet)
        self.assertNotIn("Fun（EV060L）", sheet)


class FormPrintListLabelTests(TestCase):
    make_order = lifecycle.OrderLifecycleTests.make_order

    def setUp(self):
        lifecycle.OrderLifecycleTests.setUp(self)
        self.client.force_login(self.user)

    def add_order(self, name, number):
        order, _vehicle = self.make_order(deposit=Decimal("5000"))
        model = VehicleModel.objects.create(brand="SUZUKI", name=name, model_number=number, model_year=2026,
                                            energy_type=VehicleModel.EnergyType.ELECTRIC)
        SalesOrder.objects.filter(pk=order.pk).update(vehicle_model=model)
        return order

    def test_list_shows_family_label_without_extra_queries_per_row(self):
        self.add_order("Fun", "EV060L")
        self.add_order("76 Belt", "EV076SZV")
        self.add_order("Run", "EV076S")

        with CaptureQueriesContext(connection) as queries:
            response = self.client.get(reverse("form_print"), {"tab": "all"})

        self.assertEqual(response.status_code, 200)
        # 機種主檔隨訂單清單一起 JOIN 取回，不會每列再查一次。
        family_lookups = [q["sql"] for q in queries.captured_queries
                          if 'FROM "sales_vehiclemodelfamily"' in q["sql"]]
        self.assertEqual(family_lookups, [])
        self.assertContains(response, "Fun（EV060L）")
        self.assertContains(response, "76 Belt（EV076SZV）")
        self.assertContains(response, 'data-vehicle="Run（EV076S）')
