"""明列路由，不以 URL 前綴或命名猜測授權；新增端點必須更新覆蓋測試。"""
from dataclasses import dataclass


@dataclass(frozen=True)
class Screen:
    key: str
    label: str
    route: str
    operate: bool = True
    export: bool = False
    ceiling: str = ""
    hint: str = ""


SCREENS = (
    Screen("dashboard", "全公司戰情指標（營運總表）", "operations_report", False),
    Screen("orders", "訂單、草稿與文件", "order_list", True, True),
    Screen("order_delete", "刪除申請與回收區（admin 確認刪除）", "order_recycle_bin"),
    Screen("catalog", "選車下單入口", "catalog", False),
    Screen("order_intake", "建立訂單與本人接待草稿", "order_start"),
    Screen("order_pricing", "下單金額調整（成交價、配件與自訂分期）", "order_start"),
    Screen("order_gift", "贈送配件（不含售價調整）", "order_start"),
    Screen("order_documents", "列印客戶簽署文件（不含內部財務）", "order_list", False, True),
    Screen("order_finance", "訂單內部財務編輯", "order_list", True),
    Screen("profit", "查看淨利", "order_list", False, True),
    Screen("work", "訂單作業、配車、領牌、交付與收退款", "order_list", True, True),
    Screen("order_bulk_update", "訂單批次修改（匯出 Excel 改完匯回）", "order_bulk_update", True,
           hint="寫入時仍逐區段檢查訂單頁相同的操作權限（訂車與配件、訂單作業）。"),
    Screen("operations", "財務彙總與營運匯出（營運總表）", "operations_report", False, True),
    Screen("reconciliation", "對帳作業", "reconciliation_list"),
    Screen("dealer_payouts", "車行傭金／獎金給付", "dealer_payout_list", True, True),
    Screen("inventory", "車輛庫存與歷程", "inventory_list"),
    Screen("brands", "車輛品牌", "vehicle_brand_list"),
    Screen("models", "機種、售價與分期方案", "vehicle_model_list"),
    Screen("accessories", "配件與工資", "accessory_product_list"),
    Screen("rewards", "車行獎勵品項", "dealer_reward_catalog_list"),
    Screen("customers", "客戶查詢（含聯絡與歷史摘要）", "customer_list", False),
    Screen("sources", "通路與人員（車行、平台、本店人員、類別、節禮）", "sales_source_list"),
    Screen("distribution", "價格表分發", "price_list_distribution"),
    Screen("gift_distribution", "年節送禮分發", "gift_distribution"),
    Screen("costs", "車輛結算成本", "settlement_cost_rule_list"),
    Screen("incentives", "原廠獎勵與補助", "incentive_rule_list"),
    Screen("commissions", "車行傭金與銷售獎勵", "dealer_sales_program_list"),
    Screen("bonuses", "車行台數獎金", "dealer_volume_bonus_list"),
    Screen("installments", "分期公司", "installment_company_list"),
    Screen("subsidy_programs", "補助方案", "subsidy_program_list"),
    Screen("fees", "領牌與強制險規則", "brand_registration_fee_rule_list"),
    Screen("holidays", "工作日與假日設定", "business_holiday_list"),
    Screen("templates", "列印範本設定", "positioned_template_list", True, True),
    Screen("diagnostics", "系統狀態檢查", "system_diagnostics", False),
    Screen("integrity", "系統完整性報告", "system_integrity_report", False, ceiling="superuser"),
    Screen("accounts", "帳號管理（不含畫面授權）", "user_management", ceiling="superuser"),
)
BY_KEY = {screen.key: screen for screen in SCREENS}
SCREEN_GROUPS = (
    ("intake", "建立訂單", (("接待下單", ("catalog", "order_intake", "order_pricing", "order_gift")),)),
    ("orders", "全部訂單", (("訂單與作業", ("orders", "order_documents", "work", "order_finance", "profit", "order_delete", "order_bulk_update")),)),
    ("operations", "營運總表", (("營運與對帳", ("dashboard", "operations", "reconciliation")),)),
    ("reports", "報表中心", ()),  # 已發布報表逐張授權（access/views.grouped_rows）；給付 T-259 移到資料維護區
    ("data", "資料維護區", (
        ("車輛與商品", ("brands", "models", "costs", "inventory", "accessories")),
        ("通路、客戶與人員", ("customers", "sources", "distribution", "gift_distribution")),
        ("費率與規則", ("incentives", "commissions", "rewards", "bonuses", "dealer_payouts", "installments", "subsidy_programs", "fees", "holidays")),
        ("工具與管理", ("templates", "diagnostics", "integrity", "accounts")),
    )),
)
# 一般端點：安全方法查看，其餘方法操作；混合列表 POST 亦受控。
ROUTES = {}


