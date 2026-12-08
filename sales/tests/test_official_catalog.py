import io
import tempfile
from pathlib import Path
from unittest.mock import patch

from PIL import Image
from django.contrib.auth import get_user_model
from django.core.files.base import ContentFile
from django.test import TestCase, SimpleTestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from django.core.management import call_command

from sales.models import (
    Notification,
    OfficialCatalogCheck,
    OfficialCatalogModel,
    UserAccountAuditLog,
    VehicleBrand,
    VehicleColor,
    VehicleModel,
    VehiclePriceVersion,
)
from sales.services import official_catalog as service

# 測試網頁依官網版型自行撰寫，只保留解析會用到的結構。
SYM_LIST = """
<h3>125cc~150cc以下</h3>
<div class="box"><div class="new__box"><span class="new-label "> hot </span></div><div class="product__thumb"><a class="first__img" href="https://tw.sym-global.com/jetsl125"><img data-src="/storage/jetsl/AM526.webp" alt="類別"></a>
<div class="product__content"><h4><a> JET SL </a></h4></div></div>
<div class="product__thumb"><a class="first__img" href="https://tw.sym-global.com/4mica125"><img data-src="/storage/4mica/AM855.webp" alt="類別"></a>
<div class="product__content"><h4><a> 4MICA 125 </a></h4></div></div>
<h3>電動車</h3>
<div class="product__thumb"><a class="first__img" href="https://tw.sym-global.com/e-woo"><img data-src="/storage/ewoo/G326.webp" alt="類別"></a>
<div class="product__content"><h4><a> E-Woo </a></h4></div></div>
<a href="https://tw.sym-global.com/about">關於</a>
"""

SYM_TWO_VARIANTS = """
<div class="butline"><a class="stay">ABS</a><a>標準</a></div>
<div class="colorposition" id="colorposition"><div class="colorarea">
<div class="colorchose stay"><ul><li><div class="pic"><img src='/s/wp.webp' alt="x"></div><div class="text"> 珍珠白-白/銀 AM855 </div></li>
<li><div class="pic"><img src='/s/gb.webp' alt="x"></div><div class="text"> 消光灰-灰(消光)/黑 AM856 </div></li></ul></div>
<div class="colorchose "><ul><li><div class="pic"><img src='/s/bp.webp' alt="x"></div><div class="text"> 天空藍-藍/白 AM850 </div></li></ul></div>
</div></div>
<div class="motobike"><div class="motoslide">
<div class="picgroup stay"><div class="x"><img src="/s/125/AM855.webp" alt="2026 4MICA"><div class="angle360"></div></div><div class="x"><img src="/s/125/AM856.webp" alt="2026 4MICA"></div></div>
<div class="picgroup"><div class="x"><img src="/s/125/AM850.webp" alt="2026 4MICA"></div></div>
</div><div class="colorposition" id="mobile_colorposition"><div class="text"> 不應重複讀取 AM999 </div></div></div>
<div class="typeabscba"><div>2026 4MICA 125 ABS</div><div>2026 4MICA 125 標準</div></div><div id="changtp-next"></div>
<div class="formtable"><div class="onef"><div class="row"><div><div><span>排氣量</span> 124.6 CC </div></div><div><div><span>最大馬力</span> 7.1KW/7000rpm(9.6ps) </div></div></div></div>
<div class="onef"><div class="row"><div><div><span>排氣量</span> 124.6 CC </div></div></div></div></div>
<footer></footer>
"""

SUZUKI_LIST = """
<li><div><figure><img src="images/product/sui_125/b61_angle_01.jpg"></figure>
<h5 style="padding-bottom:10px;">SUI 125</h5><a href="product/sui_125/intro.html" class="btn">了解</a></div>
<div class="product-ribbon"><span>NEW</span></div></li>
<!-- <li><div><figure><img src="images/product/address-110/a.jpg"></figure>
<h5>Address 110</h5><a href="product/address-110/intro.html">了解</a></div></li> -->
<li><div><figure><img src="images/product/gsx-8r/ysf_angle_01.jpg"></figure>
<h5 style="padding-bottom:10px;">GSX-8R<br/></h5> <a href="product/gsx-8r/intro.html" target="_self">了解</a></div></li>
<li><div><figure><img src="images/ready.jpg"></figure><h5>eReady</h5><a href="https://www.eready.com.tw/">了解</a></div></li>
"""

SUZUKI_MODEL = """
<img src="../../images/product/sui_125/kv_sui-125.jpg" class="block">
<div id="color"><div class="color-slide"><div class="cycle-slideshow" data-x="1">
<img src="../../images/product/sui_125/b61_angle_04.jpg" alt="蘇打藍 (B61)" >
<!-- 2026-09-14 下架 <img src="../../images/product/sui_125/q08_angle_04.jpg" alt="泰奶紅 (Q08)" > -->
<img src="../../images/product/sui_125/w17_angle_04.jpg" alt="白 (W17) 26年式" >
</div></div>
<div class="color-pager"><img src="../../images/product/sui_125/color_b61.jpg"></div>
<p><strong class="price">NT.163,000元</strong> (不含牌險)</p>
</div>
<div id="spec"><table>
<tr><td colspan="2">排氣量</td><td>124 C.C.</td></tr>
<tr><td colspan="2">最大馬力</td><td>8.8PS / 7000 rpm</td></tr>
<tr><td rowspan="2">輪胎尺寸</td><td>(F)</td><td>100/90-10</td></tr>
<tr><td>(R)</td><td>100/90-10</td></tr>
</table></div>
<footer></footer>
"""


def png_file():
    data = io.BytesIO()
    Image.new("RGB", (8, 8), "white").save(data, "PNG")
    return ContentFile(data.getvalue(), name="official.png")


