"""T-480 共用空狀態元件 {% emptystate %}：輸出結構、兩種情境、無障礙屬性與防呆；以及模板逐批改用元件的白名單。"""
import re
from pathlib import Path

from django.template import Context, Template, TemplateSyntaxError
from django.test import RequestFactory, SimpleTestCase

TEMPLATES = Path(__file__).resolve().parents[2] / "templates"

# 還沒改用 {% emptystate %}、仍直接寫 class="empty-state" 的模板。每批改完就從這裡移除；新模板不得加進來。
# 留下的多半和進行中的工作重疊（訂單頁配件／補助、原廠代墊…），等那些工作合併後再補。
LEGACY_EMPTY_STATE_TEMPLATES = {
    "sales/_home_news.html",
    "sales/_incentive_campaign_backfill.html",
    "sales/_incentive_campaign_results.html",
    "sales/_manufacturer_advance_drawer.html",
    "sales/_manufacturer_advance_panel.html",
    "sales/_ops_drawer_campaigns.html",
    "sales/_ops_drawer_dealer_credit.html",
    "sales/_ops_drawer_drafts.html",
    "sales/_ops_drawer_inventory.html",
    "sales/_ops_drawer_models.html",
    "sales/_ops_drawer_orders.html",
    "sales/_ops_drawer_payouts.html",
    "sales/_ops_drawer_volume_bonus.html",
    "sales/catalog_manage.html",
    "sales/catalog_photo_board.html",
    "sales/form_print.html",
    "sales/intake_drafts.html",
    "sales/inventory_form.html",
    "sales/inventory_receipt_list.html",
    "sales/inventory_shortage.html",
    "sales/manufacturer_advance_campaign_list.html",
    "sales/official_catalog.html",
    "sales/operations_dealer_credit.html",
    "sales/order_exchange/export.html",
    "sales/order_exchange/reimport_detail.html",
    "sales/order_exchange/reimport_upload.html",
    "sales/order_list.html",
    "sales/price_list_distribution.html",
    "sales/price_list_distribution_assignments.html",
    "sales/reporting/center.html",
    "sales/reporting/dealer_payouts.html",
    "sales/stock_count.html",
    "sales/transfer_signoff_list.html",
    "sales/vehicle_model_batch.html",
    "sales/vehicle_model_commission.html",
    "sales/vehicle_model_copy.html",
    "sales/vehicle_model_form.html",
    "sales/vehicle_model_incentives.html",
    "sales/vehicle_model_installment_batch.html",
    "sales/vehicle_model_list.html",
    "sales/vehicle_model_price_versions.html",
    "sales/vehicle_model_rules.html",
    "sales/vehicle_model_settlement_costs.html",
}
RAW_EMPTY_STATE = re.compile(r'class="[^"]*\bempty-state\b')


def render(source, **context):
    return Template("{% load empty_state %}" + source).render(Context(context))


