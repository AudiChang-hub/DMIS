"""T-436：配件清單品名下方不再出現系統寫的備註（使用者 2026-12-04 選 A：清掉並停寫）。"""
import importlib

from django.apps import apps as django_apps
from django.test import TestCase

from sales.models import AccessoryProduct
from sales.tests import test_order_flow as flow

T179_NOTE = "T-179 依 bikecity 訂購表建立（2026-11-14）"


class CustomAccessoryNoteTests(TestCase):
    setUp = flow.OrderFlowTests.setUp
    make_order = flow.OrderFlowTests.make_order

    def test_auto_added_accessory_has_no_system_note(self):
        from sales.models import AccessoryLine
        from sales.services.accessory_catalog import learn_custom_accessories

        order = self.make_order()
        AccessoryLine.objects.create(order=order, name="假的行車紀錄器", line_type=AccessoryLine.LineType.PURCHASE,
                                     quantity=1, amount=1200, labor_fee=0)
        self.assertEqual(learn_custom_accessories(order, "測試人員"), ["假的行車紀錄器"])
        self.assertEqual(AccessoryProduct.objects.get(name="假的行車紀錄器").note, "")


class ClearSystemNoteMigrationTests(TestCase):
    def test_clears_only_system_notes(self):
        rows = {
            "假配件甲": (T179_NOTE, ""),
            "假配件乙": ("由訂單 S20261201-001 的「其他」配件自動加入（王小明，2026/12/01）", ""),
            "假配件丙": ("客人指定顏色", "客人指定顏色"),
            "假配件丁": ("由訂單 S1 的「其他」配件自動加入（王小明）。另外要記得", "由訂單 S1 的「其他」配件自動加入（王小明）。另外要記得"),
            "假配件戊": (T179_NOTE + " 已確認", T179_NOTE + " 已確認"),
            "假配件己": ("", ""),
        }
        for name, (note, _) in rows.items():
            AccessoryProduct.objects.create(name=name, sale_price=100, labor_fee=0, note=note)
        migration = importlib.import_module("sales.migrations.0235_t436_clear_accessory_system_notes")
        migration.clear_system_notes(django_apps, None)
        self.assertEqual({p.name: p.note for p in AccessoryProduct.objects.filter(name__in=rows)},
                         {name: after for name, (_, after) in rows.items()})