class OfficialCatalogParserTests(SimpleTestCase):
    def test_sym_list_keeps_product_cards_and_category(self):
        entries = service.parse_sym_list(SYM_LIST, "https://tw.sym-global.com/product")
        self.assertEqual([entry["slug"] for entry in entries], ["jetsl125", "4mica125", "e-woo"])
        self.assertEqual(entries[2]["category"], "電動車")
        self.assertEqual(entries[0]["image_url"], "https://tw.sym-global.com/storage/jetsl/AM526.webp")
        self.assertEqual([entry["official_label"] for entry in entries], ["HOT", "", ""])

    def test_sym_model_splits_variants_and_pairs_colors_with_images(self):
        listing = {"slug": "4mica125", "url": "https://tw.sym-global.com/4mica125", "name": "4MICA 125", "category": "125cc"}
        abs_entry, standard = service.parse_sym_model(SYM_TWO_VARIANTS, listing)
        self.assertEqual((abs_entry["source_key"], abs_entry["name"], abs_entry["year_hint"]), ("4mica125#1", "2026 4MICA 125 ABS", 2026))
        self.assertEqual([(c["stem"], c["code"]) for c in abs_entry["colors"]], [("珍珠白", "AM855"), ("消光灰", "AM856")])
        self.assertEqual(abs_entry["colors"][1]["image_url"], "https://tw.sym-global.com/s/125/AM856.webp")
        self.assertEqual((abs_entry["displacement_cc"], abs_entry["power"]), ("124.6", "7.1KW/7000rpm(9.6ps)"))
        self.assertEqual([c["code"] for c in standard["colors"]], ["AM850"])
        self.assertEqual(standard["variant"], "標準")

    def test_sym_model_rejects_color_image_count_mismatch(self):
        listing = {"slug": "x", "url": "https://tw.sym-global.com/x", "name": "X"}
        broken = SYM_TWO_VARIANTS.replace('<div class="x"><img src="/s/125/AM856.webp" alt="2026 4MICA"></div>', "")
        with self.assertRaises(service.OfficialCatalogError):
            service.parse_sym_model(broken, listing)

    def test_suzuki_list_skips_commented_and_external_cards(self):
        entries = service.parse_suzuki_list(SUZUKI_LIST, "https://www.suzukimotor.com.tw/products.html")
        self.assertEqual([(e["slug"], e["name"]) for e in entries], [("sui_125", "SUI 125"), ("gsx-8r", "GSX-8R")])
        self.assertEqual(entries[0]["url"], "https://www.suzukimotor.com.tw/product/sui_125/style_price.html")
        self.assertEqual([entry["official_label"] for entry in entries], ["NEW", ""])

    def test_suzuki_model_skips_commented_colors_and_reads_price(self):
        listing = {"slug": "sui_125", "url": "https://www.suzukimotor.com.tw/product/sui_125/style_price.html", "name": "SUI 125"}
        (entry,) = service.parse_suzuki_model(SUZUKI_MODEL, listing)
        self.assertEqual([(c["stem"], c["code"]) for c in entry["colors"]], [("蘇打藍", "B61"), ("白", "W17")])
        self.assertEqual(entry["colors"][0]["image_url"], "https://www.suzukimotor.com.tw/images/product/sui_125/b61_angle_04.jpg")
        self.assertEqual((entry["price"], entry["price_note"], entry["year_hint"]), (163000, "不含牌險", 2026))
        self.assertEqual(entry["displacement_cc"], "124")
        self.assertNotIn("(R)", entry["specs"])

    def test_suzuki_commented_price_is_not_read(self):
        listing = {"slug": "sui_125", "url": "https://www.suzukimotor.com.tw/product/sui_125/style_price.html", "name": "SUI 125"}
        hidden = SUZUKI_MODEL.replace('<p><strong class="price">NT.163,000元</strong> (不含牌險)</p>', "<!-- <p>NT.163,000元</p> -->")
        self.assertIsNone(service.parse_suzuki_model(hidden, listing)[0]["price"])

    def test_color_matching_requires_unique_pairs(self):
        class Color:
            def __init__(self, pk, name):
                self.pk, self.name = pk, name
        official = [
            {"name": "珍珠白-白/銀 AM855", "code": "AM855", "stem": "珍珠白", "image_url": "a"},
            {"name": "白 (QU2)", "code": "QU2", "stem": "白", "image_url": "b"},
            {"name": "白（彩繪版）", "code": "", "stem": "白", "image_url": "c"},
        ]
        matches = service.match_colors(official, [Color(1, "珍珠白"), Color(2, "白"), Color(3, "黑 AM855")])
        self.assertEqual(matches, {})  # 珍珠白與「黑 AM855」搶同一官網色、「白」對到兩色，皆不猜
        matches = service.match_colors(official, [Color(1, "珍珠白"), Color(4, "白 QU2")])
        self.assertEqual({pk: color["image_url"] for pk, color in matches.items()}, {1: "a", 4: "b"})

    class CodedColor:
        def __init__(self, pk, name, code=""):
            self.pk, self.name, self.code = pk, name, code

    def _matched(self, official, system):
        return {pk: color["image_url"] for pk, color in service.match_colors(official, system).items()}

    def test_duplicate_color_code_is_resolved_by_color_name(self):
        # T-446：Gixxer SF 250 官網的 YKV 同時用在「消光黑(YKV) 23年式」和「冷勁黑(YKV)」；色碼對到兩筆時再用色名區分。
        Color = self.CodedColor
        official = [service._suzuki_color("冷勁黑(YKV)", "a"), service._suzuki_color("消光黑(YKV) 23年式", "b"),
                    service._suzuki_color("珍珠白(YPA)", "c")]
        self.assertEqual(self._matched(official, [Color(1, "消光黑", "YKV")]), {1: "b"})
        self.assertEqual(self._matched(official, [Color(1, "消光黑", "YKV"), Color(2, "冷勁黑", "YKV")]), {1: "b", 2: "a"})

    def test_duplicate_color_code_without_unique_name_still_gives_up(self):
        Color = self.CodedColor
        official = [service._suzuki_color("冷勁黑(YKV)", "a"), service._suzuki_color("消光黑(YKV) 23年式", "b")]
        self.assertEqual(self._matched(official, [Color(1, "黑", "YKV")]), {})  # 色名一筆都對不上
        official.append(service._suzuki_color("消光黑(YKV)", "c"))
        self.assertEqual(self._matched(official, [Color(1, "消光黑", "YKV")]), {})  # 色名對上兩筆

    def test_unique_color_code_matches_regardless_of_name(self):
        Color = self.CodedColor
        official = [service._suzuki_color("冷勁黑(YKV)", "a"), service._suzuki_color("珍珠白(YPA)", "b")]
        self.assertEqual(self._matched(official, [Color(1, "黑", "YKV"), Color(2, "白", "YPA")]), {1: "a", 2: "b"})
        self.assertEqual(self._matched(official, [Color(1, "冷勁黑", "YZZ")]), {})  # 色碼不同，同名也不算

    def test_color_matching_without_codes_uses_name(self):
        Color = self.CodedColor
        official = [{"name": "淺棕", "code": "", "stem": "淺棕", "image_url": "a"},
                    {"name": "銀-黑", "code": "", "stem": "銀", "image_url": "b"}]
        self.assertEqual(self._matched(official, [Color(1, "淺棕"), Color(2, "銀"), Color(3, "白")]), {1: "a", 2: "b"})

    def test_color_matching_with_code_on_one_side_uses_name(self):
        Color = self.CodedColor
        official = [service._suzuki_color("冷勁黑(YKV)", "a"), {"name": "淺棕", "code": "", "stem": "淺棕", "image_url": "b"}]
        # 只有官網有色碼：色名或色名中的色碼對上即可
        self.assertEqual(self._matched(official, [Color(1, "冷勁黑")]), {1: "a"})
        self.assertEqual(self._matched(official, [Color(1, "黑 YKV")]), {1: "a"})
        # 只有系統有色碼：沿用色名
        self.assertEqual(self._matched(official, [Color(1, "淺棕", "AF531")]), {1: "b"})

    def _compared(self, official, system):
        class Color(self.CodedColor):
            active = True

            @property
            def label(self):
                return " ".join(part for part in (self.name, self.code) if part)

        class Model:
            model_number = ""
            colors = type("Colors", (), {"all": staticmethod(lambda: [Color(*args) for args in system])})

        rows = service.compare_with_model({"colors": official}, Model())["rows"][1:]
        return [(row["official"], row["system"], row["note"]) for row in rows]

    def test_compare_duplicate_color_code_is_resolved_by_color_name(self):
        # T-471：與 match_colors 一致，官網同一色碼出現多次時，卡片對照也先用色名區分，不再只取第一筆。
        official = [service._suzuki_color("冷勁黑(YKV)", "a"), service._suzuki_color("消光黑(YKV) 23年式", "b")]
        self.assertEqual(self._compared(official, [(1, "消光黑", "YKV")]),
                         [("冷勁黑 YKV", "", "系統沒有"), ("消光黑 YKV", "消光黑 YKV", "")])
        self.assertEqual(self._compared(official, [(1, "消光黑", "YKV"), (2, "冷勁黑", "YKV")]),
                         [("冷勁黑 YKV", "冷勁黑 YKV", ""), ("消光黑 YKV", "消光黑 YKV", "")])

    def test_compare_duplicate_color_code_without_unique_name_keeps_first(self):
        official = [service._suzuki_color("冷勁黑(YKV)", "a"), service._suzuki_color("消光黑(YKV) 23年式", "b")]
        expected = [("冷勁黑 YKV", "黑 YKV", ""), ("消光黑 YKV", "", "系統沒有")]
        self.assertEqual(self._compared(official, [(1, "黑", "YKV")]), expected)  # 色名一筆都對不上
        official.append(service._suzuki_color("消光黑(YKV)", "c"))
        self.assertEqual(self._compared(official, [(1, "消光黑", "YKV")]),  # 色名對上兩筆
                         [("冷勁黑 YKV", "消光黑 YKV", ""), ("消光黑 YKV", "", "系統沒有"), ("消光黑 YKV", "", "系統沒有")])

    def test_compare_unique_or_missing_color_codes_unchanged(self):
        official = [service._suzuki_color("冷勁黑(YKV)", "a"), service._suzuki_color("珍珠白(YPA)", "b")]
        self.assertEqual(self._compared(official, [(1, "黑", "YKV"), (2, "冷勁黑", "YZZ")]),
                         [("冷勁黑 YKV", "黑 YKV", ""), ("珍珠白 YPA", "", "系統沒有"), ("", "冷勁黑 YZZ", "官網沒有")])
        official = [{"name": "淺棕", "code": "", "stem": "淺棕", "image_url": "a"},
                    {"name": "銀-黑", "code": "", "stem": "銀", "image_url": "b"}]
        self.assertEqual(self._compared(official, [(1, "銀"), (2, "白")]),
                         [("淺棕", "", "系統沒有"), ("銀", "銀", ""), ("", "白", "官網沒有")])

    def test_suggestion_skips_same_name_with_other_displacement(self):
        class Model:
            def __init__(self, pk, name, cc, year=2026):
                self.pk, self.name, self.displacement_cc, self.model_year = pk, name, cc, year
        entry = {"name": "2026- 全新 JET SL+ TCS版", "displacement_cc": "158.0"}
        self.assertEqual(service.suggest_vehicle_models(entry, [Model(1, "JET SL", 125)]), [])
        entry = {"name": "2026-全新JET SL", "displacement_cc": "124.6"}
        self.assertEqual([m.pk for m in service.suggest_vehicle_models(entry, [Model(1, "JET SL", 125), Model(2, "JET SL", 125, 2027)])], [2, 1])

    def test_fetch_rejects_other_hosts_without_network(self):
        with self.assertRaises(service.OfficialCatalogError):
            service.fetch_image("https://evil.example.com/a.jpg", service.SOURCES["sym"]["hosts"])
        with self.assertRaises(service.OfficialCatalogError):
            service.fetch_page("http://tw.sym-global.com/product", service.SOURCES["sym"]["hosts"])


