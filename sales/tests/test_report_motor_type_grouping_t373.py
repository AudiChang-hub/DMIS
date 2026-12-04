"""T-373：車種分類改成「SQL 依原型號文字＋主檔車型名分組、Python 套同一份規則再合併」。

新做法必須和舊 CASE（classification_expression）逐筆一致：
- 規則類型：精確（exact）、文字開頭（prefix）、系列＋數字（numeric）、系列＋數字／-代碼（series），
  含精確例外優先、regex 特殊字元跳脫、停用規則、停用類別。
- 主檔名稱備援（T-321）：只有沒有匯入型號（無匯入快照或缺鍵）時才比主檔名稱；JSON null 是空字串，不備援。
- 邊界文字：空字串、空白、大小寫、前後空白、換行、None、JSON 數字。
圖卡結果與下鑽筆數以舊 CASE（CLASSIFY_IN_PYTHON=False）為對照逐項比對。
"""
import json
from datetime import date
from decimal import Decimal
from unittest import mock

from django.core.paginator import Paginator
from django.db import connection
from django.db.models import CharField, Value
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from sales.models import (LegacyImportBatch, LegacyImportRow, LegacySalesSnapshot, SalesOrder, VehicleColor,
                          VehicleModel)
from sales.reporting import engine
from sales.reporting.classification import (FALLBACK, classification_condition, classification_expression,
                                            classification_inputs, classifier, validate_snapshot)
from sales.reporting.models import ReportClassification
from sales.reporting.records import record_cells, record_context, record_queryset, visible_record_columns
from sales.reporting.views import initial_config
from sales.tests import test_reporting as fixtures


def category(cid, name, order, enabled=True):
    return {"id": cid, "name": name, "color": "#123456", "order": order, "enabled": enabled}


def rule(rid, match, text, cid, enabled=True):
    return {"id": rid, "match": match, "text": text, "category": cid, "enabled": enabled}


SNAPSHOT = validate_snapshot({
    "categories": [
        category("white", "白牌電車", 0), category("green", "綠牌電車", 1), category("scooter", "速克達", 2),
        category("gear", "擋車", 3), category("off", "停用類別", 4, enabled=False), category(FALLBACK, "其他", 99),
    ],
    "rules": [
        rule("r01", "exact", "EV062", "white"),
        rule("r02", "exact", "S2 ABS", "white"),
        rule("r03", "exact", "ez1", "green"),           # 大小寫敏感
        rule("r04", "exact", "UT125XZ", "gear"),        # 精確例外優先於 UT 系列
        rule("r05", "prefix", "Gogoro", "white"),
        rule("r06", "numeric", "UQ", "scooter"),
        rule("r07", "numeric", "UT", "scooter"),
        rule("r08", "series", "DS", "gear"),
        rule("r09", "series", "GSX", "gear"),
        rule("r10", "prefix", "A.B", "green"),          # . 要跳脫：AXB 不算
        rule("r11", "prefix", "JET+", "scooter"),       # + 要跳脫
        rule("r12", "exact", "EZZY", "green"),
        rule("r13", "exact", "VIVA", "green", enabled=False),
        rule("r14", "exact", "OFFCAT", "off"),          # 類別停用 → 其他
        rule("r15", "prefix", "宏佳騰", "white"),
        rule("r16", "prefix", "Many 1", "scooter"),     # 含空白
        rule("r17", "numeric", "EV07", "white"),
        rule("r18", "prefix", "EV", "white"),           # 同類別的長短規則
    ],
})

IMPORTED_TEXTS = [
    "", " ", "EV062", "ev062", " EV062", "EV062 ", "EV0621", "EV070", "EV07X", "EVX", "S2 ABS", "S2ABS", "s2 abs",
    "ez1", "EZ1", "UT125XZ", "UT125XZ ", "UT125", "UT", "UTX", "ut125", "UQ1", "UQ", "UQ-1", "DS250", "DS-X",
    "DS-x", "DS-", "DSX", "ds250", "GSX-R150", "GSX150", "GSXR", "Gogoro", "Gogoro 2 Delight", "gogoro", " Gogoro",
    "A.B", "AXB", "A.B9", "JET+S", "JETS", "JET", "宏佳騰 AI-1", "宏佳騰", "Many 110", "Many110", "VIVA", "OFFCAT",
    "EZZY", "X\nUQ1", "UQ1\nX", "其他", "%", "_",
]
# 系統新單：（主檔型號, 主檔車型名）
MASTER_PAIRS = [
    ("GE3GS", "EZZY"), ("GE3GS", "ezzy"), ("EV062", "EZZY"), ("", "EZZY"), ("", ""), ("XX", "UQ125"),
    ("XX", "OFFCAT"), ("XX", "Gogoro VIVA"), ("UT125XZ", "UQ1"), ("XX", " EZZY"), ("XX", "DS-1"), ("GE3GS", "VIVA"),
]