def register(key, names, action="auto"):
    for name in names.split():
        if name in ROUTES:
            raise RuntimeError(f"重複權限路由：{name}")
        ROUTES[name] = (key, action)


register("orders", "order_list order_detail order_overview")
register("order_intake", "order_start intake_draft_save", "operate")
register("order_intake", "order_submitted intake_installment_options intake_price_options", "view")
register("order_delete", "order_recycle_bin", "view")
register("order_delete", "order_delete order_restore", "operate")
register("order_intake", "intake_drafts", "operate")
register("orders", "order_intake_attachment", "view")
register("work", "order_payout_reveal", "operate")
register("orders", "order_create order_edit draft_save draft_presence draft_delete order_edit_presence contract_upload privacy_consent_upload tax_consent_upload order_sign order_sign_done id_card_ocr id_card_ocr_status id_card_ocr_invalidate id_card_crop_detect", "operate")
register("orders", "contract_print privacy_consent_print order_documents_print order_signed_snapshot identity_documents_print", "export")
register("orders", "order_tax_consent_preview", "export")  # T-158：訂單頁列印前預覽退稅同意書（POST）
register("orders", "order_export order_export_download", "export")  # T-232：訂單匯出（自選欄位、預覽）
register("order_bulk_update", "order_bulk_update order_bulk_update_detail")  # T-232 3a：GET 查看、POST 上傳
register("order_bulk_update", "order_bulk_update_apply", "operate")
register("work", "order_operations registration_document_file subsidy_document_file order_attachment_file order_attachments_zip")
register("work", "registration_fee_variance_confirm order_commission_attribution_update order_discount_request order_discount_decide order_discount_note order_vehicle_cost_reset order_secret_reveal allocate_vehicle reallocate_vehicle unallocate_vehicle used_vehicle_confirm registration_save registration_document_upload registration_document_delete registration_document_rename registration_complete delivery_complete delivery_payment_update deposit_payment_update cancellation_request cancellation_withdraw refund_complete payment_reverse payment_overpayment_refund installment_decision_update order_exception_close order_close subsidy_toggle subsidy_document_upload subsidy_data_update subsidy_ocr_decision subsidy_document_delete", "operate")
register("work", "order_attachment_upload order_attachment_delete order_intake_attachment_delete order_file_delete order_item_file_delete order_attachment_classify", "operate")
register("work", "subsidy_document_crop order_intake_attachment_crop", "operate")  # T-451 補助文件裁切，權限同上傳、刪除
register("work", "positioned_template_order_print", "export")
# 套表列印（信封、減徵貨物稅聲明書、簽收單）：選單需訂單作業查看，產生 PDF、信封 Word 檔與列印預覽屬匯出。
register("work", "form_print")
register("work", "form_print_pdf", "export")
register("work", "form_print_envelopes", "export")
register("work", "form_print_envelope_pdf", "export")  # T-173：直接列印信封（21×17 PDF）
register("work", "form_print_preview", "export")
register("work", "form_print_id_crop", "operate")  # T-190：套表預覽調整證件裁切，存回訂單
register("work", "order_owner_declaration_pdf", "export")
register("work", "order_id_copy", "export")  # T-208：單張訂單的身分證影本頁（預覽與列印同套表列印權限）
register("operations", "operations_report")
# T-402 C-08 首頁「本月至今」摘要卡：誰看得到比照營運總表（services.route 特例：財務彙總或戰情指標）。
register("operations", "dashboard_month_summary")
register("operations", "operations_dealer_credit")  # T-275：營運總表「車行未付」明細（T-288 起不分額度），同財務彙總權限
register("operations", "operations_report_export", "export")
# T-363 營運總表側邊明細：權限比照各自的完整頁（訂單明細＝全部訂單、庫存＝車輛庫存……）。
register("orders", "ops_drawer_orders")
register("inventory", "ops_drawer_inventory")
register("dealer_payouts", "ops_drawer_payouts")
register("operations", "ops_drawer_dealer_credit")
register("incentives", "ops_drawer_campaigns")
register("bonuses", "ops_drawer_volume_bonus")
# T-334 原廠代墊／代轉：權限比照訂單頁「收入與支出」（訂單內部財務編輯）：查看看得到追蹤頁與營運總表卡片，操作才能新增、勾選、登記撥款。
register("order_finance", "manufacturer_advance_list")
register("order_finance", "manufacturer_advance_create manufacturer_advance_toggle manufacturer_advance_note manufacturer_advance_void manufacturer_advance_payout manufacturer_advance_payout_void", "operate")
# T-337 第二版：單張訂單「不適用」同訂單財務操作；活動設定比照原廠獎勵活動（incentives：查看看清單、操作才能新增修改）。
register("order_finance", "manufacturer_advance_exclude", "operate")
register("incentives", "manufacturer_advance_campaign_list")
register("incentives", "manufacturer_advance_campaign_create manufacturer_advance_campaign_edit manufacturer_advance_campaign_delete", "operate")
register("reconciliation", "reconciliation_list reconciliation_update reconciliation_batch reconciliation_unconfirm")
# 車行傭金／獎金給付（T-150）：查看列表、勾選與備註屬操作、CSV 屬匯出。
register("dealer_payouts", "dealer_payout_list")
register("dealer_payouts", "dealer_payout_update", "operate")
register("dealer_payouts", "dealer_payout_export", "export")
# T-315（使用者 2026-11-24 改）：訂單頁「車行獎勵」卡逐項勾已給付，能打開訂單頁就能勾（訂單範圍另由 ORDER_PK_ROUTES 把關）；
# 給付頁本身仍是 dealer_payouts 權限。
register("orders", "order_dealer_payout_update", "view")
# T-259：給付頁從報表中心移到「車行傭金與獎勵」頁籤；舊網址照原權限導向新位置（舊頁面送出的表單仍可送到舊網址）。
register("dealer_payouts", "dealer_payout_list_legacy")
register("dealer_payouts", "dealer_payout_update_legacy", "operate")
register("dealer_payouts", "dealer_payout_export_legacy", "export")
register("inventory", "inventory_list")
register("inventory", "inventory_shortage")  # T-275：營運總表「缺貨風險車型」明細，同車輛庫存查看權限
register("inventory", "inventory_create inventory_quick_create inventory_edit inventory_history_photo_delete inventory_allocation_priority inventory_location", "operate")
# 調出／調車紀錄：查看需庫存畫面；調出（T-310 庫存列表勾車）需庫存操作，舊調車簽收網址轉到列表；舊簽收單 PDF 屬匯出；作廢只限 admin。
register("inventory", "transfer_signoff_list transfer_signoff_detail inventory_receipt_list")
register("inventory", "transfer_signoff_create inventory_transfer_out", "operate")
register("inventory", "transfer_signoff_pdf", "export")
# 現有台數表：查看需庫存畫面，Excel 屬匯出。
register("inventory", "inventory_stock_count")
register("inventory", "inventory_stock_count_export", "export")
register("brands", "vehicle_brand_list")
register("models", "vehicle_model_list vehicle_model_price_versions vehicle_installment_plan_list vehicle_model_rules")
register("models", "vehicle_model_create vehicle_model_edit", "operate")
# 沿用建立與批次調整：查看需機種畫面、送出需機種操作；各項資料另依其畫面的操作權限把關。
register("models", "vehicle_model_copy vehicle_model_batch vehicle_model_installment_batch")
register("commissions", "dealer_sales_program_list vehicle_model_commission")
# 批次套用附加獎勵已改為車行獎勵活動（T-149）；舊網址導向活動清單，權限同「傭金與獎勵」。
register("commissions", "vehicle_model_reward_batch dealer_reward_campaign_list")
register("commissions", "dealer_reward_campaign_create dealer_reward_campaign_edit dealer_reward_campaign_delete", "operate")
register("accessories", "accessory_product_list accessory_category_list")
register("accessories", "accessory_product_create accessory_quick_create accessory_product_edit accessory_product_merge accessory_product_delete", "operate")
register("rewards", "dealer_reward_catalog_list")
register("rewards", "dealer_reward_catalog_create dealer_reward_catalog_edit dealer_reward_catalog_quick_create", "operate")
register("customers", "customer_list customer_detail")
register("sources", "sales_source_list sales_source_staff_list sales_source_platform_list sales_source_holiday_gift_manage")
register("sources", "sales_source_create sales_source_edit sales_source_delete sales_source_set_active sales_source_set_holiday_gift", "operate")
register("distribution", "price_list_distribution price_list_distribution_item_update price_list_distribution_assignments price_list_distribution_sync")
register("costs", "settlement_cost_rule_list vehicle_model_settlement_costs")
register("costs", "settlement_cost_rule_create settlement_cost_rule_edit settlement_cost_rule_delete", "operate")
register("incentives", "incentive_rule_list vehicle_model_incentives")
register("incentives", "incentive_rule_create incentive_rule_edit incentive_rule_delete", "operate")
register("incentives", "incentive_campaign_create incentive_campaign_edit incentive_campaign_delete", "operate")
# 回溯掃描（T-161）：GET 預覽需查看、POST 覆寫需操作；覆寫另在畫面內檢查「訂單內部財務編輯」的操作權限。
register("incentives", "incentive_campaign_backfill")
register("bonuses", "dealer_volume_bonus_list dealer_volume_bonus_detail")
register("bonuses", "dealer_volume_bonus_create dealer_volume_bonus_edit dealer_volume_bonus_delete", "operate")
register("installments", "installment_company_list installment_company_quick_create")
register("subsidy_programs", "subsidy_program_list")
register("fees", "brand_registration_fee_rule_list brand_registration_fee_rule_delete")
register("holidays", "business_holiday_list business_holiday_delete")
register("templates", "positioned_template_list")
register("templates", "positioned_template_create positioned_template_edit positioned_template_delete", "operate")
register("templates", "positioned_template_preview", "export")
register("diagnostics", "system_diagnostics")
register("integrity", "system_integrity_report")
register("accounts", "user_management")
register("accounts", "user_account_create user_account_edit user_account_status user_account_reset_password", "operate")