class OfficialCatalogCheckJobTests(TestCase):
    def pages(self, pages):
        def fake(url, hosts):
            value = pages[url]
            if isinstance(value, Exception):
                raise value
            return value
        return patch.object(service, "fetch_page", side_effect=fake)

    def run_check(self, brand, pages, fingerprint="etag-1"):
        check = OfficialCatalogCheck.objects.create(brand=brand)
        with self.pages(pages), patch.object(service, "REQUEST_DELAY", 0), patch.object(service, "FINGERPRINT_DELAY", 0), \
                patch.object(service, "fetch_image_fingerprint", return_value=fingerprint):
            service.run_official_catalog_check(check.pk)
        check.refresh_from_db()
        return check

    def test_check_records_entries_errors_and_missing(self):
        old = OfficialCatalogModel.objects.create(brand="sym", source_key="retired", source_url="https://tw.sym-global.com/retired",
                                                  name="舊車", data={}, content_hash="x")
        failed_before = OfficialCatalogModel.objects.create(brand="sym", source_key="e-woo", source_url="https://tw.sym-global.com/e-woo",
                                                            name="E-Woo", data={}, content_hash="y")
        check = self.run_check("sym", {
            "https://tw.sym-global.com/product": SYM_LIST,
            "https://tw.sym-global.com/jetsl125": SYM_TWO_VARIANTS,
            "https://tw.sym-global.com/4mica125": SYM_TWO_VARIANTS,
            "https://tw.sym-global.com/e-woo": service.OfficialCatalogError("官網回應 500。"),
        })
        self.assertEqual((check.status, check.pages_total, check.pages_done, check.entries_found, check.error_count), ("succeeded", 3, 3, 4, 1))
        self.assertIn("E-Woo：官網回應 500。", check.errors)
        self.assertTrue(OfficialCatalogModel.objects.filter(source_key="4mica125#2").exists())
        old.refresh_from_db(), failed_before.refresh_from_db()
        self.assertTrue(old.missing)
        self.assertFalse(failed_before.missing)  # 讀取失敗的頁面不判定下架

    def test_failed_page_only_protects_itself_from_missing(self):
        retired = OfficialCatalogModel.objects.create(brand="sym", source_key="retired", source_url="https://tw.sym-global.com/retired",
                                                      name="舊車", data={}, content_hash="x")
        self.run_check("sym", {
            "https://tw.sym-global.com/product": SYM_LIST,
            "https://tw.sym-global.com/jetsl125": service.OfficialCatalogError("官網回應 500。"),
            "https://tw.sym-global.com/4mica125": SYM_TWO_VARIANTS,
            "https://tw.sym-global.com/e-woo": SYM_TWO_VARIANTS,
        })
        retired.refresh_from_db()
        self.assertTrue(retired.missing)

    def scheduled_pages(self):
        return {"https://www.suzukimotor.com.tw/products.html": SUZUKI_LIST,
                "https://www.suzukimotor.com.tw/product/sui_125/style_price.html": SUZUKI_MODEL,
                "https://www.suzukimotor.com.tw/product/gsx-8r/style_price.html": SUZUKI_MODEL.replace("sui_125", "gsx-8r")}

    def call_scheduled(self, pages, fingerprint="etag-1"):
        with self.pages(pages), patch.object(service, "REQUEST_DELAY", 0), patch.object(service, "FINGERPRINT_DELAY", 0), \
                patch.object(service, "fetch_image_fingerprint", return_value=fingerprint), \
                self.captureOnCommitCallbacks(execute=True):
            call_command("check_official_catalog", "--brand", "suzuki", stdout=io.StringIO())

    def test_scheduled_check_notifies_admin_only_for_news_and_changes(self):
        admin = get_user_model().objects.create_superuser("admin", password="Official-weekly-test-71!")
        pages = self.scheduled_pages()
        self.call_scheduled(pages)
        (notice,) = Notification.objects.filter(recipient=admin, event_key="official_catalog_check")
        self.assertIn("2 款新出現", notice.title)
        self.assertIn("SUI 125", notice.body)
        # T-202：「選車展示管理」頁已不存在，通知要指到實際的入口
        self.assertIn("請到 資料維護區 → 原廠車型比對 查看並確認", notice.body)
        self.assertNotIn("選車展示管理", notice.body)
        check = OfficialCatalogCheck.objects.get()
        self.assertIsNone(check.requested_by)
        self.call_scheduled(pages)  # 沒有變化不通知
        self.assertEqual(Notification.objects.filter(event_key="official_catalog_check").count(), 1)
        link = OfficialCatalogModel.objects.get(source_key="sui_125")
        link.vehicle_model = VehicleModel.objects.create(brand="SUZUKI", name="SUI 125", energy_type="gas", displacement_cc=124)
        link.acknowledged_data, link.acknowledged_hash = link.data, link.content_hash
        link.save()
        self.call_scheduled(pages, fingerprint="etag-2")  # 同檔名換照片
        latest = Notification.objects.filter(event_key="official_catalog_check").first()
        self.assertIn("1 款有變動", latest.title)
        self.assertIn("有變動：SUI 125", latest.body)

    def test_scheduled_check_skips_running_and_reports_failure(self):
        OfficialCatalogCheck.objects.create(brand="suzuki", status="running")
        with patch.object(service, "run_official_catalog_check") as run:
            call_command("check_official_catalog", "--brand", "suzuki", stdout=io.StringIO())
        run.assert_not_called()
        OfficialCatalogCheck.objects.update(status="failed")
        with self.assertRaises(Exception):
            self.call_scheduled({"https://www.suzukimotor.com.tw/products.html": "<html>改版</html>"})

    def test_list_failure_writes_nothing(self):
        check = self.run_check("suzuki", {"https://www.suzukimotor.com.tw/products.html": "<html>改版</html>"})
        self.assertEqual(check.status, "failed")
        self.assertFalse(OfficialCatalogModel.objects.exists())

    def test_rerun_detects_changes_against_acknowledged_content(self):
        pages = {"https://www.suzukimotor.com.tw/products.html": SUZUKI_LIST,
                 "https://www.suzukimotor.com.tw/product/sui_125/style_price.html": SUZUKI_MODEL,
                 "https://www.suzukimotor.com.tw/product/gsx-8r/style_price.html": SUZUKI_MODEL.replace("sui_125", "gsx-8r")}
        self.run_check("suzuki", pages)
        link = OfficialCatalogModel.objects.get(source_key="sui_125")
        link.vehicle_model = VehicleModel.objects.create(brand="SUZUKI", name="SUI 125", energy_type="gas", displacement_cc=124)
        link.acknowledged_data, link.acknowledged_hash = link.data, link.content_hash
        link.save()
        self.run_check("suzuki", pages)
        link.refresh_from_db()
        self.assertFalse(link.has_changes)
        pages["https://www.suzukimotor.com.tw/product/sui_125/style_price.html"] = SUZUKI_MODEL.replace("163,000", "165,000")
        self.run_check("suzuki", pages)
        link.refresh_from_db()
        self.assertTrue(link.has_changes)
        self.assertIn("建議售價：163000 → 165000", service.describe_changes(link.acknowledged_data, link.data))

    def test_same_image_url_with_new_file_counts_as_change(self):
        """長年車款改外觀時官網常沿用同名同網址，只能靠圖片版本標記判斷。"""
        pages = {"https://www.suzukimotor.com.tw/products.html": SUZUKI_LIST,
                 "https://www.suzukimotor.com.tw/product/sui_125/style_price.html": SUZUKI_MODEL,
                 "https://www.suzukimotor.com.tw/product/gsx-8r/style_price.html": SUZUKI_MODEL.replace("sui_125", "gsx-8r")}
        self.run_check("suzuki", pages)
        link = OfficialCatalogModel.objects.get(source_key="sui_125")
        link.vehicle_model = VehicleModel.objects.create(brand="SUZUKI", name="SUI 125", energy_type="gas", displacement_cc=124)
        link.acknowledged_data, link.acknowledged_hash = link.data, link.content_hash
        link.save()
        self.run_check("suzuki", pages, fingerprint="")  # 取不到標記時不下結論
        link.refresh_from_db()
        self.assertTrue(link.has_changes)  # 雜湊不同，但差異說明不誤報換圖
        self.assertFalse(any("圖片更換" in change for change in service.describe_changes(link.acknowledged_data, link.data)))
        link.acknowledged_data, link.acknowledged_hash = link.data, link.content_hash
        link.save()
        self.run_check("suzuki", pages, fingerprint="etag-1")
        link.refresh_from_db()
        OfficialCatalogModel.objects.filter(pk=link.pk).update(acknowledged_data=link.data, acknowledged_hash=link.content_hash)
        self.run_check("suzuki", pages, fingerprint="etag-2")
        link.refresh_from_db()
        self.assertTrue(link.has_changes)
        changes = service.describe_changes(link.acknowledged_data, link.data)
        self.assertIn("車色圖片更換（可能改款或改外觀）：蘇打藍 (B61)、白 (W17) 26年式", changes)
        self.assertIn("官網主圖更換", changes)

    def test_spec_change_is_described(self):
        before = {"specs": {"煞車形式": "鼓煞", "排氣量": "124 C.C."}, "colors": []}
        after = {"specs": {"煞車形式": "碟煞", "排氣量": "124 C.C.", "油箱容量": "5.5L"}, "colors": []}
        self.assertEqual(service.describe_changes(before, after), ["規格變更：煞車形式：鼓煞 → 碟煞；油箱容量：— → 5.5L"])


