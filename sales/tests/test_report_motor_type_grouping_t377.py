"""T-377：雙維度資料表（summary_table）與盤點頁（stock_count）的車種分類，比照 T-373 改成
「SQL 只依原型號文字（＋主檔車型名）分組、Python 套同一份規則再合併」。

新舊做法互相比對（CLASSIFY_IN_PYTHON=True／False），不是只比寫死的期望值：
- 規則類型：精確、文字開頭、系列＋數字、系列＋數字／-代碼，含精確例外優先、regex 特殊字元、停用規則／類別
  （規則與型號文字沿用 T-373 的 SNAPSHOT／IMPORTED_TEXTS／MASTER_PAIRS）。
- 主檔名稱備援（T-321，只有訂單報表有；盤點依車型主檔型號，不備援）。
- 邊界文字：空字串、空白、大小寫、前後空白、換行、None、JSON 數字。
- 資料表：單維度＋附加指標、雙維度（車種在主欄或系列）、四種排序、顯示群數、完整清單、車色色碼、
  分類順序維度（年齡層、車型＋顏色）、台數獎金與傭金、平均（維持原 CASE）；每一列下鑽的訂單集合。
- 盤點：每個車型的分類、整份台數表（分區、分組、合計）逐欄一致。
"""
from datetime import date
from unittest import mock

from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.db import connection
from django.db.models import F
from django.test import TestCase, override_settings
from django.test.utils import CaptureQueriesContext

from sales.models import (DealerVolumeBonusAllocation, DealerVolumeBonusRule, DealerVolumeBonusSettlement,
                          OrderOperationsProfile, SalesOrder, Store, VehicleColor, VehicleInventory, VehicleModel)
from sales.reporting import engine
from sales.reporting.classification import classification_expression, classifier
from sales.reporting.views import initial_config
from sales.services.stock_count import build_stock_count
from sales.tests.test_report_motor_type_grouping_t373 import IMPORTED_TEXTS, SNAPSHOT, MotorTypeGroupingFixture


def table(dimension, sort="value", metric="count", **extra):
    return {"title": "t377", "chart": "table", "dimension": dimension, "metric": metric, "formula": "", "limit": 20,
            "sort": sort, **extra}


TABLES = [
    table("legacy_motor_type", "value", additional_metrics=["sale_total", "dealer_commission"]),
    table("legacy_motor_type", "key", additional_metrics=["sale_total"]),
    table("legacy_motor_type", "key_desc", "sale_total", additional_metrics=["count"]),
    table("legacy_motor_type", "value_asc", "sale_total", additional_metrics=["count", "dealer_bonus"]),
    table("legacy_motor_type", "value", "dealer_bonus"),
    table("legacy_motor_type", "value", "dealer_commission", additional_metrics=["dealer_bonus", "count"]),
    table("legacy_motor_type", "value", limit=2, additional_metrics=["sale_total"]),
    table("legacy_motor_type", "value", additional_metrics=["average_price"]),       # 平均：維持原 CASE
    table("legacy_motor_type", "value", "average_price", series="month"),             # 平均：維持原 CASE
    table("legacy_motor_type", "value", series="month"),
    table("legacy_motor_type", "key", "sale_total", series="legacy_dealer", additional_metrics=["count"]),
    table("legacy_motor_type", "key_desc", series="month", limit=3),
    table("legacy_motor_type", "value_asc", series="legacy_dealer"),
    table("month", "key", series="legacy_motor_type", additional_metrics=["sale_total", "dealer_commission"]),
    table("month", "key_desc", series="legacy_motor_type"),
    table("legacy_dealer", "value", "sale_total", series="legacy_motor_type", limit=4),
    table("legacy_dealer", "value_asc", series="legacy_motor_type", additional_metrics=["dealer_bonus"]),
    table("legacy_motor_type", "value", series="color"),                              # 色碼依該列另一維度範圍
    table("color", "key", series="legacy_motor_type"),
    table("legacy_motor_type", "key", series="age_group"),                            # 分類順序維度
    table("family_color", "key_desc", series="legacy_motor_type"),
    table("legacy_motor_type", "value", series="legacy_model"),
    table("legacy_model", "key", series="legacy_motor_type"),
]