PERSONAL = set("dashboard home_favorites system_health app_version appearance_theme_update mobile_quick_links_update user_guide password_change_required access_home login logout throttled_admin_login".split())
ROOT_ONLY = set("historical_delivery_complete announcement_manage announcement_edit access_overview access_edit report_manage report_classification report_create report_edit report_draft_preview report_lifecycle report_reorder".split())
ROOT_ONLY.add("order_account_scope")
ROOT_ONLY.add("transfer_signoff_void")  # 作廢調車簽收會把車改回庫存
ROOT_ONLY.add("inventory_restore")  # 停用／已售出／已調出等車輛改回現有庫存（2026-10-19 方案 B）
ROOT_ONLY.add("order_return")  # 交車後退車（2026-10-19 方案 A，沿用例外結案）
ROOT_ONLY.add("order_customer_access")
ROOT_ONLY.add("permission_workspace")
ROOT_ONLY.update({"draft_cleanup_list", "draft_cleanup_delete"})  # admin 清理所有人的草稿
ROOT_ONLY.update({"print_company_settings"})
register("gift_distribution", "gift_distribution gift_distribution_detail")
register("gift_distribution", "gift_distribution_update", "operate")
ROOT_ONLY.add("announcement_action")
ROOT_ONLY.add("site_copy_manage")
ROOT_ONLY.add("allocation_rule_settings")  # 優先配車月數（admin 隨時調整）
PERSONAL.update({"announcement_detail", "announcement_image", "announcement_attachment", "release_history"})
PERSONAL.update({"user_guide_legacy", "help_start", "help_article"})  # T-197 新版使用說明；各篇另依 articles.access 過濾
PERSONAL.add("help_seen")  # T-445 首頁導覽「看過」紀錄：只寫登入者自己的，key 限 sales/help/tour.py
ROOT_ONLY.add("order_deletion_queue")
ROOT_ONLY.update({"catalog_manage", "catalog_edit", "catalog_preview_image", "catalog_preview_color_image"})
ROOT_ONLY.update({"catalog_photo_board", "catalog_photo_save", "catalog_photo_thumb"})  # 車色圖片總覽，權限同選車圖片頁
ROOT_ONLY.update({"official_catalog", "official_catalog_check_start", "official_catalog_link", "official_catalog_acknowledge", "official_catalog_ignore", "official_catalog_ignore_category", "official_catalog_fill_images"})
PERSONAL.update({"catalog", "catalog_detail", "catalog_image", "catalog_color_image"})
PERSONAL.add("notification_list")
PERSONAL.add("suzuki_parts_manual")
# T-244：舊 Excel 匯入已停用（T-243），權限頁拿掉「舊資料匯入與歷史修正」；舊網址只導回全部訂單並提示，登入即可。
PERSONAL.update("legacy_import_list legacy_import_detail legacy_import_status legacy_import_confirm legacy_import_delete legacy_import_source_delete legacy_import_source_replace legacy_import_archive legacy_import_restore legacy_import_row_decide legacy_import_order_review legacy_import_master_resolve legacy_import_master_restore historical_buyer_replacement historical_date_change".split())  # 轉往台鈴官方公開零件圖冊
REPORT_ROUTES = {"report_display": "view", "report_detail": "view", "report_records_export": "export", "report_export": "export"}
LOOKUPS = {
    "vehicle_colors": ("order_intake", "orders", "inventory", "models"),
    "sales_sources": ("order_intake", "orders", "sources", "distribution", "bonuses"),
    "installment_plan_options": ("orders", "models"),
    "vehicle_price_options": ("orders", "models"),
}
TOGGLE_RESOURCES = {
    "accessory-product": "accessories", "accessory-category": "accessories", "dealer-reward-catalog-item": "rewards",
    "brand-registration-fee-rule": "fees", "business-holiday": "holidays",
    "dealer-volume-bonus": "bonuses", "incentive-campaign": "incentives", "dealer-reward-campaign": "commissions",
    "installment-company": "installments", "installment-plan": "models", "subsidy-program": "subsidy_programs",
    "positioned-print-template": "templates", "sales-source": "sources",
    "settlement-cost-rule": "costs",
    "vehicle-brand": "brands", "vehicle-model": "models", "vehicle-price-version": "models",
}
MEDIA_SCREENS = {"order": "orders", "draft": "orders", "vehicle": "inventory", "vehicle_history": "inventory", "transfer_signoff": "inventory", "payment": "work", "delivery": "work"}
SPECIAL = {"report_center", "data_maintenance", "master_record_set_active", "protected_media"}