@override_settings(MEDIA_ROOT=tempfile.mkdtemp())
class OfficialCatalogViewTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.root = get_user_model().objects.create_superuser("admin", password="Official-catalog-test-51!")
        cls.staff = get_user_model().objects.create_user("clerk", password="Official-catalog-test-52!")
        cls.model = VehicleModel.objects.create(brand="SUZUKI", name="SUI 125", model_number="UQ125", model_year=2026,
                                                energy_type="gas", displacement_cc=124)
        cls.blue = VehicleColor.objects.create(vehicle_model=cls.model, name="蘇打藍")
        cls.white = VehicleColor.objects.create(vehicle_model=cls.model, name="白")
        cls.other_brand = VehicleModel.objects.create(brand="SYM", name="SUI 125", energy_type="gas", displacement_cc=125)
        listing = {"slug": "sui_125", "url": "https://www.suzukimotor.com.tw/product/sui_125/style_price.html", "name": "SUI 125"}
        (entry,) = service.parse_suzuki_model(SUZUKI_MODEL, listing)
        cls.link = OfficialCatalogModel.objects.create(brand="suzuki", source_key="sui_125", source_url=listing["url"], name="SUI 125",
                                                       data=entry, content_hash=service.content_hash(entry))
        VehiclePriceVersion.objects.create(vehicle_model=cls.model, suggested_price=160000, effective_from=timezone.localdate())

    def setUp(self):
        self.client.force_login(self.root)
        self.url = reverse("official_catalog")

    def test_only_root_can_open_or_post(self):
        self.client.force_login(self.staff)
        self.assertEqual(self.client.get(self.url).status_code, 403)
        self.assertEqual(self.client.post(reverse("official_catalog_link", args=[self.link.pk]), {"vehicle_model": self.model.pk}).status_code, 403)

    def test_pending_suggests_same_brand_model(self):
        response = self.client.get(self.url, {"brand": "suzuki"})
        self.assertEqual(response.status_code, 200)
        (row,) = response.context["rows"]
        self.assertEqual(row["suggested"], self.model.pk)
        self.assertNotIn(self.other_brand, response.context["candidates"])

    def test_link_rejects_other_brand_and_duplicate(self):
        post = reverse("official_catalog_link", args=[self.link.pk])
        self.client.post(post, {"vehicle_model": self.other_brand.pk})
        self.link.refresh_from_db()
        self.assertIsNone(self.link.vehicle_model)
        self.client.post(post, {"vehicle_model": self.model.pk})
        self.link.refresh_from_db()
        self.assertEqual((self.link.vehicle_model, self.link.acknowledged_hash), (self.model, self.link.content_hash))
        second = OfficialCatalogModel.objects.create(brand="suzuki", source_key="dup", source_url=self.link.source_url,
                                                     name="重複", data={}, content_hash="z")
        response = self.client.post(reverse("official_catalog_link", args=[second.pk]), {"vehicle_model": self.model.pk}, follow=True)
        self.assertContains(response, "已對應其他官網車型")

    def test_fill_images_only_blank_colors_without_touching_master_data(self):
        self.link.vehicle_model = self.model
        self.link.save()
        self.white.catalog_image.save("keep.png", png_file())
        before = VehicleModel.objects.filter(pk=self.model.pk).values().get()
        response = self.client.get(self.url, {"brand": "suzuki", "tab": "images"})
        (row,) = response.context["rows"]
        self.assertEqual([color.pk for color, _ in row["fillable"]], [self.blue.pk])
        with patch.object(service, "fetch_image", side_effect=lambda url, hosts: png_file()) as fetch:
            self.client.post(reverse("official_catalog_fill_images", args=[self.link.pk]),
                             {"color": [self.blue.pk, self.white.pk], "tab": "images"})
        fetch.assert_called_once_with("https://www.suzukimotor.com.tw/images/product/sui_125/b61_angle_04.jpg",
                                      service.SOURCES["suzuki"]["hosts"])
        self.blue.refresh_from_db(), self.white.refresh_from_db()
        self.assertTrue(self.blue.catalog_image.name)
        self.assertIn("keep", self.white.catalog_image.name)
        after = VehicleModel.objects.filter(pk=self.model.pk).values().get()
        self.assertEqual({k: v for k, v in before.items() if k != "updated_at"}, {k: v for k, v in after.items() if k != "updated_at"})
        self.assertEqual(VehiclePriceVersion.objects.filter(vehicle_model=self.model).count(), 1)
        self.assertTrue(UserAccountAuditLog.objects.filter(description__contains="從原廠官網補上車色圖片").exists())

    def test_linked_row_shows_price_difference(self):
        self.link.vehicle_model = self.model
        self.link.save()
        response = self.client.get(self.url, {"brand": "suzuki", "tab": "linked"})
        self.assertTrue(response.context["rows"][0]["price"]["differs"])
        self.assertContains(response, "價格不同")

    def test_acknowledge_requires_current_hash(self):
        OfficialCatalogModel.objects.filter(pk=self.link.pk).update(vehicle_model=self.model, acknowledged_hash="old")
        post = reverse("official_catalog_acknowledge", args=[self.link.pk])
        self.client.post(post, {"content_hash": "stale"})
        self.link.refresh_from_db()
        self.assertTrue(self.link.has_changes)
        self.client.post(post, {"content_hash": self.link.content_hash})
        self.link.refresh_from_db()
        self.assertFalse(self.link.has_changes)

    def test_ignore_and_restore(self):
        post = reverse("official_catalog_ignore", args=[self.link.pk])
        self.client.post(post)
        self.assertEqual(self.client.get(self.url, {"brand": "suzuki", "tab": "ignored"}).context["rows"][0]["link"], self.link)
        self.client.post(post, {"action": "restore"})
        self.assertEqual(len(self.client.get(self.url, {"brand": "suzuki"}).context["rows"]), 1)

    def test_start_check_enqueues_once(self):
        with patch("sales.official_catalog_views.django_rq.get_queue") as get_queue:
            self.client.post(reverse("official_catalog_check_start"), {"brand": "sym"})
            self.client.post(reverse("official_catalog_check_start"), {"brand": "sym"})
        self.assertEqual(get_queue.return_value.enqueue.call_count, 1)
        self.assertEqual(OfficialCatalogCheck.objects.filter(brand="sym").count(), 1)

    def test_start_check_marks_failed_when_queue_unavailable(self):
        with patch("sales.official_catalog_views.django_rq.get_queue", side_effect=RuntimeError):
            response = self.client.post(reverse("official_catalog_check_start"), {"brand": "suzuki"}, follow=True)
        self.assertEqual(OfficialCatalogCheck.objects.get(brand="suzuki").status, "failed")
        self.assertContains(response, "上次檢查失敗")


