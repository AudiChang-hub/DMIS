"""T-483（使用者 2026-12-09 選 B）：交車前確認區塊的內容包進 .section-body。

section-block 是無內距面板（UI 規範：文字內容包在 .section-body），原本說明文字、配件清單框、電動車的車控表單
直接放在面板裡，左右貼齊外框。這裡檢查三者都在 .delivery-prep 直屬的 .section-body 裡，與標題同一條左緣。
"""
from html.parser import HTMLParser

from django.contrib.auth import get_user_model
from django.urls import reverse

from sales.models import VehicleModel
from sales.tests.test_contract_ledger_t467 import LedgerFixtures

VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "source", "track", "wbr"}


class AncestryParser(HTMLParser):
    """記下每個元素的祖先鏈（tag 與 class），只看結構，不管內容。"""

    def __init__(self):
        super().__init__()
        self.stack, self.elements = [], []

    def handle_starttag(self, tag, attrs):
        node = (tag, set((dict(attrs).get("class") or "").split()))
        self.elements.append((node, list(self.stack)))
        if tag not in VOID:
            self.stack.append(node)

    def handle_endtag(self, tag):
        for i in range(len(self.stack) - 1, -1, -1):
            if self.stack[i][0] == tag:
                del self.stack[i:]
                return


class DeliveryPrepPaddingTests(LedgerFixtures):
    def setUp(self):
        super().setUp()
        self.client.force_login(get_user_model().objects.create_superuser("t483-root", password="test-only-483"))

    def prep_elements(self, order):
        page = self.client.get(reverse("order_detail", args=[order.pk])).content.decode()
        parser = AncestryParser()
        parser.feed(page)
        return parser.elements

    def assert_in_prep_body(self, elements, tag, css_class):
        """找到 .delivery-prep 裡的目標元素，確認它的祖先鏈是 section.delivery-prep > div.section-body > …。"""
        for (el_tag, classes), ancestors in elements:
            if el_tag != tag or css_class not in classes:
                continue
            prep = [i for i, (t, c) in enumerate(ancestors) if t == "section" and "delivery-prep" in c]
            if not prep:
                continue
            body = ancestors[prep[-1] + 1] if len(ancestors) > prep[-1] + 1 else None
            self.assertIsNotNone(body, f"{tag}.{css_class} 直接放在 .delivery-prep 裡")
            self.assertEqual(body[0], "div")
            self.assertIn("section-body", body[1], f"{tag}.{css_class} 不在 .delivery-prep 直屬的 .section-body 裡")
            return
        self.fail(f".delivery-prep 裡找不到 {tag}.{css_class}")

    def test_gas_order_note_and_accessories_are_inside_section_body(self):
        elements = self.prep_elements(self.cash_order())
        self.assert_in_prep_body(elements, "p", "muted")
        self.assert_in_prep_body(elements, "div", "delivery-accessories")

    def test_electric_order_form_is_inside_section_body(self):
        order = self.cash_order()
        VehicleModel.objects.filter(pk=order.vehicle_model_id).update(energy_type=VehicleModel.EnergyType.ELECTRIC)
        elements = self.prep_elements(order)
        self.assert_in_prep_body(elements, "p", "muted")
        self.assert_in_prep_body(elements, "div", "delivery-accessories")
        self.assert_in_prep_body(elements, "form", "operations-section-form")