class MotorTypeGroupingFixture(TestCase):
    @classmethod
    def setUpTestData(cls):
        fixtures.ReportingTests.setUpTestData.__func__(cls)
        ReportClassification.objects.update_or_create(pk=1, defaults={
            "published": SNAPSHOT, "draft": SNAPSHOT, "version": 2, "published_version": 2})
        cls.batch = LegacyImportBatch.objects.create(import_type="operations", source_file="t373.xlsx",
            original_filename="t373.xlsx", file_sha256="e" * 64, file_size=0, uploaded_by="tester")
        cls.serial = 0
        cls.masters = {}
        for text in IMPORTED_TEXTS:
            cls.make(("GE3GS", "EZZY"), {"model_number": text})
        for pair in MASTER_PAIRS:
            cls.make(pair)
            cls.make(pair)
        cls.make(("GE3GS", "EZZY"), {"model_number": None})          # JSON null → 空字串，不備援
        cls.make(("GE3GS", "EZZY"), {})                              # 缺鍵 → 用主檔型號並備援
        cls.make(("XX", "UQ125"), {"dealer_name_raw": "甲車行"})     # 缺鍵 → 備援到速克達
        cls.make(("GE3GS", "EZZY"), {"model_number": 125})           # JSON 數字
        cls.make(("GE3GS", "EZZY"), {"model_number": "EV062"}, registered=False)
        cls.make(("XX", "UQ125"), None, registered=False)

    @classmethod
    def make(cls, master, mapped=None, registered=True):
        if master not in cls.masters:
            model = VehicleModel.objects.create(brand="SUZUKI", name=f"t373-{len(cls.masters)}",
                                                energy_type="electric" if len(cls.masters) % 2 else "gas")
            VehicleModel.objects.filter(pk=model.pk).update(model_number=master[0], name=master[1])
            cls.masters[master] = (model, VehicleColor.objects.create(vehicle_model=model, name="白"))
        model, color = cls.masters[master]
        cls.serial += 1
        month = cls.serial % 6 + 1
        source = cls.a if cls.serial % 2 else cls.b
        order = SalesOrder.objects.create(source_type="dealer", source=source,
            order_date=date(2026, month, 1), registration_date=date(2026, month, 10) if registered else None,
            registration_completed_at=timezone.now() if registered else None,
            owner_type="company", owner_name="測試車主", owner_id_number="83739807", owner_phone="0912345678",
            owner_address="測試地址", vehicle_model=model, color=color, vehicle_price=10000 + cls.serial * 1000 + (cls.serial % 3) * 333,
            actual_balance=0, calculated_balance=0, payment_type="cash", status="completed")
        if mapped is not None:
            row = LegacyImportRow.objects.create(batch=cls.batch, sheet_name="銷售", source_row=cls.serial,
                fingerprint=f"{cls.serial:064d}", action="create", mapped_data=mapped)
            LegacySalesSnapshot.objects.create(order=order, import_row=row)
        return order