@override_settings(MEDIA_ROOT=tempfile.mkdtemp())
class OfficialCatalogCreateModelTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.root = get_user_model().objects.create_superuser("admin", password="Official-create-test-61!")
        cls.old = VehicleModel.objects.create(brand="SUZUKI", name="SUI 125", model_number="UQ125", model_year=2025,
                                              model_code=VehicleModel.ModelType.FRONT_DISC_REAR_DRUM,
                                              energy_type="gas", displacement_cc=124)
        VehicleColor.objects.create(vehicle_model=cls.old, name="蘇打藍")
        listing = {"slug": "sui_125", "url": "https://www.suzukimotor.com.tw/product/sui_125/style_price.html", "name": "SUI 125"}
        (entry,) = service.parse_suzuki_model(SUZUKI_MODEL, listing)
        cls.entry = entry

    def setUp(self):
        self.client.force_login(self.root)
        self.link = OfficialCatalogModel.objects.create(brand="suzuki", source_key="sui_125", source_url=self.entry["source_url"],
                                                        name="SUI 125", data=self.entry, content_hash=service.content_hash(self.entry))

    def payload(self, **overrides):
        data = {
            "brand": "SUZUKI", "energy_type": "gas", "name": "SUI 125", "model_number": "UQ125B", "model_year": "2026",
            "model_code": VehicleModel.ModelType.FRONT_DISC_REAR_DRUM, "displacement_cc": "124", "active": "on",
            "colors-TOTAL_FORMS": "2", "colors-INITIAL_FORMS": "0", "colors-MIN_NUM_FORMS": "0", "colors-MAX_NUM_FORMS": "1000",
            "colors-0-name": "蘇打藍", "colors-0-active": "on", "colors-1-name": "白", "colors-1-active": "on",
            "official": str(self.link.pk),
        }
        data.update(overrides)
        return data

    def test_prefill_from_official_entry(self):
        response = self.client.get(reverse("vehicle_model_create"), {"official": self.link.pk})
        form, colors = response.context["form"], response.context["color_formset"]
        self.assertEqual((form.initial["name"], form.initial["model_year"], form.initial["displacement_cc"], form.initial["active"]),
                         ("SUI 125", 2026, 124, False))
        self.assertEqual([f.initial.get("name") for f in colors.forms], ["蘇打藍", "白"])
        self.assertContains(response, "從官網建立車型")

    def test_new_model_is_inactive_and_linked(self):
        response = self.client.post(reverse("vehicle_model_create"), self.payload())
        created = VehicleModel.objects.get(model_number="UQ125B")
        self.assertRedirects(response, f"{reverse('official_catalog')}?brand=suzuki&tab=images", fetch_redirect_response=False)
        self.assertFalse(created.active)
        # 官網預填色名未修改也要建立車色。
        self.assertEqual(sorted(created.colors.filter(active=True).values_list("name", flat=True)), ["白", "蘇打藍"])
        self.link.refresh_from_db()
        self.assertEqual((self.link.vehicle_model, self.link.acknowledged_hash), (created, self.link.content_hash))
        self.assertTrue(UserAccountAuditLog.objects.filter(description__contains="從原廠官網建立車型").exists())

    def test_new_year_keeps_old_year_and_moves_link(self):
        self.link.vehicle_model = self.old
        self.link.save()
        page = self.client.get(reverse("vehicle_model_create"), {"official": self.link.pk, "base": self.old.pk})
        self.assertEqual(page.context["form"].initial["existing_family"], self.old.family_id)
        before = VehicleModel.objects.filter(pk=self.old.pk).values().get()
        self.client.post(reverse("vehicle_model_create"), self.payload(
            existing_family=str(self.old.family_id), base=str(self.old.pk)))
        created = VehicleModel.objects.get(model_year=2026)
        self.assertEqual((created.family_id, created.active), (self.old.family_id, False))
        self.link.refresh_from_db()
        self.assertEqual(self.link.vehicle_model, created)
        self.assertEqual(VehicleModel.objects.filter(pk=self.old.pk).values().get(), before)
        self.assertEqual(list(self.old.colors.values_list("name", flat=True)), ["蘇打藍"])

    def test_stale_or_unauthorized_official_is_not_used(self):
        self.link.vehicle_model = self.old
        self.link.save()
        response = self.client.post(reverse("vehicle_model_create"), self.payload())
        self.assertRedirects(response, reverse("official_catalog"), fetch_redirect_response=False)
        self.assertFalse(VehicleModel.objects.filter(model_number="UQ125B").exists())
        staff = get_user_model().objects.create_user("clerk", password="Official-create-test-62!", is_staff=True)
        self.client.force_login(staff)
        response = self.client.get(reverse("vehicle_model_create"), {"official": self.link.pk})
        if response.status_code == 200:
            self.assertIsNone(response.context["official"])


class OfficialCatalogEntryTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.root = get_user_model().objects.create_superuser("admin", password="Official-entry-test-81!")
        cls.staff = get_user_model().objects.create_user("clerk", password="Official-entry-test-82!", is_staff=True)

    def test_check_both_brands_skips_running_one(self):
        self.client.force_login(self.root)
        OfficialCatalogCheck.objects.create(brand="suzuki", status="running")
        with patch("sales.official_catalog_views.django_rq.get_queue") as get_queue:
            response = self.client.post(reverse("official_catalog_check_start"), {"brand": "all", "return_brand": "suzuki"})
        self.assertRedirects(response, f"{reverse('official_catalog')}?brand=suzuki&tab=pending", fetch_redirect_response=False)
        self.assertEqual(get_queue.return_value.enqueue.call_count, 1)
        self.assertEqual(OfficialCatalogCheck.objects.filter(brand="sym", status="queued").count(), 1)
        with patch("sales.official_catalog_views.django_rq.get_queue") as get_queue:
            self.client.post(reverse("official_catalog_check_start"), {"brand": "all"})
        self.assertEqual(get_queue.return_value.enqueue.call_count, 0)

    def test_brand_tabs_show_each_brand_status(self):
        self.client.force_login(self.root)
        OfficialCatalogCheck.objects.create(brand="suzuki", status="running")
        response = self.client.get(reverse("official_catalog"), {"brand": "sym"})
        self.assertEqual([(item["value"], bool(item["running"])) for item in response.context["brand_status"]],
                         [("sym", False), ("suzuki", True)])
        self.assertContains(response, "尚未檢查")
        self.assertContains(response, "讀取中")
        self.assertContains(response, "兩家一起檢查")
        self.assertContains(response, '<meta http-equiv="refresh" content="5">')

    def test_entry_links_only_for_admin(self):
        url = reverse("official_catalog")
        self.client.force_login(self.root)
        self.assertContains(self.client.get(reverse("data_maintenance")), f'href="{url}"', count=2)
        self.client.force_login(self.staff)
        self.assertNotContains(self.client.get(reverse("dashboard")), f'href="{url}"')


class CatalogAutoPublishTests(TestCase):
    def test_published_follows_model_active(self):
        from sales.models import VehicleCatalogEntry

        model = VehicleModel.objects.create(brand="SUZUKI", name="Swish 125", model_number="UG125DA", model_year=2026,
                                            model_code=VehicleModel.ModelType.FRONT_DISC_REAR_DRUM,
                                            energy_type="gas", displacement_cc=124, active=False)
        self.assertFalse(VehicleCatalogEntry.objects.filter(vehicle_model=model, published=True).exists())
        model.active = True
        model.save()
        entry = VehicleCatalogEntry.objects.get(vehicle_model=model)
        self.assertTrue(entry.published)
        model.active = False
        model.save()
        entry.refresh_from_db()
        self.assertFalse(entry.published)
        self.assertEqual(entry.revision, 1)
        model.active = True
        model.save()
        self.assertTrue(VehicleCatalogEntry.objects.get(pk=entry.pk).published)

    def test_catalog_edit_no_longer_offers_publish_toggle(self):
        from sales.models import VehicleCatalogEntry

        root = get_user_model().objects.create_superuser("admin", password="Catalog-sync-test-61!")
        model = VehicleModel.objects.create(brand="SUZUKI", name="Saluto 125", model_number="UC125DA", model_year=2026,
                                            model_code=VehicleModel.ModelType.FRONT_DISC_REAR_DRUM,
                                            energy_type="gas", displacement_cc=124)
        self.client.force_login(root)
        page = self.client.get(reverse("catalog_edit", args=[model.pk]))
        self.assertNotContains(page, 'name="published"')
        self.client.post(reverse("catalog_edit", args=[model.pk]),
                         {"expected_revision": 0, "position": 0, "description": "介紹", "published": ""})
        self.assertTrue(VehicleCatalogEntry.objects.get(vehicle_model=model).published)

    def test_list_quick_toggle_syncs_catalog_and_counts(self):
        from sales.models import VehicleCatalogEntry

        root = get_user_model().objects.create_superuser("admin", password="Catalog-sync-test-62!")
        model = VehicleModel.objects.create(brand="SUZUKI", name="New NEX 125", model_number="UT125XDA", model_year=2026,
                                            model_code=VehicleModel.ModelType.FRONT_DISC_REAR_DRUM,
                                            energy_type="gas", displacement_cc=124, active=False)
        VehicleColor.objects.create(vehicle_model=model, name="白銀")
        self.client.force_login(root)
        url = reverse("master_record_set_active", args=["vehicle-model", model.pk])
        response = self.client.post(url, {"active": "1"}, HTTP_X_REQUESTED_WITH="XMLHttpRequest")
        self.assertEqual(response.json()["status_counts"], {"active": 1, "inactive": 0})
        self.assertTrue(VehicleCatalogEntry.objects.get(vehicle_model=model).published)
        self.assertEqual(self.client.get(reverse("catalog")).context["page_obj"].paginator.count, 1)
        self.client.post(url, {"active": "0"}, HTTP_X_REQUESTED_WITH="XMLHttpRequest")
        self.assertFalse(VehicleCatalogEntry.objects.get(vehicle_model=model).published)


FIXTURES = Path(__file__).resolve().parent / "fixtures" / "official_catalog"
SUZUKI_PRODUCTS_URL = "https://www.suzukimotor.com.tw/products.html"
EREADY_EXPECTED = {
    # slug: (名稱, 型號, 最大功率, 卡片圖)
    "eready:eready-run-76": ("eReady Run 76 Belt", "EV076SZV A1", "7.6 kW @ 3000 rpm", "eReady-Run_76.jpg"),
    "eready:eready-run-mini-70": ("eReady Run mini 70 Belt", "EV070V A1", "7.0 kW @ 3000 rpm", "eReady-Run_70.jpg"),
    "eready:eready-run-new": ("eReady Run", "EV076S A1", "7.6 kW @ 3000 rpm", "eReady-Run_02.jpg"),
    "eready:eready-fun": ("eReady Fun", "EV060L A1", "6.0 kw @ 3000 rpm", "eReady-Fun_01.jpg"),
}


