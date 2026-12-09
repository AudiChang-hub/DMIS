from django.urls import path
from .permission_workspace import order_entry as order_customer_access, workspace as permission_workspace
from django.views.generic import RedirectView

from . import views, announcement_views, favorite_views, intake_views, catalog_views, official_catalog_views
from . import order_deletion_views
from .help import views as help_views
from . import catalog_photo_views
from . import draft_cleanup_views
from . import accessory_views
from . import historical_delivery_views
from . import used_vehicle_views
from . import transfer_signoff_views
from . import inventory_views
from . import inventory_restore_views
from . import inventory_location_views
from . import stock_count_views
from . import order_return_views
from . import subsidy_program_views
from . import vehicle_model_tool_views
from . import vehicle_model_views
from . import price_list_views
from . import sales_source_views
from . import account_views
from . import customer_views
from . import dealer_program_views
from . import campaign_views
from . import gift_views
from . import attention_views
from . import manufacturer_advance_views
from . import ops_drawer_views
from . import manufacturer_advance_campaign_views
from . import print_company_views
from . import form_print_views
from . import order_overview_views
from . import site_copy_views
from . import system_settings_views
from .legacy_import_retired import retired_import
from .reporting import views as report_views
from .reporting import classification_views
from .reporting import payout_views
from .order_exchange import views as order_exchange_views
from .order_exchange import reimport_views as order_bulk_views
from .access import views as access_views