class PythonClassifierEquivalenceTests(MotorTypeGroupingFixture):
    def rows(self, queryset, identifiers=False):
        old = classification_expression(SNAPSHOT, identifiers=identifiers, master_name_fallback=True)
        return list(classification_inputs(queryset).annotate(old=old)
                    .values_list("pk", "old", "report_source_model", "report_motor_master"))

    def test_every_order_classified_the_same_as_sql_case(self):
        for identifiers in (False, True):
            classify = classifier(SNAPSHOT, identifiers=identifiers)
            rows = self.rows(SalesOrder.objects.all(), identifiers)
            self.assertGreater(len(rows), 80)
            for pk, old, model, master in rows:
                with self.subTest(identifiers=identifiers, model=model, master=master):
                    self.assertEqual(classify(model, master), old)
        # 每一類都有被比到，避免規則寫錯卻全落「其他」也通過。
        self.assertEqual({row[1] for row in self.rows(SalesOrder.objects.all())},
                         {"白牌電車", "綠牌電車", "速克達", "擋車", "其他"})

    def test_master_name_fallback_only_without_imported_model(self):
        rows = {pk: (model, master) for pk, _, model, master in self.rows(SalesOrder.objects.all())}
        snapshots = dict(LegacySalesSnapshot.objects.values_list("order_id", "import_row__mapped_data"))
        for pk, (model, master) in rows.items():
            mapped = snapshots.get(pk)
            if mapped is None or "model_number" not in mapped:
                self.assertIsNotNone(master, pk)
            else:
                self.assertIsNone(master, pk)
        classify = classifier(SNAPSHOT)
        self.assertEqual(classify("GE3GS", "EZZY"), "綠牌電車")
        self.assertEqual(classify("GE3GS", None), "其他")
        self.assertEqual(classify("", None), "其他")
        self.assertEqual(classify("EV062", "UQ1"), "白牌電車")  # 型號比得到就不看名稱

    def test_null_and_blank_text(self):
        classify = classifier(SNAPSHOT)
        for text in (None, "", " ", "\t"):
            self.assertEqual(classify(text, None), "其他")
        queryset = classification_inputs(SalesOrder.objects.all()).annotate(
            report_source_model=Value(None, output_field=CharField()))
        old = classification_expression(SNAPSHOT, master_name_fallback=True)
        for pk, value, master in queryset.annotate(old=old).values_list("pk", "old", "report_motor_master"):
            self.assertEqual(classify(None, master), value)

    def test_without_master_fallback_matches_case(self):
        classify = classifier(SNAPSHOT)
        old = classification_expression(SNAPSHOT)
        for pk, value, model in classification_inputs(SalesOrder.objects.all()).annotate(old=old).values_list(
                "pk", "old", "report_source_model"):
            self.assertEqual(classify(model), value)

    def test_condition_selects_the_same_orders(self):
        queryset = classification_inputs(SalesOrder.objects.all())
        old = dict(queryset.annotate(old=classification_expression(SNAPSHOT, master_name_fallback=True)).values_list("pk", "old"))
        for value in ("白牌電車", "綠牌電車", "速克達", "擋車", "其他", "停用類別", "不存在"):
            with self.subTest(value=value):
                expected = {pk for pk, label in old.items() if label == value}
                found = set(queryset.filter(classification_condition(queryset, value, SNAPSHOT)).values_list("pk", flat=True))
                self.assertEqual(found, expected)
        # 子集合（例如再套月份）上一樣成立。
        subset = queryset.filter(registration_date__month__in=[1, 3])
        expected = {pk for pk in subset.values_list("pk", flat=True) if old[pk] == "其他"}
        self.assertEqual(set(subset.filter(classification_condition(subset, "其他", SNAPSHOT)).values_list("pk", flat=True)), expected)


def card(chart, dimension, sort="value", metric="count", **extra):
    return {"title": "t373", "chart": chart, "dimension": dimension, "metric": metric, "formula": "", "limit": 20,
            "sort": sort, **extra}


CARDS = [
    card("donut", "legacy_motor_type"),
    card("bar", "legacy_motor_type", "key"),
    card("bar", "legacy_motor_type", "key_desc"),
    card("bar", "legacy_motor_type", "value_asc", "sale_total"),
    card("bar", "legacy_motor_type", "value", "average_price"),
    card("bar", "legacy_motor_type", "value", "formula", formula="sale_total / count"),
    card("bar", "legacy_motor_type", "value", limit=2),
    card("bar", "legacy_motor_type", "value", "dealer_commission"),
    card("stacked", "month", "key_desc", series="legacy_motor_type", series_limit=2, series_other=False, series_sort="value"),
    card("stacked", "month", "key", series="legacy_motor_type", series_limit=2, series_other=True, series_sort="value"),
    card("stacked", "month", "key", series="legacy_motor_type", series_limit=10, series_other=False, series_sort="key"),
    card("stacked", "legacy_motor_type", "value", series="legacy_dealer", series_limit=10, series_other=False, series_sort="value"),
    card("stacked", "legacy_dealer", "value", series="legacy_motor_type", series_limit=3, series_other=True, series_sort="key_desc"),
    card("stacked", "legacy_motor_type", "key", series="month", series_limit=3, series_other=True, series_sort="value"),
]