def fixture(name):
    """官網頁面於 2026-10-07 存下（已移除 script／style 與頁首頁尾）；測試不連網。"""
    return (FIXTURES / name).read_text(encoding="utf-8")


def eready_listings():
    products = fixture("suzuki_products.html")
    return [item for item in service.parse_suzuki_list(products, SUZUKI_PRODUCTS_URL) if item.get("parser") == "eready"]


def eready_entry(slug="eready:eready-run-new"):
    listing = next(item for item in eready_listings() if item["slug"] == slug)
    (entry,) = service.parse_eready_model(fixture(slug.split(":", 1)[1] + ".html"), listing)
    return entry


class OfficialCatalogEreadyParserTests(SimpleTestCase):
    def test_products_page_lists_only_eready_model_pages(self):
        listings = service.parse_suzuki_list(fixture("suzuki_products.html"), SUZUKI_PRODUCTS_URL)
        eready = [item for item in listings if item.get("parser") == "eready"]
        # eready-run-mini 卡片在官網已註解掉；首頁、精品配件連結不是車型。
        self.assertEqual([item["slug"] for item in eready], list(EREADY_EXPECTED))
        self.assertEqual(eready[0]["url"], "https://www.eready.com.tw/eready-run-76.php")
        self.assertTrue(all(item["hosts"] == service.EREADY_HOSTS for item in eready))
        gas = [item for item in listings if not item.get("parser")]
        self.assertEqual(len(gas), 18)
        self.assertIn("sui_125", [item["slug"] for item in gas])
        self.assertTrue(all("eready" not in item["url"] for item in gas))

    def test_eready_model_slug_rejects_non_model_pages_and_other_hosts(self):
        self.assertEqual(service.eready_model_slug("https://www.eready.com.tw/eready-run-new.php"), "eready-run-new")
        self.assertEqual(service.eready_model_slug("https://eready.com.tw/eReady-Fun.php?utm=x"), "eready-fun")
        for url in ("https://www.eready.com.tw/index.php", "https://www.eready.com.tw/accessories/2/",
                    "https://www.eready.com.tw/eready-accessories.php", "https://www.eready.com.tw/eready-news.php",
                    "https://www.eready.com.tw/file.php?mid=4&type=catalog", "http://www.eready.com.tw/eready-fun.php",
                    "https://www.eready.com.tw.evil.example/eready-fun.php", "https://www.eready.com.tw/eready-fun.html"):
            self.assertEqual(service.eready_model_slug(url), "", url)

    def test_nav_link_without_card_falls_back_to_page_title(self):
        text = '<ul><li><a href="https://www.eready.com.tw/eready-fun.php">電車</a></li></ul>'
        (listing,) = service.parse_suzuki_list(text, SUZUKI_PRODUCTS_URL)
        self.assertEqual((listing["slug"], listing["name"], listing["name_from_card"]), ("eready:eready-fun", "eready-fun", False))
        (entry,) = service.parse_eready_model(fixture("eready-fun.html"), listing)
        self.assertEqual(entry["name"], "eReady Fun")

    def test_each_model_page_reads_name_model_number_and_power(self):
        for slug, (name, number, power, image) in EREADY_EXPECTED.items():
            with self.subTest(slug=slug):
                entry = eready_entry(slug)
                self.assertEqual((entry["source_key"], entry["name"], entry["model_number"], entry["power"]), (slug, name, number, power))
                self.assertEqual((entry["energy"], entry["colors"], entry["price"], entry["displacement_cc"]), ("electric", [], None, ""))
                self.assertEqual(entry["main_image_url"], f"https://www.suzukimotor.com.tw/images/product/eReady/{image}")
                self.assertTrue(entry["specs"]["認證車型"].startswith("台鈴 eReady"))
                self.assertIn("純電行程(公里)", entry["specs"])

    def test_rowspan_rows_and_duplicate_labels_are_kept(self):
        specs = eready_entry("eready:eready-fun")["specs"]
        self.assertEqual(specs["卡鉗型式"], "前：雙活塞 後：單活塞")
        self.assertEqual((specs["置物空間"], specs["貼心便利／置物空間"]), ("26.5 L", "內嵌式雙前置物空間"))

    def test_page_without_spec_table_is_an_error(self):
        listing = eready_listings()[0]
        with self.assertRaises(service.OfficialCatalogError):
            service.parse_eready_model("<html><title>eReady 官方網站 - 改版</title><body>敬請期待</body></html>", listing)

    def test_power_change_is_reported_once(self):
        before = eready_entry()
        after = {**before, "power": "8.0 kW @ 3000 rpm", "specs": {**before["specs"], "最大功率": "8.0 kW @ 3000 rpm"}}
        self.assertEqual(service.describe_changes(before, after), ["馬力：7.6 kW @ 3000 rpm → 8.0 kW @ 3000 rpm"])


class OfficialCatalogEreadyCheckTests(TestCase):
    def run_check(self, pages):
        calls = []

        def fake(url, hosts):
            calls.append((url, hosts))
            value = pages[url]
            if isinstance(value, Exception):
                raise value
            return value

        check = OfficialCatalogCheck.objects.create(brand="suzuki")
        with patch.object(service, "fetch_page", side_effect=fake), patch.object(service, "REQUEST_DELAY", 0), \
                patch.object(service, "FINGERPRINT_DELAY", 0), patch.object(service, "fetch_image_fingerprint", return_value="etag-1"):
            service.run_official_catalog_check(check.pk)
        check.refresh_from_db()
        return check, calls

    def pages(self, **overrides):
        products = fixture("suzuki_products.html")
        pages = {SUZUKI_PRODUCTS_URL: products}
        for listing in service.parse_suzuki_list(products, SUZUKI_PRODUCTS_URL):
            if listing.get("parser") == "eready":
                pages[listing["url"]] = fixture(listing["slug"].split(":", 1)[1] + ".html")
            else:
                pages[listing["url"]] = SUZUKI_MODEL
        pages.update(overrides)
        return pages

    def test_failed_eready_page_does_not_break_suzuki_check(self):
        retired = OfficialCatalogModel.objects.create(brand="suzuki", source_key="eready:eready-run-mini", name="eReady Run mini",
                                                      source_url="https://www.eready.com.tw/eready-run-mini.php", data={}, content_hash="x")
        failed_before = OfficialCatalogModel.objects.create(brand="suzuki", source_key="eready:eready-run-76", name="eReady Run 76 Belt",
                                                            source_url="https://www.eready.com.tw/eready-run-76.php", data={}, content_hash="y")
        check, calls = self.run_check(self.pages(**{
            "https://www.eready.com.tw/eready-run-76.php": service.OfficialCatalogError("官網回應 404。"),
            "https://www.eready.com.tw/eready-fun.php": "<html><body>改版中</body></html>",
        }))
        self.assertEqual((check.status, check.pages_total, check.entries_found, check.error_count), ("succeeded", 22, 20, 2))
        self.assertIn("eReady Run 76 Belt：官網回應 404。", check.errors)
        self.assertTrue(any(error.startswith("eReady Fun：找不到規格表") for error in check.errors))
        link = OfficialCatalogModel.objects.get(brand="suzuki", source_key="eready:eready-run-new")
        self.assertEqual((link.name, link.data["model_number"], link.data["energy"]), ("eReady Run", "EV076S A1", "electric"))
        self.assertTrue(OfficialCatalogModel.objects.filter(brand="suzuki", source_key="sui_125").exists())
        retired.refresh_from_db(), failed_before.refresh_from_db()
        self.assertTrue(retired.missing)
        self.assertFalse(failed_before.missing)  # 讀取失敗的頁面不判定下架
        # eReady 車型頁只用 eReady 網域讀取；SUZUKI 頁面不放寬。
        hosts = dict(calls)
        self.assertEqual(hosts["https://www.eready.com.tw/eready-run-new.php"], service.EREADY_HOSTS)
        self.assertEqual(hosts[SUZUKI_PRODUCTS_URL], service.SOURCES["suzuki"]["hosts"])
        self.assertFalse(service._allowed_url("https://www.eready.com.tw/eready-run-new.php", service.SOURCES["suzuki"]["hosts"]))

    def test_spec_change_on_linked_eready_model_is_flagged(self):
        self.run_check(self.pages())
        link = OfficialCatalogModel.objects.get(source_key="eready:eready-run-new")
        model = VehicleModel.objects.create(brand="SUZUKI", name="eReady Run", energy_type="electric")
        link.vehicle_model, link.acknowledged_data, link.acknowledged_hash = model, link.data, link.content_hash
        link.save()
        changed = fixture("eready-run-new.html").replace("7.6 kW @ 3000 rpm", "8.0 kW @ 3000 rpm")
        self.run_check(self.pages(**{"https://www.eready.com.tw/eready-run-new.php": changed}))
        link.refresh_from_db()
        self.assertNotEqual(link.content_hash, link.acknowledged_hash)
        self.assertIn("馬力：7.6 kW @ 3000 rpm → 8.0 kW @ 3000 rpm", service.describe_changes(link.acknowledged_data, link.data))
        # 官網沒有車色，補圖不會列出。
        VehicleColor.objects.create(vehicle_model=model, name="魔綠")
        self.assertEqual(service.fillable_colors(link), [])


class OfficialCatalogEreadyCreateTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.root = get_user_model().objects.create_superuser("admin", password="Official-eready-test-91!")
        cls.entry = eready_entry()

    def setUp(self):
        self.link = OfficialCatalogModel.objects.create(brand="suzuki", source_key=self.entry["source_key"], source_url=self.entry["source_url"],
                                                        name=self.entry["name"], data=self.entry, content_hash=service.content_hash(self.entry))

    def test_prefill_sets_electric_fields_and_no_colors(self):
        self.client.force_login(self.root)
        response = self.client.get(reverse("vehicle_model_create"), {"official": self.link.pk})
        form, colors = response.context["form"], response.context["color_formset"]
        self.assertEqual(
            {key: form.initial.get(key) for key in ("name", "energy_type", "model_number", "motor_power_kw", "active")},
            {"name": "eReady Run", "energy_type": "electric", "model_number": "EV076S A1", "motor_power_kw": "7.6", "active": False},
        )
        self.assertNotIn("displacement_cc", form.initial)
        self.assertEqual([f.initial.get("name") for f in colors.forms if f.initial.get("name")], [])
        self.assertContains(response, "從官網建立車型")

    def test_prefill_brand_prefers_eready_sub_brand(self):
        VehicleBrand.objects.filter(name__iexact="eReady").delete()
        initial, colors = service.model_prefill(self.link)
        self.assertEqual((initial["brand"], colors), ("SUZUKI", []))
        suzuki, _ = VehicleBrand.objects.get_or_create(name="SUZUKI")
        VehicleBrand.objects.create(name="eReady", parent=suzuki, aliases="台鈴 eReady")
        self.assertEqual(service.model_prefill(self.link)[0]["brand"], "eReady")
        ready = VehicleModel.objects.create(brand="eReady", name="eReady Run", energy_type="electric")
        self.assertIn(ready, service.brand_models("suzuki"))


# T-239：SYM 能源標示是圖片（alt 只寫「能源標章」），型號只在標示圖檔名與 JSON-LD 型號別名網址（/hj11u3 轉址回車型頁）。
SYM_WOO_BODY = """
<div class="butline"><a class="stay">CBS</a></div>
<div class="colorposition" id="colorposition"><div class="colorarea">
<div class="colorchose stay"><ul><li><div class="text"> 淺棕 AF531 </div></li><li><div class="text"> 銀 AF532 </div></li></ul></div>
</div></div>
<div class="motobike"><div class="motoslide"><div class="picgroup stay"><div class="x"><img src="/s/AF531.webp"></div><div class="x"><img src="/s/AF532.webp"></div></div>
</div><div id="mobile_colorposition"></div></div>
<div class="typeabscba"><div>2024- WOO 鼓 CBS</div></div><div id="changtp-next"></div>
<div class="formtable"><div class="onef"><div><span>排氣量</span> 115.6 CC </div></div></div>
"""


def sym_page(energymark, item_urls, body=SYM_WOO_BODY):
    items = ",".join(r'{"@type":"ListItem","position":%d,"url":"https:\/\/tw.sym-global.com\/%s"}' % (i, u)
                     for i, u in enumerate(item_urls, start=1))
    return (
        r'<script type="application/ld+json">{"@context":"http:\/\/schema.org","@type":"ItemList","itemListElement":[%s]}</script>' % items
        + body.replace("<footer></footer>", "")
        + '<div class="row loawed energy"><div class="title"><h4>能源標章</h4></div><div class="energymark">%s</div></div><footer></footer>' % energymark
    )


SYM_WOO = sym_page('<img src="/storage/system/product/100cc-125cc/woo115/HJ11u3.webp" alt="能源標章">', ["hj11u3"])


class OfficialCatalogModelNumberAndColorCodeTests(TestCase):
    """T-239：從官網建立車型要帶入色碼與原廠型號；都只是預填，儲存前可改。"""

    WOO = {"slug": "woo-115", "url": "https://tw.sym-global.com/woo-115", "name": "WOO 115", "category": "100cc-125cc"}

    @classmethod
    def setUpTestData(cls):
        cls.root = get_user_model().objects.create_superuser("admin", password="Official-t239-test-71!")

    def make_link(self, entry, brand="sym"):
        return OfficialCatalogModel.objects.create(brand=brand, source_key=entry["source_key"], source_url=entry["source_url"],
                                                   name=entry["name"], data=entry, content_hash=service.content_hash(entry))

    def test_sym_reads_model_number_from_energy_label(self):
        (entry,) = service.parse_sym_model(SYM_WOO, self.WOO)
        self.assertEqual(entry["model_number"], "HJ11U3")

    def test_sym_label_file_and_alias_list_complement_each_other(self):
        # 檔名沒有型號（e-woo.webp）時用別名清單；別名帶 -h 尾碼要去掉；兩邊各缺一個時取聯集。
        cases = [
            ('<img src="/s/e-woo/e-woo.webp" alt="能源標章">', ["ed5lu1"], "ED5LU1"),
            ('<img src="/s/2026Data/0701-FKB12T2.webp" alt="能源標章">', ["fkb12t2"], "FKB12T2"),
            ('<img src="/s/TDA16T6.webp" alt="能源標章">', ["tda16t6-h"], "TDA16T6"),
            ('<img src="/s/fm11w9.webp"><img src="/s/fm11wa.webp">', ["fm11w9"], "FM11W9、FM11WA"),
            ('<img src="/s/e-woo.webp">', ["about", "product"], ""),
        ]
        for energymark, urls, expected in cases:
            with self.subTest(energymark=energymark):
                (entry,) = service.parse_sym_model(sym_page(energymark, urls), self.WOO)
                self.assertEqual(entry["model_number"], expected)

    def test_sym_multi_variant_page_lists_candidates_without_guessing(self):
        # 4MICA 一頁有 ABS／CBS 兩版、兩張標示，看不出哪個型號屬於哪一版：不預填，只列候選。
        page = sym_page('<img src="/s/AL12W6.webp"><img src="/s/AL12W7.webp">', ["al12w7", "al12w6"], body=SYM_TWO_VARIANTS)
        entries = service.parse_sym_model(page, {**self.WOO, "slug": "4mica125"})
        self.assertEqual(len(entries), 2)
        for entry in entries:
            self.assertEqual((entry["model_number"], entry["model_number_candidates"]), ("", ["AL12W6", "AL12W7"]))
        link = self.make_link(entries[0])
        self.assertNotIn("model_number", service.model_prefill(link)[0])
        self.client.force_login(self.root)
        page = self.client.get(reverse("vehicle_model_create"), {"official": link.pk})
        self.assertEqual(page.context["form"].initial.get("model_number"), None)
        self.assertContains(page, "能源標示上的型號有 AL12W6、AL12W7；官網沒有標明哪個型號屬於哪個版本")
        self.client.force_login(self.root)
        self.assertContains(self.client.get(reverse("official_catalog"), {"brand": "sym"}), "能源標示型號 AL12W6、AL12W7")

    def test_suzuki_reads_certified_model_number(self):
        page = SUZUKI_MODEL.replace("</table></div>", '<tr><td colspan="2">認證車型</td><td>SUI 125 (UQ125DA)</td></tr></table></div>')
        listing = {"slug": "sui_125", "url": "https://www.suzukimotor.com.tw/product/sui_125/style_price.html", "name": "SUI 125"}
        (entry,) = service.parse_suzuki_model(page, listing)
        self.assertEqual(entry["model_number"], "UQ125DA")
        # 正式站既有資料只有 specs、沒有 model_number 欄位，預填仍要讀得到。
        legacy = {key: value for key, value in entry.items() if key != "model_number"}
        self.assertEqual(service.model_prefill(self.make_link(legacy, brand="suzuki"))[0]["model_number"], "UQ125DA")

    def test_create_page_prefills_color_codes_and_model_number(self):
        (entry,) = service.parse_sym_model(SYM_WOO, self.WOO)
        link = self.make_link(entry)
        self.client.force_login(self.root)
        response = self.client.get(reverse("vehicle_model_create"), {"official": link.pk})
        form, colors = response.context["form"], response.context["color_formset"]
        self.assertEqual(form.initial["model_number"], "HJ11U3")
        self.assertEqual([(f.initial.get("name"), f.initial.get("code")) for f in colors.forms], [("淺棕", "AF531"), ("銀", "AF532")])
        self.assertContains(response, 'value="AF531"')
        self.assertContains(response, "原廠型號、型式（依名稱推測）、車色與色碼，請逐項確認，可直接修改。")
        self.assertFalse(VehicleColor.objects.filter(code="AF531").exists())

    def test_duplicate_stems_keep_full_name_without_repeating_code(self):
        entry = {"name": "X", "colors": [
            {"name": "珍珠白-白/銀 AM855", "code": "AM855", "stem": "珍珠白"},
            {"name": "珍珠白-白/黑 AM857", "code": "AM857", "stem": "珍珠白"},
            {"name": "白 (W17) 26年式", "code": "W17", "stem": "白"},
        ]}
        self.assertEqual(service.official_color_initials(entry), [
            {"name": "珍珠白-白/銀", "code": "AM855"}, {"name": "珍珠白-白/黑", "code": "AM857"}, {"name": "白 26年式", "code": "W17"},
        ])