class EmptyStateTagTests(SimpleTestCase):
    def test_filtered_has_search_icon_title_text_and_clear_link(self):
        html = render('{% emptystate "filtered" title="沒有符合條件的訂單" clear_url="/orders/" %}找不到含「{{ q }}」的訂單。{% endemptystate %}', q="ABC")
        self.assertIn('class="empty-state empty-state--filtered"', html)
        self.assertIn('data-empty-state="filtered"', html)
        self.assertIn('<h3 class="empty-state__title" data-empty-title>沒有符合條件的訂單</h3>', html)
        self.assertIn('<p class="empty-state__text" data-empty-text>找不到含「ABC」的訂單。</p>', html)
        self.assertIn('<a class="button ghost small" href="/orders/" data-empty-clear>清除篩選</a>', html)
        self.assertIn('M8.5 11h5', html)  # 放大鏡

    def test_none_with_action_and_icon(self):
        html = render('{% emptystate "none" icon="car" title="店裡目前沒有庫存車" action_url="/new/" action_label="新增進車" %}進車後會列在這裡。{% endemptystate %}')
        self.assertIn('empty-state--none', html)
        self.assertIn('<a class="button secondary small" href="/new/">新增進車</a>', html)
        self.assertNotIn("data-empty-clear", html)

    def test_no_action_block_without_actions(self):
        html = render('{% emptystate "none" title="目前沒有通知" %}{% endemptystate %}')
        self.assertNotIn("empty-state__actions", html)
        self.assertNotIn("empty-state__text", html)

    def test_colspan_wraps_table_row_and_uses_paragraph_title(self):
        html = render('{% emptystate "filtered" title="沒有符合條件的車" colspan=7 %}說明{% endemptystate %}')
        self.assertTrue(html.strip().startswith('<tr><td colspan="7"><div class="empty-state'))
        self.assertIn('<p class="empty-state__title" data-empty-title>', html)
        self.assertNotIn("<h3", html)

    def test_live_hidden_hook_and_small(self):
        html = render('{% emptystate "filtered" title="找不到相關說明" size="small" live=True hidden=True hook="help-empty" clear_for="[data-help-search]" clear_label="清除搜尋" %}說明{% endemptystate %}')
        self.assertIn('class="empty-state empty-state--filtered small"', html)
        self.assertIn(' data-help-empty role="status" aria-live="polite" aria-atomic="true" hidden>', html)
        self.assertIn('<button class="button ghost small" type="button" data-empty-clear-for="[data-help-search]">清除搜尋</button>', html)

    def test_icon_is_hidden_from_screen_readers_and_has_no_circle(self):
        # 報表折線圖會抓圖卡內所有 svg circle 綁提示（report-interactions.js），圖示不能有 circle。
        for icon in ("inbox", "search", "check", "lock", "chart", "doc", "car", "plus"):
            html = render('{% emptystate "none" title="t" icon=icon %}{% endemptystate %}', icon=icon)
            self.assertIn('<div class="empty-state__icon" aria-hidden="true"><svg', html)
            self.assertIn('focusable="false"', html)
            self.assertNotIn("<circle", html, icon)

    def test_text_is_escaped(self):
        html = render('{% emptystate "filtered" title="沒有符合條件的訂單" %}找不到含「{{ q }}」{% endemptystate %}', q="<script>x</script>")
        self.assertNotIn("<script>", html)
        self.assertIn("&lt;script&gt;", html)

    def test_template_mode_wraps_in_template_element(self):
        html = render('{% emptystate "none" title="—" template=True %}—{% endemptystate %}')
        self.assertTrue(html.strip().startswith('<template data-empty-state-template="none">'))
        self.assertTrue(html.strip().endswith("</template>"))

    def test_rejects_bad_usage(self):
        for source in (
            '{% emptystate "oops" title="t" %}{% endemptystate %}',
            '{% emptystate "none" %}{% endemptystate %}',
            '{% emptystate "none" title="t" icon="star" %}{% endemptystate %}',
            '{% emptystate "none" title="t" hook="Bad Hook" %}{% endemptystate %}',
            '{% emptystate "none" title="t" heading=6 %}{% endemptystate %}',
        ):
            with self.assertRaises(TemplateSyntaxError, msg=source):
                render(source)
        with self.assertRaises(TemplateSyntaxError):
            Template('{% load empty_state %}{% emptystate "none" title="t" titel="typo" %}{% endemptystate %}')

    def test_base_provides_js_templates_and_script(self):
        base = (TEMPLATES / "base.html").read_text(encoding="utf-8")
        self.assertIn('{% include "sales/_empty_state_templates.html" %}', base)
        self.assertIn("js/empty-state.js", base)
        # 樣板與 script 要在 {% block scripts %} 之前，頁面腳本才拿得到 EmptyState。
        self.assertLess(base.index("js/empty-state.js"), base.index("{% block scripts %}"))
        html = Template('{% include "sales/_empty_state_templates.html" %}').render(Context())
        self.assertIn('<template data-empty-state-template="filtered">', html)
        self.assertIn('<template data-empty-state-template="none">', html)


class FilterHelperTests(SimpleTestCase):
    def render_with(self, query, source):
        request = RequestFactory().get("/data/things/" + query)
        return Template("{% load empty_state %}" + source).render(Context({"request": request}))

    def test_has_filters_ignores_tabs_paging_and_sort(self):
        source = '{% has_filters "status" as filtered %}{{ filtered }}'
        self.assertEqual(self.render_with("?status=inactive&page=2&sort=name", source), "False")
        self.assertEqual(self.render_with("?status=inactive&q=", source), "False")
        self.assertEqual(self.render_with("?status=inactive&q=abc", source), "True")
        self.assertEqual(self.render_with("?brand=SUZUKI", source), "True")

    def test_clear_filters_url_keeps_only_tab(self):
        source = '{% clear_filters_url "status" as url %}{{ url }}'
        self.assertEqual(self.render_with("?status=inactive&q=abc&page=3", source), "/data/things/?status=inactive")
        self.assertEqual(self.render_with("?q=abc", source), "/data/things/")


class EmptyStateAdoptionTests(SimpleTestCase):
    def test_templates_use_shared_component(self):
        """模板不得直接寫 class="empty-state"；白名單只能變少（逐批改用 {% emptystate %}）。"""
        found = {
            path.relative_to(TEMPLATES).as_posix()
            for path in TEMPLATES.rglob("*.html")
            if path.name != "_empty_state.html" and RAW_EMPTY_STATE.search(path.read_text(encoding="utf-8"))
        }
        self.assertEqual(found - LEGACY_EMPTY_STATE_TEMPLATES, set(), "新模板請改用 {% emptystate %}")
        self.assertEqual(LEGACY_EMPTY_STATE_TEMPLATES - found, set(), "已改完的模板請從白名單移除")