class MotorTypeCardEquivalenceTests(MotorTypeGroupingFixture):
    def setUp(self):
        self.config = {**initial_config(), "include_undated": True, "cards": CARDS}

    def both(self, fn):
        new = fn()
        with mock.patch.object(engine, "CLASSIFY_IN_PYTHON", False):
            old = fn()
        return new, old

    def pks(self, card_, filters, key):
        return sorted(engine.drill_query(self.config, card_, filters, key).values_list("pk", flat=True))

    def assert_drills_equal(self, card_, filters, result):
        keys = ["__all__"] + [row["key"] for row in result["rows"]]
        keys += [segment["key"] for row in result["rows"] for segment in row.get("segments", [])]
        for key in keys:
            with self.subTest(card=card_, key=key):
                new, old = self.both(lambda: self.pks(card_, filters, key))
                self.assertEqual(new, old)
                if key.startswith(("c:", "v:")):
                    self.assertTrue(new, key)

    def test_card_results_identical_to_sql_case(self):
        for index, card_ in enumerate(CARDS):
            for filters in ({}, {"months": ["2026-01", "2026-02", "2026-03"]}):
                with self.subTest(index=index, filters=filters):
                    new, old = self.both(lambda: engine.card_result(self.config, card_, filters))
                    self.assertEqual(new, old)
                    self.assertTrue(new["rows"])
                    self.assert_drills_equal(card_, filters, new)
            full_new, full_old = self.both(lambda: engine.card_result(self.config, card_, {}, full_list=True))
            self.assertEqual(full_new, full_old)

    def test_focus_on_motor_type_filters_other_cards_the_same(self):
        result = engine.card_result(self.config, CARDS[0], {})
        stacked = engine.card_result(self.config, CARDS[8], {})
        groups = [row["key"] for row in result["rows"]][:2]
        segment = stacked["rows"][0]["segments"][0]["key"]
        for focus in ([{"card": 0, "group": groups, "grain": ""}], [{"card": 8, "group": segment, "grain": ""}]):
            filters = {"focus": json.dumps(focus)}
            for card_ in (CARDS[0], CARDS[8], CARDS[11]):
                with self.subTest(focus=focus, card=card_):
                    new, old = self.both(lambda: engine.card_result(self.config, card_, filters))
                    self.assertEqual(new, old)

    def test_grouped_queries_do_not_run_rule_regex_in_sql(self):
        for card_ in (CARDS[0], CARDS[10]):
            with CaptureQueriesContext(connection) as queries:
                result = engine.card_result(self.config, card_, {})
                keys = [row["key"] for row in result["rows"]]
                keys += [segment["key"] for row in result["rows"] for segment in row.get("segments", [])]
                for key in keys:
                    list(engine.drill_query(self.config, card_, {}, key).values_list("pk", flat=True))
            sql = "\n".join(query["sql"] for query in queries.captured_queries)
            # 規則的 regex（^GSX([0-9]|-[A-Z0-9])、^Gogoro）不再進 SQL；擋車改成型號文字 IN 清單。
            self.assertIn("'GSX-R150'", sql)
            self.assertNotIn("GSX([0-9]", sql)
            self.assertNotIn("^Gogoro", sql)

    def test_average_price_value_matches_exactly(self):
        new, old = self.both(lambda: engine.card_result(self.config, CARDS[4], {}))
        self.assertEqual([row["value"] for row in new["rows"]], [row["value"] for row in old["rows"]])
        self.assertTrue(all(Decimal(row["value"]) > 0 for row in new["rows"]))


class RecordPageByPkTests(MotorTypeGroupingFixture):
    COLUMNS = ["registration_date", "source", "model_number", "legacy_source_name", "legacy_energy",
               "legacy_sales_source", "legacy_dealer", "payment_confirmed", "total_received", "dealer_bonus"]

    def expected(self, config, filters, page):
        # get_page 超出範圍時回最後一頁，與明細分頁相同。
        orders = list(Paginator(list(record_queryset(config, filters)), 10).get_page(page))
        columns = visible_record_columns(config)
        return [(order.pk, [cell["value"] for cell in record_cells(order, columns, config["date_basis"])]) for order in orders]  # T-432 C-22：同畫面依報表日期

    def test_page_rows_same_as_full_queryset_slice(self):
        config = {**initial_config(), "include_undated": True, "records_columns": self.COLUMNS}
        for filters in ({}, {"legacy_energy": ["電車"]}, {"legacy_energy": ["油車"]}):
            for sort in ("", "model_number", "-legacy_source_name", "registration_date", "-total_received", "legacy_energy"):
                for page in (1, 2, 3):
                    with self.subTest(filters=filters, sort=sort, page=page):
                        scoped = {**filters, "records_sort": sort} if sort else filters
                        context = record_context(config, scoped, page)
                        rows = [(row["pk"], [cell["value"] for cell in row["cells"]]) for row in context["records_rows"]]
                        self.assertEqual(rows, self.expected(config, scoped, page))
                        self.assertEqual(context["records_page"].paginator.count, record_queryset(config, scoped).count())

    def test_page_fetches_only_page_rows(self):
        config = {**initial_config(), "include_undated": True, "records_columns": self.COLUMNS}
        with CaptureQueriesContext(connection) as queries:
            context = record_context(config, {"legacy_energy": ["電車"]}, 1)
        pks = [row["pk"] for row in context["records_rows"]]
        self.assertTrue(pks)
        wide = [query["sql"] for query in queries.captured_queries if "sales_vehiclecolor" in query["sql"]]
        self.assertTrue(wide)
        for sql in wide:
            self.assertIn(".\"id\" IN (", sql.replace("`", "\""))