urlpatterns = [
    path("system/users/<int:pk>/permissions/", permission_workspace, name="permission_workspace"),
    path("orders/<int:pk>/customer-access/", order_customer_access, name="order_customer_access"),
    path("data/print-companies/", print_company_views.company_settings, name="print_company_settings"),
    path("orders/forms-print/", form_print_views.form_print_page, name="form_print"),
    path("orders/forms-print/pdf/", form_print_views.form_print_pdf, name="form_print_pdf"),
    path("orders/forms-print/id-crop/<int:pk>/", form_print_views.form_print_id_crop, name="form_print_id_crop"),
    path("orders/forms-print/envelopes/", form_print_views.form_print_envelopes, name="form_print_envelopes"),
    path("orders/forms-print/envelopes.pdf", form_print_views.form_print_envelope_pdf, name="form_print_envelope_pdf"),
    path("orders/forms-print/preview/", form_print_views.form_print_preview, name="form_print_preview"),
    path("orders/<int:pk>/owner-declaration.pdf", form_print_views.order_owner_declaration_pdf, name="order_owner_declaration_pdf"),
    path("orders/<int:pk>/id-copy/", form_print_views.order_id_copy, name="order_id_copy"),
    path("announcements/attachments/<int:pk>/", announcement_views.attachment_file, name="announcement_attachment"),
    path("announcements/images/<int:pk>/", announcement_views.image_file, name="announcement_image"),
    path("system/text/", site_copy_views.manage, name="site_copy_manage"),
    path("system/allocation-rules/", system_settings_views.allocation_rules, name="allocation_rule_settings"),
    path("data/gift-distribution/", gift_views.manage, name="gift_distribution"),
    path("data/gift-distribution/<int:pk>/", gift_views.manage, name="gift_distribution_detail"),
    path("data/gift-distribution/items/<int:pk>/", gift_views.update_item, name="gift_distribution_update"),
    path("intake/drafts/", intake_views.intake_drafts, name="intake_drafts"),
    path("intake/new/", views.order_create, {"reception": True}, name="order_start"),
    path("intake/drafts/save/", views.draft_save, {"reception": True}, name="intake_draft_save"),
    path("intake/submitted/<int:pk>/", intake_views.order_submitted, name="order_submitted"),
    path("intake/options/installments/", views.installment_plan_options, {"reception": True}, name="intake_installment_options"),
    path("intake/options/prices/", views.vehicle_price_options, {"reception": True}, name="intake_price_options"),
    path("orders/deleted/", order_deletion_views.order_recycle_bin, name="order_recycle_bin"),
    path("orders/<int:pk>/historical-delivery/", historical_delivery_views.complete,
         name="historical_delivery_complete"),
    path("orders/drafts/cleanup/", draft_cleanup_views.draft_cleanup_list, name="draft_cleanup_list"),
    path("orders/drafts/cleanup/<uuid:pk>/delete/", draft_cleanup_views.draft_cleanup_delete, name="draft_cleanup_delete"),
    path("orders/deletion-review/", order_deletion_views.order_deletion_queue, name="order_deletion_queue"),
    path("orders/<int:pk>/delete/", order_deletion_views.order_delete, name="order_delete"),
    path("orders/<int:pk>/restore/", order_deletion_views.order_restore, name="order_restore"),
    path("orders/<int:pk>/return-after-delivery/", order_return_views.order_return, name="order_return"),
    path("catalog/", catalog_views.catalog, name="catalog"),
    path("catalog/<int:pk>/", catalog_views.catalog_detail, name="catalog_detail"),
    path("catalog/<int:pk>/image/", catalog_views.catalog_image, name="catalog_image"),
    path("catalog/<int:pk>/colors/<int:color_pk>/image/", catalog_views.catalog_image, name="catalog_color_image"),
    path("parts/suzuki/", catalog_views.suzuki_parts_manual, name="suzuki_parts_manual"),
    path("data/catalog/", catalog_views.catalog_manage, name="catalog_manage"),
    path("data/catalog/<int:pk>/", catalog_views.catalog_edit, name="catalog_edit"),
    path("data/catalog/<int:pk>/image/", catalog_views.catalog_preview_image, name="catalog_preview_image"),
    path("data/catalog/<int:pk>/colors/<int:color_pk>/image/", catalog_views.catalog_preview_image, name="catalog_preview_color_image"),
    path("data/catalog/photos/", catalog_photo_views.catalog_photo_board, name="catalog_photo_board"),
    path("data/catalog/photos/<int:color_pk>/", catalog_photo_views.catalog_photo_save, name="catalog_photo_save"),
    path("data/catalog/photos/<int:color_pk>/thumb/", catalog_photo_views.catalog_photo_thumb, name="catalog_photo_thumb"),
    path("data/catalog/official/", official_catalog_views.official_catalog, name="official_catalog"),
    path("data/catalog/official/check/", official_catalog_views.official_catalog_check_start, name="official_catalog_check_start"),
    path("data/catalog/official/<int:pk>/link/", official_catalog_views.official_catalog_link, name="official_catalog_link"),
    path("data/catalog/official/<int:pk>/acknowledge/", official_catalog_views.official_catalog_acknowledge, name="official_catalog_acknowledge"),
    path("data/catalog/official/<int:pk>/ignore/", official_catalog_views.official_catalog_ignore, name="official_catalog_ignore"),
    path("data/catalog/official/ignore-category/", official_catalog_views.official_catalog_ignore_category, name="official_catalog_ignore_category"),
    path("data/catalog/official/<int:pk>/fill-images/", official_catalog_views.official_catalog_fill_images, name="official_catalog_fill_images"),
    path("orders/intake-attachments/<int:pk>/", intake_views.order_intake_attachment, name="order_intake_attachment"),
    path("system/users/<int:pk>/order-scope/", intake_views.order_account_scope, name="order_account_scope"),
    path("account/home-favorites/", favorite_views.home_favorites, name="home_favorites"),
    path("system/announcements/", announcement_views.manage, name="announcement_manage"),
    path("system/announcements/<int:pk>/", announcement_views.manage, name="announcement_edit"),
    path("system/announcements/<int:pk>/action/", announcement_views.lifecycle, name="announcement_action"),
    path("news/<int:pk>/", announcement_views.detail, name="announcement_detail"),
    path("releases/", announcement_views.release_history, name="release_history"),
    path("account/access/", access_views.home, name="access_home"),
    path("system/users/access/", access_views.overview, name="access_overview"),
    path("system/users/<int:pk>/access/", access_views.edit, name="access_edit"),
    path("reports/", report_views.center, name="report_center"),
    # T-259：給付頁移到資料維護區「車行傭金與獎勵」的頁籤；舊網址導過去並帶原本的篩選與匯出條件。
    path("data/dealer-payouts/", payout_views.dealer_payout_list, name="dealer_payout_list"),
    path("data/dealer-payouts/update/", payout_views.dealer_payout_update, name="dealer_payout_update"),
    path("data/dealer-payouts/export/", payout_views.dealer_payout_export, name="dealer_payout_export"),
    path("orders/<int:pk>/dealer-payouts/", payout_views.order_payout_update, name="order_dealer_payout_update"),
    path("reports/dealer-payouts/", payout_views.legacy_redirect("dealer_payout_list"), name="dealer_payout_list_legacy"),
    path("reports/dealer-payouts/update/", payout_views.dealer_payout_update, name="dealer_payout_update_legacy"),
    path("reports/dealer-payouts/export/", payout_views.legacy_redirect("dealer_payout_export"), name="dealer_payout_export_legacy"),
    path("reports/<int:pk>/", report_views.display, name="report_display"),
    path("reports/<int:pk>/orders/export/", report_views.records_export, name="report_records_export"),
    path("reports/<int:pk>/charts/<int:index>/orders/", report_views.detail, name="report_detail"),
    path("reports/<int:pk>/charts/<int:index>/export/", report_views.export, name="report_export"),
    path("data/report-design/", report_views.manage, name="report_manage"),
    path("data/report-classifications/", classification_views.manage, name="report_classification"),
    path("data/report-design/new/", report_views.edit, name="report_create"),
    path("data/report-design/reorder/", report_views.reorder, name="report_reorder"),
    path("data/report-design/<int:pk>/", report_views.edit, name="report_edit"),
    path("data/report-design/<int:pk>/preview/", report_views.draft_preview, name="report_draft_preview"),
    path("data/report-design/<int:pk>/actions/", report_views.lifecycle, name="report_lifecycle"),
    path("health/", views.system_health, name="system_health"),
    path("system-status/", views.system_diagnostics, name="system_diagnostics"),
    path(
        "system/integrity-report/",
        views.system_integrity_report,
        name="system_integrity_report",
    ),
    path("api/app-version/", views.app_version, name="app_version"),
    path(
        "appearance/theme/",
        views.appearance_theme_update,
        name="appearance_theme_update",
    ),
    path(
        "appearance/mobile-quick-links/",
        views.mobile_quick_links_update,
        name="mobile_quick_links_update",
    ),
    # 舊 Odoo 書籤與主畫面捷徑保留相容入口，避免使用者落入 404。
    path(
        "web",
        RedirectView.as_view(pattern_name="dashboard", permanent=False),
        name="legacy_odoo_web",
    ),
    path(
        "web/",
        RedirectView.as_view(pattern_name="dashboard", permanent=False),
    ),
    path(
        "zh_TW/data/vehicle-models/",
        RedirectView.as_view(pattern_name="vehicle_model_list", permanent=False),
        name="legacy_odoo_vehicle_models",
    ),
    path("", views.dashboard, name="dashboard"),
    path("home/month-summary/", views.dashboard_month_summary, name="dashboard_month_summary"),
    # T-197 新版使用說明；舊連結 ?topic= 與 help/legacy/ 會轉到對應的新文章。
    path("help/", help_views.help_home, name="user_guide"),
    path("help/legacy/", help_views.help_legacy, name="user_guide_legacy"),  # 舊版說明已移除；保留網址轉到新版
    path("help/start/", help_views.help_start, name="help_start"),
    path("help/seen/", help_views.help_seen, name="help_seen"),  # T-445 導覽看過紀錄（POST，只寫自己的）
    path("help/<slug:slug>/", help_views.help_article, name="help_article"),
    path(
        "orders/<int:pk>/registration-fee-variance/confirm/",
        views.registration_fee_variance_confirm,
        name="registration_fee_variance_confirm",
    ),
    path("data/", views.data_maintenance, name="data_maintenance"),
    path(
        "data/price-list-distribution/",
        price_list_views.price_list_distribution,
        name="price_list_distribution",
    ),
    path(
        "data/price-list-distribution/<int:pk>/update/",
        price_list_views.price_list_distribution_item_update,
        name="price_list_distribution_item_update",
    ),
    path(
        "data/price-list-distribution/<int:pk>/assignments/",
        price_list_views.price_list_distribution_assignments,
        name="price_list_distribution_assignments",
    ),
    path(
        "data/price-list-distribution/<int:pk>/sync/",
        price_list_views.price_list_distribution_sync,
        name="price_list_distribution_sync",
    ),
    path(
        "data/active-toggle/<slug:resource>/<int:pk>/",
        views.master_record_set_active,
        name="master_record_set_active",
    ),
    path("system/users/", account_views.user_management, name="user_management"),
    path("system/users/new/", account_views.user_account_create, name="user_account_create"),
    path("system/users/<int:pk>/edit/", account_views.user_account_edit, name="user_account_edit"),
    path("system/users/<int:pk>/status/", account_views.user_account_status, name="user_account_status"),
    path("system/users/<int:pk>/reset-password/", account_views.user_account_reset_password, name="user_account_reset_password"),
    path("account/password/", account_views.password_change_required, name="password_change_required"),
    path("data/vehicle-brands/", views.vehicle_brand_list, name="vehicle_brand_list"),
    path(
        "data/business-holidays/",
        views.business_holiday_list,
        name="business_holiday_list",
    ),
    path(
        "data/business-holidays/<int:pk>/delete/",
        views.business_holiday_delete,
        name="business_holiday_delete",
    ),
    path(
        "data/registration-fee-rules/",
        views.brand_registration_fee_rule_list,
        name="brand_registration_fee_rule_list",
    ),
    path(
        "data/registration-fee-rules/<int:pk>/delete/",
        views.brand_registration_fee_rule_delete,
        name="brand_registration_fee_rule_delete",
    ),
    path("data/print-templates/", views.positioned_template_list, name="positioned_template_list"),
    path("data/print-templates/new/", views.positioned_template_form, name="positioned_template_create"),
    path("data/print-templates/<int:pk>/edit/", views.positioned_template_form, name="positioned_template_edit"),
    path("data/print-templates/<int:pk>/preview/", views.positioned_template_preview, name="positioned_template_preview"),
    path("data/print-templates/<int:pk>/orders/<int:order_pk>/", views.positioned_template_preview, name="positioned_template_order_print"),
    path("data/print-templates/<int:pk>/delete/", views.positioned_template_delete, name="positioned_template_delete"),
    path("data/customers/", customer_views.customer_list, name="customer_list"),
    # T-243：舊 Excel 匯入停用；T-405 9-3 移除匯入程式。舊網址一律導回全部訂單並說明（網址名稱保留給權限設定與舊版本說明）。
    path("data/imports/", retired_import, name="legacy_import_list"),
    path("data/imports/<uuid:pk>/", retired_import, name="legacy_import_detail"),
    path("data/imports/<uuid:pk>/rows/<int:row_pk>/replace/<int:order_pk>/", retired_import, name="historical_buyer_replacement"),
    path("data/imports/<uuid:pk>/rows/<int:row_pk>/date/<int:order_pk>/", retired_import, name="historical_date_change"),
    path("data/imports/<uuid:pk>/status/", retired_import, name="legacy_import_status"),
    path("data/imports/<uuid:pk>/confirm/", retired_import, name="legacy_import_confirm"),
    path("data/imports/<uuid:pk>/delete/", retired_import, name="legacy_import_delete"),
    path("data/imports/<uuid:pk>/archive/", retired_import, name="legacy_import_archive"),
    path("data/imports/<uuid:pk>/source/delete/", retired_import, name="legacy_import_source_delete"),
    path("data/imports/<uuid:pk>/source/replace/", retired_import, name="legacy_import_source_replace"),
    path("data/imports/<uuid:pk>/restore/", retired_import, name="legacy_import_restore"),
    path("data/imports/<uuid:pk>/rows/<int:row_pk>/decide/", retired_import, name="legacy_import_row_decide"),
    path("data/imports/<uuid:pk>/rows/<int:row_pk>/order-review/", retired_import, name="legacy_import_order_review"),
    path("data/imports/<uuid:pk>/master-data/<str:mapping_type>/resolve/", retired_import, name="legacy_import_master_resolve"),
    path("data/imports/<uuid:pk>/master-data/<str:mapping_type>/restore/", retired_import, name="legacy_import_master_restore"),
    path("data/channels/", sales_source_views.sales_source_list, name="sales_source_list"),
    path(
        "data/staff/",
        sales_source_views.sales_source_staff_list,
        name="sales_source_staff_list",
    ),
    path(
        "data/platforms/",
        sales_source_views.sales_source_platform_list,
        name="sales_source_platform_list",
    ),
    # 通路類別改由系統依來源類型自動帶入，舊書籤轉回資料維護區。
    path(
        "data/channels/categories/",
        RedirectView.as_view(pattern_name="data_maintenance", permanent=False),
    ),
    path(
        "data/channels/holiday-gifts/",
        sales_source_views.sales_source_holiday_gift_manage,
        name="sales_source_holiday_gift_manage",
    ),
    path(
        "data/channels/new/", sales_source_views.sales_source_form, name="sales_source_create"
    ),
    path(
        "data/channels/<int:pk>/edit/",
        sales_source_views.sales_source_form,
        name="sales_source_edit",
    ),
    path(
        "data/channels/<int:pk>/delete/",
        sales_source_views.sales_source_delete,
        name="sales_source_delete",
    ),
    path(
        "data/channels/<int:pk>/status/",
        sales_source_views.sales_source_set_active,
        name="sales_source_set_active",
    ),
    path(
        "data/channels/<int:pk>/holiday-gift/",
        sales_source_views.sales_source_set_holiday_gift,
        name="sales_source_set_holiday_gift",
    ),
    path(
        "data/installment-companies/",
        views.installment_company_list,
        name="installment_company_list",
    ),
    path(
        "data/installment-companies/quick-create/",
        views.installment_company_quick_create,
        name="installment_company_quick_create",
    ),
    path(
        "data/vehicle-models/<int:model_pk>/installment-plans/",
        views.vehicle_installment_plan_list,
        name="vehicle_installment_plan_list",
    ),
    path(
        "data/dealer-volume-bonuses/",
        dealer_program_views.dealer_volume_bonus_list,
        name="dealer_volume_bonus_list",
    ),
    path(
        "data/dealer-volume-bonuses/new/",
        dealer_program_views.dealer_volume_bonus_form,
        name="dealer_volume_bonus_create",
    ),
    path(
        "data/dealer-volume-bonuses/<int:pk>/edit/",
        dealer_program_views.dealer_volume_bonus_form,
        name="dealer_volume_bonus_edit",
    ),
    path(
        "data/dealer-volume-bonuses/<int:pk>/delete/",
        dealer_program_views.dealer_volume_bonus_delete,
        name="dealer_volume_bonus_delete",
    ),
    path(
        "data/dealer-volume-bonuses/<int:pk>/detail/",
        dealer_program_views.dealer_volume_bonus_detail,
        name="dealer_volume_bonus_detail",
    ),
    path(
        "data/customers/<int:pk>/",
        customer_views.customer_detail,
        name="customer_detail",
    ),
    path("orders/", views.order_list, name="order_list"),
    path("operations/", views.operations_report, name="operations_report"),
    path("operations/dealer-credit/", attention_views.operations_dealer_credit, name="operations_dealer_credit"),
    # T-363 營運總表側邊明細（回 HTML 片段，權限比照各自的完整頁）
    path("operations/drawer/orders/", ops_drawer_views.ops_drawer_orders, name="ops_drawer_orders"),
    path("operations/drawer/inventory/", ops_drawer_views.ops_drawer_inventory, name="ops_drawer_inventory"),
    path("operations/drawer/payouts/", ops_drawer_views.ops_drawer_payouts, name="ops_drawer_payouts"),
    path("operations/drawer/dealer-credit/", ops_drawer_views.ops_drawer_dealer_credit, name="ops_drawer_dealer_credit"),
    path("operations/drawer/campaigns/", ops_drawer_views.ops_drawer_campaigns, name="ops_drawer_campaigns"),
    path("operations/drawer/volume-bonus/", ops_drawer_views.ops_drawer_volume_bonus, name="ops_drawer_volume_bonus"),
    # T-334 原廠代墊／代轉：追蹤頁（含營運總表側邊明細、卡片片段）、勾選、刪除、登記撥款；訂單頁新增在 orders/<pk>/ 底下。
    path("operations/manufacturer-advances/", manufacturer_advance_views.manufacturer_advance_list, name="manufacturer_advance_list"),
    path("operations/manufacturer-advances/<int:pk>/toggle/", manufacturer_advance_views.manufacturer_advance_toggle, name="manufacturer_advance_toggle"),
    path("operations/manufacturer-advances/<int:pk>/void/", manufacturer_advance_views.manufacturer_advance_void, name="manufacturer_advance_void"),
    path("operations/manufacturer-advances/<int:pk>/note/", manufacturer_advance_views.manufacturer_advance_note, name="manufacturer_advance_note"),
    path("operations/manufacturer-advances/payouts/", manufacturer_advance_views.manufacturer_advance_payout, name="manufacturer_advance_payout"),
    path("operations/manufacturer-advances/payouts/<int:pk>/void/", manufacturer_advance_views.manufacturer_advance_payout_void, name="manufacturer_advance_payout_void"),
    path("orders/<int:pk>/manufacturer-advances/", manufacturer_advance_views.manufacturer_advance_create, name="manufacturer_advance_create"),
    # T-337 原廠代墊／代轉第二版：單張訂單「不適用」與活動設定。
    path("orders/<int:pk>/manufacturer-advances/campaigns/<int:campaign_pk>/not-applicable/", manufacturer_advance_views.manufacturer_advance_exclude, name="manufacturer_advance_exclude"),
    path("data/manufacturer-advance-campaigns/", manufacturer_advance_campaign_views.campaign_list, name="manufacturer_advance_campaign_list"),
    path("data/manufacturer-advance-campaigns/new/", manufacturer_advance_campaign_views.campaign_create, name="manufacturer_advance_campaign_create"),
    path("data/manufacturer-advance-campaigns/<int:pk>/edit/", manufacturer_advance_campaign_views.campaign_edit, name="manufacturer_advance_campaign_edit"),
    path("data/manufacturer-advance-campaigns/<int:pk>/delete/", manufacturer_advance_campaign_views.campaign_delete, name="manufacturer_advance_campaign_delete"),
    path(
        "operations/reconciliation/",
        views.reconciliation_list,
        name="reconciliation_list",
    ),
    path(
        "operations/reconciliation/<int:pk>/update/",
        views.reconciliation_update,
        name="reconciliation_update",
    ),
    path(
        "operations/reconciliation/<int:pk>/unconfirm/",
        views.reconciliation_unconfirm,
        name="reconciliation_unconfirm",
    ),
    path(
        "operations/reconciliation/batch/",
        views.reconciliation_batch,
        name="reconciliation_batch",
    ),
    path(
        "operations/export/",
        order_exchange_views.legacy_operations_export,  # T-232 Q9：舊網址導到新的匯出頁
        name="operations_report_export",
    ),
    path("orders/export/", order_exchange_views.order_export, name="order_export"),
    path("orders/export/download/", order_exchange_views.order_export_download, name="order_export_download"),
    path("orders/bulk-update/", order_bulk_views.order_bulk_update, name="order_bulk_update"),
    path("orders/bulk-update/<int:pk>/", order_bulk_views.order_bulk_update_detail, name="order_bulk_update_detail"),
    path("orders/bulk-update/<int:pk>/apply/", order_bulk_views.order_bulk_update_apply, name="order_bulk_update_apply"),
    path("orders/new/", views.order_create, name="order_create"),
    path("orders/drafts/save/", views.draft_save, name="draft_save"),
    path(
        "orders/drafts/<uuid:pk>/presence/",
        views.draft_presence,
        name="draft_presence",
    ),
    path("orders/drafts/<uuid:pk>/delete/", views.draft_delete, name="draft_delete"),
    path("orders/<int:pk>/", views.order_detail, name="order_detail"),
    path("orders/<int:pk>/edit/", views.order_edit, name="order_edit"),
    path("orders/<int:pk>/overview/", order_overview_views.order_overview, name="order_overview"),
    path("orders/<int:pk>/commission-attribution/", views.order_commission_attribution_update,
         name="order_commission_attribution_update"),
    path(
        "orders/<int:pk>/operations/",
        views.order_operations,
        name="order_operations",
    ),
    path("orders/<int:pk>/operations/discount/request/", views.order_discount_request, name="order_discount_request"),
    path("orders/<int:pk>/operations/discount/decide/", views.order_discount_decide, name="order_discount_decide"),
    path("orders/<int:pk>/operations/discount/note/", views.order_discount_note, name="order_discount_note"),
    path("orders/<int:pk>/operations/vehicle-cost/reset/", views.order_vehicle_cost_reset, name="order_vehicle_cost_reset"),
    path(
        "orders/<int:pk>/operations/reveal-payout-account/",
        views.order_payout_reveal,
        name="order_payout_reveal",
    ),
    path(
        "orders/<int:pk>/operations/reveal-secret/",
        views.order_secret_reveal,
        name="order_secret_reveal",
    ),
    path(
        "orders/<int:pk>/edit/presence/",
        views.order_edit_presence,
        name="order_edit_presence",
    ),
    path("orders/<int:pk>/contract/", views.contract_print, name="contract_print"),
    path(
        "orders/<int:pk>/privacy-consent/",
        views.privacy_consent_print,
        name="privacy_consent_print",
    ),
    path(
        "orders/<int:pk>/documents/",
        views.order_documents_print,
        name="order_documents_print",
    ),
    # T-506：簽署當下凍結的 HTML 快照（只讀，原樣回傳）。
    path(
        "orders/<int:pk>/signed-snapshots/<int:render_id>/",
        views.order_signed_snapshot,
        name="order_signed_snapshot",
    ),
    path(
        "orders/<int:pk>/documents/tax-consent-preview/",
        views.order_tax_consent_preview,
        name="order_tax_consent_preview",
    ),
    path("orders/<int:pk>/sign/", views.order_sign, name="order_sign"),
    path("orders/<int:pk>/sign/done/", views.order_sign_done, name="order_sign_done"),
    path(
        "orders/<int:pk>/contract/upload/",
        views.contract_upload,
        name="contract_upload",
    ),
    path(
        "orders/<int:pk>/privacy-consent/upload/",
        views.privacy_consent_upload,
        name="privacy_consent_upload",
    ),
    path(
        "orders/<int:pk>/tax-consent/upload/",
        views.tax_consent_upload,
        name="tax_consent_upload",
    ),
    path(
        "orders/<int:pk>/allocate/",
        views.allocate_vehicle,
        name="allocate_vehicle",
    ),
    path(
        "orders/<int:pk>/reallocate/",
        views.reallocate_vehicle,
        name="reallocate_vehicle",
    ),
    path("orders/<int:pk>/unallocate/", views.unallocate_vehicle, name="unallocate_vehicle"),
    path("orders/<int:pk>/used-vehicle/confirm/", used_vehicle_views.confirm, name="used_vehicle_confirm"),
    path(
        "orders/<int:pk>/registration/save/",
        views.registration_save,
        name="registration_save",
    ),
    path(
        "orders/<int:pk>/registration/documents/upload/",
        views.registration_document_upload,
        name="registration_document_upload",
    ),
    path(
        "orders/<int:pk>/registration/documents/<int:document_pk>/delete/",
        views.registration_document_delete,
        name="registration_document_delete",
    ),
    path(
        "orders/<int:pk>/registration/documents/<int:document_pk>/rename/",
        views.registration_document_rename,
        name="registration_document_rename",
    ),
    path(
        "orders/<int:pk>/registration/complete/",
        views.registration_complete,
        name="registration_complete",
    ),
    path(
        "orders/<int:pk>/delivery/complete/",
        views.delivery_complete,
        name="delivery_complete",
    ),
    path(
        "orders/<int:pk>/delivery/payment/",
        views.delivery_payment_update,
        name="delivery_payment_update",
    ),
    path(
        "orders/<int:pk>/cancel/",
        views.cancellation_request,
        name="cancellation_request",
    ),
    path(
        "orders/<int:pk>/refund/complete/",
        views.refund_complete,
        name="refund_complete",
    ),
    path("notifications/", views.notification_list, name="notification_list"),
    path(
        "orders/<int:pk>/deposit/payment/",
        views.deposit_payment_update,
        name="deposit_payment_update",
    ),
    path(
        "orders/<int:pk>/cancel/withdraw/",
        views.cancellation_withdraw,
        name="cancellation_withdraw",
    ),
    path(
        "orders/<int:pk>/installment/decision/",
        views.installment_decision_update,
        name="installment_decision_update",
    ),
    path("orders/<int:pk>/close/", views.order_close, name="order_close"),
    path(
        "orders/<int:pk>/exception-close/",
        views.order_exception_close,
        name="order_exception_close",
    ),
    path(
        "orders/<int:pk>/payments/reverse/",
        views.payment_reverse,
        name="payment_reverse",
    ),
    path(
        "orders/<int:pk>/payments/overpayment-refund/",
        views.payment_overpayment_refund,
        name="payment_overpayment_refund",
    ),
    path(
        "files/registration/<int:document_pk>/",
        views.registration_document_file,
        name="registration_document_file",
    ),
    path(
        "orders/<int:pk>/attachments/upload/",
        views.order_attachment_upload,
        name="order_attachment_upload",
    ),
    path(
        "orders/<int:pk>/attachments/<int:attachment_pk>/delete/",
        views.order_attachment_delete,
        name="order_attachment_delete",
    ),
    path(
        "orders/<int:pk>/intake-attachments/<int:attachment_pk>/delete/",
        views.order_intake_attachment_delete,
        name="order_intake_attachment_delete",
    ),
    path(
        "orders/<int:pk>/files/<str:kind>/delete/",
        views.order_file_delete,
        name="order_file_delete",
    ),
    path(
        "orders/<int:pk>/files/<str:kind>/<int:item_pk>/delete/",
        views.order_file_delete,
        name="order_item_file_delete",
    ),
    path(
        "files/attachments/<int:attachment_pk>/",
        views.order_attachment_file,
        name="order_attachment_file",
    ),
    path(
        "orders/<int:pk>/attachments/<int:attachment_pk>/classify/",
        views.order_attachment_classify,
        name="order_attachment_classify",
    ),
    path(
        "orders/<int:pk>/attachments/download/",
        views.order_attachments_zip,
        name="order_attachments_zip",
    ),
    path(
        "orders/<int:pk>/subsidy/toggle/",
        views.subsidy_toggle,
        name="subsidy_toggle",
    ),
    path(
        "orders/<int:pk>/subsidy/documents/upload/",
        views.subsidy_document_upload,
        name="subsidy_document_upload",
    ),
    path(
        "orders/<int:pk>/subsidy/update/",
        views.subsidy_data_update,
        name="subsidy_data_update",
    ),
    path(
        "orders/<int:pk>/subsidy/ocr-decision/",
        views.subsidy_ocr_decision,
        name="subsidy_ocr_decision",
    ),
    path(
        "orders/<int:pk>/subsidy/documents/<int:document_pk>/delete/",
        views.subsidy_document_delete,
        name="subsidy_document_delete",
    ),
    path(
        "files/subsidy/<int:document_pk>/",
        views.subsidy_document_file,
        name="subsidy_document_file",
    ),
    # T-451：補助文件、沿用的下訂附件的裁切／旋轉（只存參數，原檔不改）。
    path(
        "orders/<int:pk>/subsidy/documents/<int:document_pk>/crop/",
        views.subsidy_document_crop,
        name="subsidy_document_crop",
    ),
    path(
        "orders/<int:pk>/intake-attachments/<int:attachment_pk>/crop/",
        views.order_intake_attachment_crop,
        name="order_intake_attachment_crop",
    ),
    path("data/inventory/", inventory_views.inventory_list, name="inventory_list"),
    path("data/inventory/shortage/", attention_views.inventory_shortage, name="inventory_shortage"),
    path("data/subsidy-programs/", subsidy_program_views.subsidy_program_list, name="subsidy_program_list"),
    path("data/inventory/transfer-signoffs/", transfer_signoff_views.transfer_signoff_list, name="transfer_signoff_list"),
    path("data/inventory/transfer-signoffs/new/", transfer_signoff_views.transfer_signoff_create, name="transfer_signoff_create"),
    path("data/inventory/transfer-signoffs/<int:pk>/", transfer_signoff_views.transfer_signoff_detail, name="transfer_signoff_detail"),
    path("data/inventory/transfer-signoffs/<int:pk>/pdf/", transfer_signoff_views.transfer_signoff_pdf, name="transfer_signoff_pdf"),
    path("data/inventory/transfer-signoffs/<int:pk>/void/", transfer_signoff_views.transfer_signoff_void, name="transfer_signoff_void"),
    path("data/inventory/transfer-out/", transfer_signoff_views.inventory_transfer_out, name="inventory_transfer_out"),
    path("data/inventory/receipts/", transfer_signoff_views.inventory_receipt_list, name="inventory_receipt_list"),
    path("data/inventory/stock-count/", stock_count_views.inventory_stock_count, name="inventory_stock_count"),
    path("data/inventory/stock-count/export/", stock_count_views.inventory_stock_count_export, name="inventory_stock_count_export"),
    path(
        "data/vehicle-models/",
        vehicle_model_views.vehicle_model_list,
        name="vehicle_model_list",
    ),
    path(
        "data/dealer-sales-programs/",
        dealer_program_views.dealer_sales_program_list,
        name="dealer_sales_program_list",
    ),
    path(
        "data/vehicle-models/new/",
        vehicle_model_views.vehicle_model_create,
        name="vehicle_model_create",
    ),
    path("data/vehicle-models/copy/", vehicle_model_tool_views.vehicle_model_copy, name="vehicle_model_copy"),
    path("data/vehicle-models/batch/", vehicle_model_tool_views.vehicle_model_batch, name="vehicle_model_batch"),
    path("data/vehicle-models/batch/installments/", vehicle_model_tool_views.vehicle_model_installment_batch,
         name="vehicle_model_installment_batch"),
    path("data/vehicle-models/batch/rewards/", vehicle_model_tool_views.vehicle_model_reward_batch,
         name="vehicle_model_reward_batch"),
    path(
        "data/vehicle-models/<int:pk>/edit/",
        vehicle_model_views.vehicle_model_edit,
        name="vehicle_model_edit",
    ),
    path(
        "data/vehicle-models/<int:model_pk>/prices/",
        vehicle_model_views.vehicle_model_price_versions,
        name="vehicle_model_price_versions",
    ),
    path(
        "data/vehicle-models/<int:model_pk>/commission/",
        vehicle_model_views.vehicle_model_commission,
        name="vehicle_model_commission",
    ),
    path(
        "data/vehicle-models/<int:model_pk>/settlement-costs/",
        vehicle_model_views.vehicle_model_settlement_costs,
        name="vehicle_model_settlement_costs",
    ),
    path(
        "data/vehicle-models/<int:model_pk>/incentives/",
        campaign_views.vehicle_model_incentives,
        name="vehicle_model_incentives",
    ),
    path(
        "data/vehicle-models/<int:model_pk>/rules/",
        vehicle_model_views.vehicle_model_rules,
        name="vehicle_model_rules",
    ),
    path(
        "data/accessories/",
        accessory_views.accessory_product_list,
        name="accessory_product_list",
    ),
    path(
        "data/accessories/new/",
        views.accessory_product_create,
        name="accessory_product_create",
    ),
    path(
        "data/accessories/quick-entry/",
        accessory_views.accessory_quick_create,
        name="accessory_quick_create",
    ),
    path(
        "data/accessories/<int:pk>/edit/",
        views.accessory_product_edit,
        name="accessory_product_edit",
    ),
    path(
        "data/accessories/<int:pk>/delete/",
        accessory_views.accessory_product_delete,
        name="accessory_product_delete",
    ),
    path(
        "data/accessories/<int:pk>/merge/",
        views.accessory_product_merge,
        name="accessory_product_merge",
    ),
    path(
        "data/accessories/categories/",
        views.accessory_category_list,
        name="accessory_category_list",
    ),
    path(
        "data/dealer-reward-items/",
        dealer_program_views.dealer_reward_catalog_list,
        name="dealer_reward_catalog_list",
    ),
    path(
        "data/dealer-reward-items/new/",
        dealer_program_views.dealer_reward_catalog_create,
        name="dealer_reward_catalog_create",
    ),
    path(
        "data/dealer-reward-items/<int:pk>/edit/",
        dealer_program_views.dealer_reward_catalog_edit,
        name="dealer_reward_catalog_edit",
    ),
    path(
        "data/settlement-costs/",
        views.settlement_cost_rule_list,
        name="settlement_cost_rule_list",
    ),
    path(
        "data/settlement-costs/new/",
        views.settlement_cost_rule_create,
        name="settlement_cost_rule_create",
    ),
    path(
        "data/settlement-costs/<int:pk>/edit/",
        views.settlement_cost_rule_edit,
        name="settlement_cost_rule_edit",
    ),
    path(
        "data/settlement-costs/<int:pk>/delete/",
        views.settlement_cost_rule_delete,
        name="settlement_cost_rule_delete",
    ),
    # 原廠獎勵與補助改為活動制（T-149）：清單沿用原網址與路由名稱，舊的版本新增／編輯網址導回清單。
    path("data/incentive-rules/", campaign_views.incentive_campaign_list, name="incentive_rule_list"),
    path("data/incentive-rules/new/", campaign_views.incentive_rule_legacy, name="incentive_rule_create"),
    path("data/incentive-rules/<int:pk>/edit/", campaign_views.incentive_rule_legacy, name="incentive_rule_edit"),
    path("data/incentive-rules/<int:pk>/delete/", campaign_views.incentive_rule_legacy, name="incentive_rule_delete"),
    path("data/incentive-campaigns/new/", campaign_views.incentive_campaign_create, name="incentive_campaign_create"),
    path("data/incentive-campaigns/<int:pk>/edit/", campaign_views.incentive_campaign_edit,
         name="incentive_campaign_edit"),
    path("data/incentive-campaigns/<int:pk>/delete/", campaign_views.incentive_campaign_delete,
         name="incentive_campaign_delete"),
    path("data/incentive-campaigns/<int:pk>/backfill/", campaign_views.incentive_campaign_backfill,
         name="incentive_campaign_backfill"),
    path("data/dealer-reward-campaigns/", campaign_views.dealer_reward_campaign_list,
         name="dealer_reward_campaign_list"),
    path("data/dealer-reward-campaigns/new/", campaign_views.dealer_reward_campaign_create,
         name="dealer_reward_campaign_create"),
    path("data/dealer-reward-campaigns/<int:pk>/edit/", campaign_views.dealer_reward_campaign_edit,
         name="dealer_reward_campaign_edit"),
    path("data/dealer-reward-campaigns/<int:pk>/delete/", campaign_views.dealer_reward_campaign_delete,
         name="dealer_reward_campaign_delete"),
    path("data/dealer-reward-catalog/quick-create/", campaign_views.dealer_reward_catalog_quick_create,
         name="dealer_reward_catalog_quick_create"),
    path("data/inventory/new/", inventory_views.inventory_create, name="inventory_create"),
    path(
        "data/inventory/quick-entry/",
        inventory_views.inventory_quick_create,
        name="inventory_quick_create",
    ),
    path(
        "data/inventory/<int:pk>/edit/",
        inventory_views.inventory_edit,
        name="inventory_edit",
    ),
    path(
        "data/inventory/<int:pk>/history/<int:history_pk>/photo/delete/",
        inventory_views.inventory_history_photo_delete,
        name="inventory_history_photo_delete",
    ),
    path(
        "data/inventory/<int:pk>/location/",
        inventory_location_views.inventory_location,
        name="inventory_location",
    ),
    path(
        "data/inventory/<int:pk>/allocation-priority/",
        inventory_views.inventory_allocation_priority,
        name="inventory_allocation_priority",
    ),
    path("data/inventory/<int:pk>/restore-to-stock/", inventory_restore_views.inventory_restore, name="inventory_restore"),
    path(
        "inventory/",
        RedirectView.as_view(pattern_name="inventory_list", permanent=False),
    ),
    path(
        "inventory/new/",
        RedirectView.as_view(pattern_name="inventory_create", permanent=False),
    ),
    path(
        "inventory/quick-entry/",
        RedirectView.as_view(pattern_name="inventory_quick_create", permanent=False),
    ),
    path(
        "inventory/<int:pk>/edit/",
        RedirectView.as_view(pattern_name="inventory_edit", permanent=False),
    ),
    path(
        "master/vehicle-models/",
        RedirectView.as_view(pattern_name="vehicle_model_list", permanent=False),
    ),
    path(
        "master/vehicle-models/new/",
        RedirectView.as_view(pattern_name="vehicle_model_create", permanent=False),
    ),
    path(
        "master/vehicle-models/<int:pk>/edit/",
        RedirectView.as_view(pattern_name="vehicle_model_edit", permanent=False),
    ),
    path("api/colors/", views.vehicle_colors, name="vehicle_colors"),
    path("api/sources/", views.sales_sources, name="sales_sources"),
    path(
        "api/installment-plan-options/",
        views.installment_plan_options,
        name="installment_plan_options",
    ),
    path(
        "api/vehicle-price-options/",
        views.vehicle_price_options,
        name="vehicle_price_options",
    ),
    path("api/id-card-ocr/", views.id_card_ocr, name="id_card_ocr"),
    path("api/id-card-crop/detect/", views.id_card_crop_detect, name="id_card_crop_detect"),
    path(
        "api/id-card-ocr/<uuid:job_id>/",
        views.id_card_ocr_status,
        name="id_card_ocr_status",
    ),
    path(
        "api/id-card-ocr/<uuid:job_id>/invalidate/",
        views.id_card_ocr_invalidate,
        name="id_card_ocr_invalidate",
    ),
    path(
        "files/<str:model_name>/<str:pk>/<str:field_name>/",
        views.protected_media,
        name="protected_media",
    ),
    path(
        "orders/<int:pk>/identity-documents/print/",
        views.identity_documents_print,
        name="identity_documents_print",
    ),
]