class SummaryTableEquivalenceTests(MotorTypeGroupingFixture):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        orders = list(SalesOrder.objects.order_by("pk"))
        # 傭金：大部分訂單有收支資料（金額不同），少數刻意缺漏，讓「待補收支資料」也被比到。
        for index, order in enumerate(orders):
            if index % 11 == 5:
                OrderOperationsProfile.objects.filter(order=order).delete()
                continue
            OrderOperationsProfile.objects.get_or_create(order=order)
            OrderOperationsProfile.objects.filter(order=order).update(
                dealer_commission_expense=100 + index * 7, dealer_commission_base=99999,
                manual_financial_fields=["dealer_commission_expense"])
        # 台數獎金：一部分訂單有一到兩筆分配。
        for index, order in enumerate(orders[::4]):
            for amount in (50 + index, 30)[: 1 + index % 2]:
                rule = DealerVolumeBonusRule.objects.create(dealer=cls.a, brand="SUZUKI",
                    starts_on=date(2026, 9, 1), ends_on=date(2026, 9, 30))
                settlement = DealerVolumeBonusSettlement.objects.create(rule=rule, dealer=cls.a,
                    expected_amount=amount, actual_amount=amount, qualified_quantity=1)
                DealerVolumeBonusAllocation.objects.create(settlement=settlement, order=order, amount=amount)

    def setUp(self):
        self.config = {**initial_config(), "include_undated": True, "cards": TABLES}

    def both(self, fn):
        new = fn()
        with mock.patch.object(engine, "CLASSIFY_IN_PYTHON", False):
            old = fn()
        return new, old

    def pks(self, card_, filters, key):
        # SQLite 測資的 JSON 數字型號（125）編成鍵 "125" 後解不回原型號文字，新舊做法都拒絕；這裡比對兩邊回應相同。
        try:
            return sorted(engine.drill_query(self.config, card_, filters, key).values_list("pk", flat=True))
        except ValidationError as error:
            return ("error", error.messages)

    def test_table_results_identical_to_sql_case(self):
        for index, card_ in enumerate(TABLES):
            for filters in ({}, {"months": ["2026-01", "2026-02", "2026-03"]}):
                with self.subTest(index=index, filters=filters):
                    new, old = self.both(lambda: engine.card_result(self.config, card_, filters))
                    self.assertTrue(new.get("summary_table"))
                    self.assertEqual(new, old)
                    self.assertTrue(new["rows"])
            with self.subTest(index=index, full_list=True):
                new, old = self.both(lambda: engine.card_result(self.config, card_, {}, full_list=True))
                self.assertEqual(new, old)

    def test_every_row_drills_to_the_same_orders(self):
        for index, card_ in enumerate(TABLES):
            for filters in ({}, {"months": ["2026-02", "2026-04"]}):
                result = engine.card_result(self.config, card_, filters, full_list=True)
                for key in ["__all__"] + [row["key"] for row in result["rows"]]:
                    with self.subTest(index=index, filters=filters, key=key):
                        new, old = self.both(lambda: self.pks(card_, filters, key))
                        self.assertEqual(new, old)
                        if isinstance(new, tuple):
                            self.assertIn('"125"', key)
                            continue
                        self.assertTrue(new)
                        # 每列下鑽筆數與該列台數一致（新做法本身也自洽）。
                        row = next((row for row in result["rows"] if row["key"] == key), None)
                        if row is not None:
                            self.assertEqual(len(new), row["count"])

    def test_cells_use_merged_values(self):
        """合併後的加總確實是多個型號文字組加起來的（不是只取第一組）。"""
        result = engine.card_result(self.config, TABLES[1], {})
        totals = {row["label"]: row for row in result["rows"]}
        orders = classifier(SNAPSHOT)
        expected = {}
        from sales.reporting.classification import classification_inputs
        for model, master, price in classification_inputs(engine.base_query(self.config, {}, TABLES[1])).values_list(
                "report_source_model", "report_motor_master", "vehicle_price"):
            label = orders(model, master)
            count, total = expected.get(label, (0, 0))
            expected[label] = (count + 1, total + price)
        self.assertEqual({label: row["count"] for label, row in totals.items()},
                         {label: count for label, (count, _) in expected.items()})
        self.assertGreater(max(count for count, _ in expected.values()), 10)

    def test_grouped_table_does_not_run_rule_regex_in_sql(self):
        for card_ in (TABLES[0], TABLES[9], TABLES[13], TABLES[17]):
            with self.subTest(card=card_), CaptureQueriesContext(connection) as queries:
                result = engine.card_result(self.config, card_, {})
                for row in result["rows"]:
                    list(engine.drill_query(self.config, card_, {}, row["key"]).values_list("pk", flat=True))
            sql = "\n".join(query["sql"] for query in queries.captured_queries)
            self.assertNotIn("GSX([0-9]", sql)
            self.assertNotIn("^Gogoro", sql)

    def test_average_keeps_sql_case(self):
        with CaptureQueriesContext(connection) as queries:
            engine.card_result(self.config, TABLES[7], {})
        self.assertIn("^Gogoro", "\n".join(query["sql"] for query in queries.captured_queries))


    @override_settings(REPORT_CARD_CACHE_SECONDS=600)
    def test_cached_results_match_both_methods(self):
        """T-374 的圖卡快取包住資料表：兩種做法各自從空快取算一次再讀快取，結果都與不經快取相同。"""
        from sales.reporting.views import results
        config = {**self.config, "cards": TABLES[:4] + TABLES[9:11] + TABLES[13:14] + TABLES[17:18]}
        uncached = results(config, {})
        for flag in (True, False):
            with self.subTest(classify_in_python=flag), mock.patch.object(engine, "CLASSIFY_IN_PYTHON", flag):
                cache.clear()
                first = results(config, {}, report_id=9377)
                second = results(config, {}, report_id=9377)
                self.assertEqual(first, uncached)
                self.assertEqual(second, uncached)
        cache.clear()

    def test_cache_key_follows_program_hash(self):
        """正式站切換 CLASSIFY_IN_PYTHON 要改 engine.py，程式雜湊（get_app_version）跟著變，快取 key 不同，
        不會讀到另一種做法存下的結果。"""
        from sales.reporting import cache as report_cache
        parts = [self.config, {}, False]
        with mock.patch("config.app_version.get_app_version", return_value="aaaaaaaaaaaa"):
            before = report_cache._base("cards", 9377, parts)
        with mock.patch("config.app_version.get_app_version", return_value="bbbbbbbbbbbb"):
            after = report_cache._base("cards", 9377, parts)
        self.assertNotEqual(before, after)