class OfficialCatalogPlanATests(TestCase):
    """T-239 方案 A：停用車型可選、型號相符優先、色碼對色、錨點導回、分類篩選與整類忽略、型式推測、對照。"""

    WOO = {"slug": "woo-115", "url": "https://tw.sym-global.com/woo-115", "name": "WOO 115", "category": "100cc-125cc"}

    @classmethod
    def setUpTestData(cls):
        cls.root = get_user_model().objects.create_superuser("admin", password="Official-plan-a-test-81!")
        # 名稱相近但型號不同（啟用），以及型號相符但停用的車型。
        cls.name_only = VehicleModel.objects.create(brand="SYM", name="WOO", model_number="XX11U1", model_year=2025,
                                                    energy_type="gas", displacement_cc=115)
        cls.by_code = VehicleModel.objects.create(brand="SYM", name="WOO 115 鼓", model_number="HJ11U3", model_year=2024,
                                                  energy_type="gas", displacement_cc=116, active=False)
        VehicleColor.objects.create(vehicle_model=cls.by_code, name="淺棕色", code="AF531")
        VehicleColor.objects.create(vehicle_model=cls.by_code, name="銀", code="AF999")
        VehicleColor.objects.create(vehicle_model=cls.by_code, name="消光黑")

    def setUp(self):
        self.client.force_login(self.root)
        (entry,) = service.parse_sym_model(SYM_WOO, self.WOO)
        entry["category"] = "100cc-125cc"
        self.link = self.make_link(entry)

    def make_link(self, entry, key=None):
        return OfficialCatalogModel.objects.create(brand="sym", source_key=key or entry["source_key"], source_url=entry["source_url"],
                                                   name=entry["name"], data=entry, content_hash=service.content_hash(entry))

    def test_code_match_ranks_first_even_if_inactive(self):
        response = self.client.get(reverse("official_catalog"), {"brand": "sym"})
        (row,) = response.context["rows"]
        self.assertEqual((row["suggested"], row["match"], row["options"][0]), (self.by_code.pk, "exact", self.by_code))
        self.assertIn(self.name_only, row["options"])
        self.assertContains(response, "（停用）（型號相符）")
        self.assertContains(response, '<span class="official-match">型號相符</span>', html=False)

    def test_can_link_inactive_model(self):
        response = self.client.post(reverse("official_catalog_link", args=[self.link.pk]), {"vehicle_model": self.by_code.pk, "tab": "pending"})
        self.assertEqual(response.status_code, 302)
        self.link.refresh_from_db()
        self.assertEqual(self.link.vehicle_model, self.by_code)
        self.by_code.refresh_from_db()
        self.assertFalse(self.by_code.active)

    def test_color_code_field_matches_and_conflicting_codes_do_not(self):
        class Color:
            def __init__(self, pk, name, code=""):
                self.pk, self.name, self.code = pk, name, code
        official = [{"name": "淺棕 AF531", "code": "AF531", "stem": "淺棕", "image_url": "a"},
                    {"name": "銀 AF532", "code": "AF532", "stem": "銀", "image_url": "b"}]
        matches = service.match_colors(official, [Color(1, "淺棕色", "AF531"), Color(2, "銀", "AF999")])
        self.assertEqual({pk: color["image_url"] for pk, color in matches.items()}, {1: "a"})

    def test_compare_marks_model_and_color_mismatches(self):
        self.link.data["model_number"] = "HJ11U4"
        compare = service.compare_with_model(self.link.data, self.by_code)
        rows = {(row["official"], row["system"]): row["note"] for row in compare["rows"]}
        self.assertEqual(rows[("HJ11U4", "HJ11U3")], "型號不同")
        self.assertEqual(rows[("淺棕 AF531", "淺棕色 AF531")], "")
        self.assertEqual(rows[("銀 AF532", "銀 AF999")], "色碼不同")
        self.assertEqual(rows[("", "消光黑")], "官網沒有")
        self.assertEqual(compare["mismatches"], 3)

    def test_card_shows_comparison_with_suggested_model(self):
        response = self.client.get(reverse("official_catalog"), {"brand": "sym"})
        self.assertContains(response, "與建議車型「")
        self.assertContains(response, "處不一致")
        self.assertContains(response, 'id="official-%d"' % self.link.pk)

    def test_actions_return_to_next_card_and_keep_category(self):
        response = self.client.post(reverse("official_catalog_ignore", args=[self.link.pk]),
                                    {"tab": "pending", "next": "987", "category": "100cc-125cc"})
        self.assertEqual(response["Location"], reverse("official_catalog") + "?brand=sym&tab=pending&category=100cc-125cc#official-987")
        response = self.client.post(reverse("official_catalog_ignore", args=[self.link.pk]), {"tab": "ignored", "action": "restore"})
        self.assertTrue(response["Location"].endswith(f"?brand=sym&tab=ignored#official-{self.link.pk}"))

    def test_category_filter_and_ignore_whole_category_can_be_restored(self):
        (other,) = service.parse_sym_model(SYM_WOO, {**self.WOO, "slug": "e-woo", "category": "電動車"})
        other_link = self.make_link(other)
        linked = self.make_link({**self.link.data, "source_key": "linked"}, key="linked")
        linked.vehicle_model = self.name_only
        linked.save()
        page = self.client.get(reverse("official_catalog"), {"brand": "sym", "category": "電動車"})
        self.assertEqual([row["link"] for row in page.context["rows"]], [other_link])
        self.assertEqual(dict(page.context["categories"]), {"100cc-125cc": 1, "電動車": 1})
        self.assertContains(page, "忽略這一類全部（1 款）")

        self.client.post(reverse("official_catalog_ignore_category"), {"brand": "sym", "category": "100cc-125cc"})
        for link, ignored in ((self.link, True), (other_link, False), (linked, False)):
            link.refresh_from_db()
            self.assertEqual(link.is_ignored, ignored, link.name)
        self.assertTrue(UserAccountAuditLog.objects.filter(description__contains="忽略原廠官網分類「100cc-125cc」1 款").exists())
        ignored_page = self.client.get(reverse("official_catalog"), {"brand": "sym", "tab": "ignored", "category": "100cc-125cc"})
        self.assertContains(ignored_page, "恢復這一類全部（1 款）")

        self.client.post(reverse("official_catalog_ignore_category"), {"brand": "sym", "category": "100cc-125cc", "action": "restore"})
        self.link.refresh_from_db()
        self.assertFalse(self.link.is_ignored)

        clerk = get_user_model().objects.create_user("clerk", password="Official-plan-a-test-82!", is_staff=True)
        self.client.force_login(clerk)
        response = self.client.post(reverse("official_catalog_ignore_category"), {"brand": "sym", "category": "100cc-125cc"})
        self.assertEqual(response.status_code, 403)
        self.link.refresh_from_db()
        self.assertFalse(self.link.is_ignored)

    def test_guess_model_type_only_when_unambiguous(self):
        cases = {
            ("2024- WOO 鼓 CBS", ""): "cbs_drum", ("2026 4MICA 125 ABS 電驅版", "ABS ZRSG3.0"): "abs_disc",
            ("2026 4MICA 125 碟 電驅版", ""): "disc", ("FIDDLE LT CBS", ""): "", ("SUI 125", ""): "",
            ("X ABS 雙碟", ""): "abs_dual_disc", ("X 前碟後鼓", ""): "front_disc_rear_drum", ("X 碟 鼓", ""): "",
        }
        for names, expected in cases.items():
            with self.subTest(names=names):
                self.assertEqual(service.guess_model_type(*names), expected)
        self.assertEqual(service.model_prefill(self.link)[0]["model_code"], "cbs_drum")

    def test_new_year_uses_official_new_model_number(self):
        self.link.vehicle_model = self.by_code
        self.link.data["model_number"] = "HJ11U5"
        self.link.save()
        self.assertEqual(service.model_prefill(self.link, self.by_code)[0]["model_number"], "HJ11U5")
        self.link.data["model_number"] = ""
        self.assertEqual(service.model_prefill(self.link, self.by_code)[0]["model_number"], "HJ11U3")