class StockCountEquivalenceTests(MotorTypeGroupingFixture):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        store = Store.objects.create(name="t377 門市", code="T377")
        texts = IMPORTED_TEXTS + ["", "  ", "ez1", "EZ1", "UQ125", "uq125", "Ezzy", "EZZY", "GE3GS"]
        for index, text in enumerate(texts):
            brand = ("SUZUKI", "SYM", "eReady")[index % 3]
            model = VehicleModel.objects.create(brand=brand, name=f"t377-{index}", model_year=2026,
                                                energy_type="gas", active=index % 7 != 3)
            # model_number 原樣寫入（不經 save() 的正規化），才能比到前後空白、大小寫、換行。
            VehicleModel.objects.filter(pk=model.pk).update(model_number=text, name=("EZZY", "UQ125", f"t377-{index}")[index % 3])
            color = VehicleColor.objects.create(vehicle_model=model, name=("白", "黑")[index % 2])
            for count in range(index % 3):
                VehicleInventory.objects.create(vehicle_model=model, color=color, ownership_store=store,
                    location_store=store, status=VehicleInventory.Status.AVAILABLE, engine_number=f"T377-{index}-{count}")

    def both(self, fn):
        new = fn()
        with mock.patch.object(engine, "CLASSIFY_IN_PYTHON", False):
            old = fn()
        return new, old

    def test_every_vehicle_model_classified_the_same_as_sql_case(self):
        classify = classifier(SNAPSHOT)
        rows = list(VehicleModel.objects.annotate(report_source_model=F("model_number"))
                    .annotate(old=classification_expression(SNAPSHOT)).values_list("model_number", "old"))
        self.assertGreater(len(rows), 60)
        for model_number, old in rows:
            with self.subTest(model_number=model_number):
                self.assertEqual(classify(model_number), old)
        self.assertEqual({old for _, old in rows}, {"白牌電車", "綠牌電車", "速克達", "擋車", "其他"})

    def test_stock_count_identical_to_sql_case(self):
        for brand in ("", "SUZUKI", "sym", "不存在"):
            with self.subTest(brand=brand):
                new, old = self.both(lambda: build_stock_count(brand))
                self.assertEqual(new, old)
                self.assertTrue(new["blocks"])
        categories = {block.category for block in build_stock_count()["blocks"]}
        self.assertTrue({"白牌電車", "綠牌電車", "速克達", "擋車", "其他"} <= categories)

    def test_stock_count_does_not_run_rule_regex_in_sql(self):
        with CaptureQueriesContext(connection) as queries:
            build_stock_count()
        sql = "\n".join(query["sql"] for query in queries.captured_queries)
        self.assertNotIn("GSX([0-9]", sql)
        self.assertNotIn("^Gogoro", sql)
        with mock.patch.object(engine, "CLASSIFY_IN_PYTHON", False), CaptureQueriesContext(connection) as old:
            build_stock_count()
        self.assertIn("^Gogoro", "\n".join(query["sql"] for query in old.captured_queries))
        self.assertLessEqual(len(queries.captured_queries), len(old.captured_queries))
