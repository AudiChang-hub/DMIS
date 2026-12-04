import copy
import datetime
import json
import re
from pathlib import Path
from decimal import Decimal, InvalidOperation
from django import forms
from django.contrib.auth import get_user_model, password_validation
from django.contrib.auth.forms import PasswordChangeForm
from django.contrib.auth.validators import UnicodeUsernameValidator
from django.core.exceptions import NON_FIELD_ERRORS, ValidationError
from django.core.validators import validate_email
from django.db import transaction
from django.db.models import Q
from django.forms import BaseFormSet, formset_factory, inlineformset_factory
from django.forms.models import BaseInlineFormSet
from django.template.loader import render_to_string
from django.utils import timezone
from django.utils.html import format_html
from django.utils.safestring import mark_safe

from .models import (
    allocation_priority_age_months,
    allocation_priority_cutoff,
    annotate_allocation_priority,
    AccessoryCategory,
    AccessoryProduct,
    AccessoryLine,
    BusinessHoliday,
    BrandRegistrationFeeRule,
    DealerVolumeBonusRule,
    DealerVolumeBonusBrand,
    DealerVolumeBonusRuleDealer,
    DealerVolumeBonusPeriod,
    DealerVolumeBonusSettlement,
    DealerVolumeBonusTier,
    ALL_CAMPAIGN_SOURCE_TYPES,
    CAMPAIGN_SOURCE_TYPES,
    INCENTIVE_ITEM_CHOICES,
    DealerRewardCampaign,
    DealerRewardCampaignItem,
    DealerRewardCatalogItem,
    DealerRewardCostVersion,
    DealerVehicleRewardItem,
    DeliveryRecord,
    InstallmentCompany,
    InstallmentPlanOption,
    InstallmentPlanVersion,
    LegacyImportBatch,
    LegacyImportRow,
    OtherFeeLine,
    OrderOperationsProfile,
    PaymentRecord,
    PositionedPrintField,
    PositionedPrintTemplate,
    RegistrationDocument,
    SalesOrder,
    SalesSource,
    SalesSourceCategory,
    SalesSourceBrandPolicy,
    SalesSourceCooperationProfile,
    SalesSourcePlatformContact,
    Store,
    SubsidyDocument,
    SubsidyItem,
    SubsidyProgram,
    VehicleColor,
    VehicleInventory,
    IncentiveCampaign,
    IncentiveCampaignItem,
    VehicleBrand,
    VehicleFactoryModelCode,
    VehicleModel,
    VehicleModelFamily,
    VehiclePriceVersion,
    VehicleSettlementCostRule,
    canonical_vehicle_model_name,
    canonical_vehicle_model_number,
    normalize_legacy_master_value,
    normalize_vehicle_model_master_value,
    normalize_vehicle_identifier,
)
from .services.registration_fee import (
    ManualRegistrationFeeRequired,
    UnsupportedRegistrationFee,
    calculate_registration_fee,
    calculate_vehicle_registration_fee,
    compulsory_insurance,
    has_registration_rate_basis,
    normalized_insurance_period,
    registration_fee_date,
    registration_period_for,
)
from .services.installment_plan import resolve_installment_plan_option
from .services.audit_note import NOTE_HELP, NOTE_LABEL, note_or_summary
from .services.inventory_location import (
    current_location_value,
    home_location_map,
    location_choice_list,
    location_dealer_queryset,
)
from .services.dealer_regions import option_attrs as dealer_option_attrs
from .services.price_version import (
    recommended_price_from_snapshot,
    recommended_vehicle_price,
    resolve_vehicle_price_version,
)
from .services.positioned_template_pdf import PRINT_FIELD_CHOICES
from .services.vehicle_brands import brand_tree_sort_key
from .services.upload_validation import (
    validate_document_upload,
    validate_excel_upload,
    validate_image_upload,
    validate_subsidy_upload,
    validate_template_background,
)


PHONE_FIELDS = {"owner_phone"}
EMAIL_FIELDS = {"owner_email"}
LATIN_IDENTIFIER_FIELDS = {
    "owner_id_number",
    "trade_in_plate",
    "old_owner_id_number",
    "watched_numbers",
    "engine_number",
    "frame_number",
}
ENGLISH_TEXT_FIELDS = {"owner_name_en"}


def apply_mobile_keyboard_attrs(form):
    """Give mobile browsers the best available keyboard hint per field."""
    for field_name, field in form.fields.items():
        widget = field.widget
        if isinstance(widget, (forms.HiddenInput, forms.FileInput)):
            continue
        if widget.attrs.get("inputmode") == "numeric":
            continue  # 已指定數字鍵盤（例如 6 碼年月），不要被一般文字欄位覆蓋。
        if field_name in PHONE_FIELDS:
            widget.attrs.update(
                {
                    "inputmode": "tel",
                    "autocomplete": "tel",
                    "autocapitalize": "none",
                }
            )
        elif field_name in EMAIL_FIELDS:
            widget.attrs.update(
                {
                    "inputmode": "email",
                    "autocomplete": "email",
                    "autocapitalize": "none",
                    "spellcheck": "false",
                }
            )
        elif field_name in LATIN_IDENTIFIER_FIELDS:
            widget.attrs.update(
                {
                    "inputmode": "text",
                    "lang": "en",
                    "autocapitalize": "characters",
                    "spellcheck": "false",
                    "autocomplete": "off",
                }
            )
        elif field_name in ENGLISH_TEXT_FIELDS:
            widget.attrs.update(
                {
                    "inputmode": "text",
                    "lang": "en",
                    "autocapitalize": "words",
                    "spellcheck": "false",
                }
            )
        elif isinstance(field, forms.DecimalField):
            widget.attrs.setdefault("inputmode", "decimal")
        elif isinstance(field, forms.IntegerField):
            widget.attrs.setdefault("inputmode", "numeric")
        elif isinstance(widget, (forms.TextInput, forms.Textarea)):
            widget.attrs.update(
                {
                    "inputmode": "text",
                    "lang": "zh-Hant",
                    "autocapitalize": "none",
                }
            )


class DateInput(forms.DateInput):
    input_type = "date"

    def __init__(self, *args, **kwargs):
        kwargs.setdefault("format", "%Y-%m-%d")
        super().__init__(*args, **kwargs)


class IdPhotoInput(forms.ClearableFileInput):
    """證件照欄位（T-413）：不輸出 Django 預設的「目前：檔名／清除／修改」文字。

    畫面已有預覽、「查看原圖」與「移除照片」；清除勾選框照樣輸出（隱藏），送出的欄位名稱與行為不變。
    樣板放在專案 templates/，預設的表單 renderer 找不到，所以用專案的樣板引擎輸出。
    """

    template_name = "sales/widgets/id_photo_input.html"

    def _render(self, template_name, context, renderer=None):
        return mark_safe(render_to_string(template_name, context))


class YearMonthSelect(forms.Select):
    """出廠年月下拉（YYYY/MM）：由下個月往回 5 年、新到舊，免手打打錯（使用者 2026-10-12）。
    選項於顯示時才產生，跨月不需重啟；既有值不在範圍內時仍保留為選項，不會被清掉。"""

    def __init__(self, attrs=None, years_back=5):
        super().__init__(attrs)
        self.years_back = years_back

    def year_month_choices(self, current=""):
        today = timezone.localdate()
        year, month = (today.year + 1, 1) if today.month == 12 else (today.year, today.month + 1)
        values = []
        for _ in range(self.years_back * 12 + 2):
            values.append(f"{year:04d}/{month:02d}")
            year, month = (year - 1, 12) if month == 1 else (year, month - 1)
        if current and current not in values:
            values.insert(0, current)
        return [("", "請選擇出廠年月")] + [(value, value) for value in values]

    def get_context(self, name, value, attrs):
        current = value[0] if isinstance(value, (list, tuple)) and value else (value or "")
        self.choices = self.year_month_choices(str(current))
        return super().get_context(name, value, attrs)


YEAR_MONTH_MIN_YEAR = 1950


def year_month_hint(value):
    """6 碼年月旁的即時說明：合法時換算成「2013 年 9 月・民國 102 年」，跟 year-month-input.js 一致。"""
    if isinstance(value, datetime.date):
        year, month = value.year, value.month
    else:
        match = re.fullmatch(r"(\d{4})(\d{2})", str(value or ""))
        if not match:
            return "6 碼數字，例 201309"
        year, month = int(match[1]), int(match[2])
    roc = f"民國 {year - 1911} 年" if year > 1911 else ""
    return f"{year} 年 {month} 月・{roc}" if roc else f"{year} 年 {month} 月"


class YearMonthDateInput(forms.TextInput):
    """6 碼年月輸入（YYYYMM）：手機跳數字鍵盤，下方即時顯示換算或錯誤（year-month-input.js）。"""

    def __init__(self, attrs=None):
        base = {
            "inputmode": "numeric",
            "maxlength": "6",
            "pattern": r"(19[5-9]\d|20\d\d)(0[1-9]|1[0-2])",
            "placeholder": "例 201309",
            "autocomplete": "off",
            "enterkeyhint": "next",
            "data-year-month": "",
            # 「最近輸入」清單會蓋住即時說明，也可能記下打到一半的值；這格不需要。
            "data-no-recent-values": "",
        }
        super().__init__({**base, **(attrs or {})})

    def format_value(self, value):
        if isinstance(value, datetime.date):
            return f"{value.year:04d}{value.month:02d}"
        return super().format_value(value)

    def get_context(self, name, value, attrs):
        context = super().get_context(name, value, attrs)
        widget_attrs = context["widget"]["attrs"]
        if widget_attrs.get("id"):
            describedby = widget_attrs.get("aria-describedby", "")
            widget_attrs["aria-describedby"] = f"{describedby} {widget_attrs['id']}_ym".strip()
        return context

    def render(self, name, value, attrs=None, renderer=None):
        html = super().render(name, value, attrs, renderer)
        hint_id = f"{(attrs or {}).get('id') or self.attrs.get('id') or name}_ym"
        shown = value if isinstance(value, datetime.date) else self.format_value(value)
        return format_html('<span class="year-month-input">{}<small class="year-month-hint" id="{}" data-year-month-hint aria-live="polite">{}</small></span>',
                           html, hint_id, year_month_hint(shown))


class YearMonthDateField(forms.Field):
    """舊車出廠年月：直接打 6 碼數字 YYYYMM（例 201309），存成當月 1 日（使用者 2026-10-22 T-93）。
    資料庫維持日期欄位；正式站既有值全是當月 1 日，顯示回 YYYYMM 不會少資訊。也接受「2013/09」「2013-9」，貼上完整日期只取年月。"""

    widget = YearMonthDateInput
    default_error_messages = {
        "invalid": "請輸入 6 碼年月，例如 201309（2013 年 9 月）。",
        "month": "月份要在 01 到 12 之間。",
        "year": f"年份要在 {YEAR_MONTH_MIN_YEAR} 年到今年之間。",
        "future": "出廠年月不能晚於本月。",
    }

    def to_python(self, value):
        if value in self.empty_values:
            return None
        if isinstance(value, datetime.date):
            return value.replace(day=1)
        text = str(value).strip()
        match = re.fullmatch(r"(\d{4})(\d{2})", text) or re.fullmatch(
            r"(\d{4})\s*[/.\-年]\s*(\d{1,2})\s*月?(?:\s*[/.\-]\s*\d{1,2}\s*日?)?", text)
        if not match:
            raise ValidationError(self.error_messages["invalid"], code="invalid")
        year, month = int(match[1]), int(match[2])
        if not 1 <= month <= 12:
            raise ValidationError(self.error_messages["month"], code="month")
        today = timezone.localdate()
        if not YEAR_MONTH_MIN_YEAR <= year <= today.year:
            raise ValidationError(self.error_messages["year"], code="year")
        if (year, month) > (today.year, today.month):
            raise ValidationError(self.error_messages["future"], code="future")
        return datetime.date(year, month, 1)


class YearMonthTextField(YearMonthDateField):
    """快速進車的出廠年月（使用者 2026-11-09 T-138）：輸入與檢查跟 YearMonthDateField 相同，
    但庫存欄位存的是「YYYY/MM」文字，所以回傳文字，沒填回傳空字串。"""

    def to_python(self, value):
        date = super().to_python(value)
        return f"{date.year:04d}/{date.month:02d}" if date else ""


class OrderCommissionAttributionForm(forms.Form):
    commission_recipient = forms.ModelChoiceField(
        label="這台算給哪間車行", queryset=SalesSource.objects.none(), required=False,
        widget=forms.Select(attrs={
            "class": "form-control", "data-searchable-select": "1",
            "data-search-placeholder": "搜尋車行名稱",
            "data-searchable-include-empty": "1",
        }),
    )
    order_revision = forms.IntegerField(min_value=0, widget=forms.HiddenInput)

    def __init__(self, *args, order, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["commission_recipient"].queryset = SalesSource.objects.filter(
            Q(active=True) | Q(pk=order.commission_recipient_id),
            source_type=SalesSource.SourceType.DEALER,
        ).exclude(pk=order.source_id).order_by("name", "pk")
        self.fields["commission_recipient"].empty_label = (
            f"原銷售車行：{order.source}" if order.source_type == SalesOrder.SourceType.DEALER
            else "不指定車行（保留本店來源）"
        )
        self.initial.update(commission_recipient=order.commission_recipient_id, order_revision=order.revision)

    def clean(self):
        data = super().clean()
        if self.add_prefix("commission_recipient") not in self.data:
            self.add_error("commission_recipient", "請選擇歸屬車行，或選回原銷售車行。")
        return data


SOURCE_FIELD_COPY = {
    "store": {
        "label": "承辦人員",
        "placeholder": "輸入承辦人員姓名",
        "help": "選擇負責這張訂單的本店人員，會帶入本店人員傭金；可不指定。",
    },
    "other": {
        "label": "來源名稱",
        "placeholder": "輸入車行或平台名稱",
        "help": "選擇接到這張訂單的車行或網路平台。",
    },
}


def old_owner_different_field():
    """「新舊車主不同人」勾選（使用者 2026-10-22 T-84）：同一人居多，所以打勾＝不同人、不勾＝同一人。
    資料庫照舊存 old_owner_same_as_owner（意義不變），只有畫面反向；存檔時由 apply_old_owner_different 寫回。"""
    return forms.BooleanField(label="新舊車主不同人", required=False, help_text="同一人不用勾；舊車主是別人才勾，舊車主資料在訂單的補助步驟填。")


def apply_old_owner_different(form):
    if "old_owner_different" in form.fields and hasattr(form, "cleaned_data"):
        form.instance.old_owner_same_as_owner = not form.cleaned_data.get("old_owner_different")


NON_PERFORMANCE_SOURCE_ERROR = "代交車、中獎車只能是本店訂單。"
NON_PERFORMANCE_PAYMENT_ERROR = "代交車、中獎車的付款方式只能選現金。"
NON_PERFORMANCE_RECIPIENT_ERROR = "代交車、中獎車不能指定台數與傭金歸屬車行。"
NON_PERFORMANCE_KEEP_RECIPIENT_ERROR = (
    "這張單已指定台數與傭金歸屬車行，請先在頁首「變更車行」取消指定，才能改成代交車或中獎車。")


class SalesOrderForm(forms.ModelForm):
    old_owner_different = old_owner_different_field()
    assign_commission_to_other = forms.BooleanField(
        label="這台算給其他車行", required=False, widget=forms.HiddenInput,
    )
    vehicle_energy_type = forms.ChoiceField(
        label="動力類型",
        choices=VehicleModel.EnergyType.choices,
        required=False,
    )
    registration_calculated_total = forms.DecimalField(
        label="系統試算牌險合計",
        max_digits=12,
        decimal_places=0,
        required=False,
    )

    class Meta:
        model = SalesOrder
        fields = [
            "source_type",
            "source",
            "commission_recipient",
            "owner_type",
            "owner_name",
            "owner_name_en",
            "owner_phone",
            "owner_email",
            "owner_birth_date",
            "owner_nationality",
            "owner_address",
            "owner_id_number",
            "residence_expiry",
            "id_front",
            "id_back",
            "id_verified",
            "vehicle_model",
            "color",
            "transaction_type",
            "registration_date",
            "compulsory_insurance_period",
            "registration_plate_fee",
            "registration_license_fee",
            "registration_inspection_fee",
            "road_maintenance_fee",
            "license_tax_fee",
            "compulsory_insurance_fee",
            "plate_selection_fee",
            "lien_registration_fee",
            "registration_calculated_total",
            "payment_type",
            "payment_splits",
            "vehicle_price",
            "plate_insurance_fee",
            "installment_opening_fee",
            "deposit_amount",
            "deposit_date",
            "deposit_method",
            "installment_company",
            "installment_custom",
            "installment_periods",
            "installment_monthly",
            "is_trade_in_subsidy",
            "plate_choice",
            "watched_numbers",
            "plate_preference_note",
            "delivery_method",
            "delivery_destination",
            "note",
        ]
        widgets = {
            "payment_type": forms.HiddenInput(),
            "payment_splits": forms.HiddenInput(),
            "owner_birth_date": DateInput(),
            "residence_expiry": DateInput(),
            "deposit_date": DateInput(),
            "registration_date": DateInput(),
            "owner_address": forms.Textarea(attrs={"rows": 2}),
            "note": forms.Textarea(attrs={"rows": 3}),
            # 單行輸入、以「、」分隔（使用者 2026-10-22 T-67）；存檔仍是一行一個號碼。
            "watched_numbers": forms.TextInput(
                attrs={
                    "placeholder": "依志願序，用「、」分隔，例如 8899、9988",
                    "autocomplete": "off",
                }
            ),
            "plate_preference_note": forms.Textarea(
                attrs={"rows": 2, "placeholder": "例如：不要諧音、避開 4、尾數要大"}
            ),
            "id_front": IdPhotoInput(
                attrs={"accept": "image/*"}
            ),
            "id_back": IdPhotoInput(
                attrs={"accept": "image/*"}
            ),
        }

    def __init__(self, *args, **kwargs):
        provided_initial = dict(kwargs.get("initial") or {})
        super().__init__(*args, **kwargs)
        # 新單的訂金日期不帶模型預設的今天（T-130，使用者 2026-11-07）：有填訂金就自己選日期。
        if not self.is_bound and not self.instance.pk and not provided_initial.get("deposit_date") and "deposit_date" in self.fields:
            self.initial["deposit_date"] = None
        # 新單預設同一人（不勾）；既有訂單依存的值反向帶入。
        self.initial.setdefault("old_owner_different", bool(self.instance.pk) and not self.instance.old_owner_same_as_owner)
        self._initial_vehicle_model_id = self.instance.vehicle_model_id
        if "watched_numbers" in self.fields and self.initial.get("watched_numbers"):
            self.initial["watched_numbers"] = "、".join(SalesOrder.split_watched_numbers(self.initial["watched_numbers"]))
        if not self.is_bound:
            blank_numeric_fields = (
                "vehicle_price",
                "plate_insurance_fee",
                "installment_opening_fee",
                "deposit_amount",
                "installment_periods",
                "installment_monthly",
                "plate_selection_fee",
                "lien_registration_fee",
            )
            for field_name in blank_numeric_fields:
                if field_name not in self.initial:
                    self.fields[field_name].initial = None
        selected_source_type = (
            self.data.get("source_type")
            if self.is_bound
            else self.initial.get("source_type") or self.instance.source_type or SalesOrder.SourceType.STORE
        )
        self.fields["source"].queryset = SalesSource.objects.filter(
            active=True,
            source_type=selected_source_type,
        )
        self.fields["source"].required = False
        self.commission_attribution_locked = bool(
            self.instance.pk and self.instance.dealer_volume_bonus_allocations.exists()
        )
        if self.instance.pk:
            # 領牌日只在「領牌」步驟填寫；訂單表單裡的領牌日是載入頁面時的隱藏舊值（給前端試算用），
            # 存檔一律沿用資料庫現值，免得領牌步驟剛存的實際領牌日被訂單自動儲存蓋回舊值（使用者 2026-11-07 T-127 p6）。
            self.fields["registration_date"].disabled = True
        self.fields["commission_recipient"].queryset = SalesSource.objects.filter(
            Q(active=True) | Q(pk=self.instance.commission_recipient_id),
            source_type=SalesSource.SourceType.DEALER,
        ).order_by("name", "pk")
        self.initial.setdefault("assign_commission_to_other", bool(
            self.initial.get("commission_recipient") or self.instance.commission_recipient_id
        ))
        self.fields["commission_recipient"].empty_label = "搜尋或選擇歸屬車行"
        self.fields["commission_recipient"].help_text = ""
        if self.commission_attribution_locked:
            self.fields["commission_recipient"].disabled = True
            self.fields["assign_commission_to_other"].disabled = True
        # 本店單的來源是承辦人員（帶本店人員傭金），車行／網路平台才是來源名稱（使用者 2026-10-16）。
        source_copy_kind = "store" if selected_source_type == SalesOrder.SourceType.STORE else "other"
        source_copy = SOURCE_FIELD_COPY[source_copy_kind]
        self.fields["source"].label = source_copy["label"]
        self.fields["source"].help_text = source_copy["help"]
        # 選項文字含車型名稱：一次帶出車型，避免每個車色各查一次（T-59）。
        self.fields["color"].queryset = VehicleColor.objects.filter(active=True).select_related("vehicle_model")
        self.fields["registration_date"].required = False
        self.fields["compulsory_insurance_period"].initial = (
            SalesOrder.CompulsoryInsurancePeriod.ONE_YEAR
        )
        self.fields["compulsory_insurance_period"].required = False
        self.fields["plate_selection_fee"].required = False
        self.fields["lien_registration_fee"].required = False
        if self.instance.pk and self.instance.vehicle_model_id:
            self.fields["vehicle_energy_type"].initial = (
                self.instance.vehicle_model.energy_type
            )
        for field in self.fields.values():
            field.widget.attrs.setdefault("class", "form-control")
        searchable_selects = {
            "source": source_copy["placeholder"],
            "commission_recipient": "輸入歸屬車行名稱",
            "vehicle_model": "輸入品牌、車型、型號或年份",
            "color": "輸入車色名稱",
        }
        for field_name, placeholder in searchable_selects.items():
            self.fields[field_name].widget.attrs.update(
                {
                    "data-searchable-select": "1",
                    "data-search-placeholder": placeholder,
                }
            )
        # 前端切換訂單來源時依此切換標題、搜尋提示與說明（_order_form_scripts.html）。
        self.fields["source"].widget.attrs.update({
            "data-source-copy-kind": source_copy_kind,
        } | {
            f"data-{kind}-{key}": value
            for kind, copy in SOURCE_FIELD_COPY.items()
            for key, value in copy.items()
        })
        apply_mobile_keyboard_attrs(self)
        for field_name in (
            "registration_plate_fee",
            "registration_license_fee",
            "registration_inspection_fee",
            "road_maintenance_fee",
            "license_tax_fee",
            "compulsory_insurance_fee",
            "registration_calculated_total",
        ):
            self.fields[field_name].required = False
            if field_name == "registration_calculated_total":
                self.fields[field_name].widget.attrs["readonly"] = True
                self.fields[field_name].widget.attrs["tabindex"] = "-1"
        self.fields["plate_insurance_fee"].required = False
        # 空白＝照系統試算、0＝免收、正數＝照填（使用者 2026-10-19）；照試算的訂單顯示空白。
        # 畫面只寫「牌險費」一格，不加 placeholder 與說明，規則寫在 BUSINESS_RULES 與手冊（使用者 2026-10-20）。
        self.fields["plate_insurance_fee"].label = "牌險費"
        self.fields["plate_insurance_fee"].help_text = ""
        self.fields["delivery_destination"].help_text = "客人還沒決定可先留空，交車前再補上。"
        auto_plate_fee = self.instance.pk and self.instance.plate_insurance_auto
        if auto_plate_fee and not self.is_bound:
            self.initial["plate_insurance_fee"] = None
        self.fields["plate_insurance_fee"].widget.attrs.update(
            min="0",
            # 前端試算油車規費用：沒有領牌日時依訂單日（新單為今天）預估。
            **{"data-estimate-date": (self.instance.order_date or timezone.localdate()).isoformat(),
               "data-estimate": f"{self.instance.plate_insurance_fee:.0f}" if auto_plate_fee else ""},
        )
        # 動保設定費不再於建單填寫（使用者 2026-10-15），保留舊值不被清空。
        self.fields["lien_registration_fee"].widget = forms.HiddenInput()
        # 前端會立即帶入售價；後端仍以同一版本解析補齊，避免網路或 JS
        # 暫時失敗時讓使用者建立出缺少車價的訂單。
        self.fields["vehicle_price"].required = False
        # 付款方式改為多筆明細（使用者 2026-10-16）：計價基準與車價由明細推導，不再單獨填寫。
        self.fields["payment_type"].required = False
        self.fields["payment_splits"].required = False
        self.fields["vehicle_price"].widget = forms.HiddenInput(attrs=self.fields["vehicle_price"].widget.attrs)
        # 草稿以 POST 原文保存，initial 的付款明細是 JSON 字串；先解回清單，避免 HiddenInput 再編碼一次。
        raw_splits = self.initial.get("payment_splits")
        if isinstance(raw_splits, str):
            try:
                self.initial["payment_splits"] = json.loads(raw_splits) if raw_splits.strip() else []
            except ValueError:
                self.initial["payment_splits"] = []
        self.fields["payment_splits"].widget.attrs["data-split-methods"] = json.dumps(
            [{"value": value, "label": label} for value, label in SalesOrder.PaymentSplitMethod.choices],
            ensure_ascii=False,
        )
        for field_name in (
            "installment_company",
            "installment_periods",
            "installment_opening_fee",
            "installment_monthly",
        ):
            self.fields[field_name].required = False
        self.fields["id_verified"].widget.attrs["class"] = "form-check"
        self.fields["is_trade_in_subsidy"].widget.attrs["class"] = "form-check"
        self.fields["old_owner_different"].widget.attrs["class"] = "form-check"
        # 補助方案多選（主檔設定）；選了就帶入訂單的補助項目，金額可在補助分頁修改。
        linked_program_ids = (
            list(self.instance.subsidy_items.filter(program__isnull=False).values_list("program_id", flat=True))
            if self.instance.pk else []
        )
        # 只列出符合車種的方案（油車／電動車），已帶入本單的方案一律保留。
        program_kind = self.subsidy_vehicle_kind()
        program_filter = Q(active=True)
        if program_kind:
            program_filter &= Q(vehicle_kind__in=["", program_kind])
        self.fields["subsidy_programs"] = forms.ModelMultipleChoiceField(
            label="申請補助（可多選）",
            queryset=SubsidyProgram.objects.filter(program_filter | Q(pk__in=linked_program_ids)),
            required=False,
            widget=forms.CheckboxSelectMultiple(attrs={"class": "subsidy-program-choice"}),
            initial=linked_program_ids,
        )
        # 政府偶有清單外的補助名稱：勾「其他」自行填寫，送出後建立同名補助項目（類別「其他」）。
        self.fields["subsidy_other"] = forms.CharField(
            label="其他補助名稱", max_length=160, required=False,
            help_text="多個補助以「、」分開；金額之後在訂單的補助分頁填寫。",
            widget=forms.TextInput(attrs={"placeholder": "例如：縣市加碼補助"}),
        )
        # 開單只卡後續流程真正用到的欄位（使用者 2026-10-14）：電話、地址可之後補；
        # 交車方式在交車完成時會再選一次。證件號碼仍必填（客戶依證件號碼歸戶）。
        for field_name in ("owner_phone", "owner_address", "delivery_method"):
            self.fields[field_name].required = False
        # 相容功能上線前建立的草稿與舊版表單送出；新畫面仍會顯示選項。
        self.fields["transaction_type"].required = False
        self.fields["transaction_type"].initial = SalesOrder.TransactionType.REGULAR_NEW
        # 交易類型結案前可改（T-320）；結案後鎖定，免得事後把單移進或移出業績。
        if self.instance.pk and self.instance.is_closed:
            self.fields["transaction_type"].disabled = True

    def _clean_payment_splits(self, data, is_platform):
        """整理付款方式明細：[{method, amount}]，金額空白＝待帶入售價（只允許單筆）。"""
        if is_platform:
            return []
        raw = data.get("payment_splits")
        if raw in (None, "", []):
            # 未送明細（舊版畫面、草稿與 API）：以單一付款方式與車價視為一筆。
            price = data.get("vehicle_price")
            method = data.get("payment_type") or SalesOrder.PaymentType.CASH
            return [{"method": method, "amount": None if price is None else int(price)}]
        methods = set(SalesOrder.PaymentSplitMethod.values)
        rows = []
        for item in raw if isinstance(raw, list) else [None]:
            if not isinstance(item, dict) or item.get("method") not in methods:
                self.add_error("payment_splits", "請為每一筆選擇付款方式（現金、刷卡、匯款或分期）。")
                return []
            amount = item.get("amount")
            if amount in (None, ""):
                amount = None
            else:
                try:
                    amount = Decimal(str(amount).replace(",", "").strip())
                except (InvalidOperation, ValueError):
                    amount = Decimal("-1")
                if amount < 0 or amount != amount.to_integral_value():
                    self.add_error("payment_splits", "付款金額須為 0 或正整數。")
                    return []
                amount = int(amount)
            rows.append({"method": item["method"], "amount": amount})
        if len(rows) > 1 and any(row["amount"] is None for row in rows):
            self.add_error("payment_splits", "有多種付款方式時，每一筆都要填金額。")
            return []
        return rows

    def clean_id_front(self):
        return validate_image_upload(self.cleaned_data.get("id_front"))

    def clean_id_back(self):
        return validate_image_upload(self.cleaned_data.get("id_back"))


    def subsidy_vehicle_kind(self):
        """補助方案的車種：油車為 gas，其他能源都算電動車；還沒選車時回傳空字串（列出全部）。"""
        energy = ""
        model_id = self.data.get(self.add_prefix("vehicle_model")) if self.is_bound else self.initial.get("vehicle_model")
        if model_id and str(model_id).isdigit():
            energy = VehicleModel.objects.filter(pk=model_id).values_list("energy_type", flat=True).first() or ""
        if not energy:
            energy = (self.data.get(self.add_prefix("vehicle_energy_type")) if self.is_bound else "") or self.initial.get("vehicle_energy_type", "")
        if not energy and self.instance.pk and self.instance.vehicle_model_id:
            energy = self.instance.vehicle_model.energy_type
        if not energy:
            return ""
        return SubsidyProgram.VehicleKind.GAS if energy == VehicleModel.EnergyType.GAS else SubsidyProgram.VehicleKind.ELECTRIC

    def clean_subsidy_programs(self):
        programs = list(self.cleaned_data.get("subsidy_programs") or [])
        seen = {}
        for program in programs:
            if program.exclusive_group:
                if program.exclusive_group in seen:
                    raise forms.ValidationError(
                        f"「{seen[program.exclusive_group]}」與「{program.name}」只能擇一。"
                    )
                seen[program.exclusive_group] = program.name
        return self.cleaned_data.get("subsidy_programs")

    def clean_watched_numbers(self):
        """號碼與順序沒變就保留原文（不產生修改紀錄、不改簽署內容）；有改才存成一行一個號碼。"""
        numbers = SalesOrder.split_watched_numbers(self.cleaned_data.get("watched_numbers"))
        original = self.instance.watched_numbers if self.instance.pk else ""
        if numbers == SalesOrder.split_watched_numbers(original):
            return original
        return "\n".join(numbers)

    def _post_clean(self):
        apply_old_owner_different(self)
        super()._post_clean()

    def clean(self):
        data = super().clean()
        if not data.get("transaction_type"):
            data["transaction_type"] = SalesOrder.TransactionType.REGULAR_NEW
            self.cleaned_data["transaction_type"] = SalesOrder.TransactionType.REGULAR_NEW
        source_type = data.get("source_type")
        source = data.get("source")
        if source and source.source_type != source_type:
            self.add_error("source", "來源名稱與選擇的訂單來源不一致。")
        # 代交車、中獎車（T-320）：只能本店單、付款只能現金、不能指定台數與傭金歸屬車行；車價固定 0（下方）。
        # Excel 匯入單是已結清的歷史（正式站 3 張匯入的中獎車），只改報表歸類，不回頭套用這些限制。
        non_performance = (data.get("transaction_type") in SalesOrder.NON_PERFORMANCE_TRANSACTION_TYPES
                           and not (self.instance.pk and hasattr(self.instance, "legacy_snapshot")))
        if non_performance and source_type and source_type != SalesOrder.SourceType.STORE:
            self.add_error("source_type", NON_PERFORMANCE_SOURCE_ERROR)
        # 舊版表單／草稿未帶新開關時，保留已存歸屬；明確關閉才清除。
        enabled = data.get("assign_commission_to_other")
        if self.is_bound and self.data.get("commission_recipient_nojs") == "1":
            enabled = bool(data.get("commission_recipient"))
        if self.is_bound and "assign_commission_to_other" not in self.data and not self.instance.pk:
            enabled = bool(data.get("commission_recipient"))
        if self.is_bound and "assign_commission_to_other" not in self.data and self.instance.pk:
            data["commission_recipient"] = self.instance.commission_recipient
            enabled = bool(self.instance.commission_recipient_id)
        if not enabled or source_type not in {SalesOrder.SourceType.DEALER, SalesOrder.SourceType.STORE}:
            data["commission_recipient"] = None
        elif not data.get("commission_recipient"):
            self.add_error("commission_recipient", "請選擇這台的台數與傭金歸屬車行。")
        elif source and data["commission_recipient"].pk == source.pk:
            data["commission_recipient"] = None
        if non_performance and data.get("commission_recipient"):
            if self.is_bound and "assign_commission_to_other" not in self.data and self.instance.pk:
                # 訂單頁的歸屬在頁首另一張表單：錯誤掛在看得到的交易類型欄。
                self.add_error("transaction_type", NON_PERFORMANCE_KEEP_RECIPIENT_ERROR)
            else:
                self.add_error("commission_recipient", NON_PERFORMANCE_RECIPIENT_ERROR)

        model = data.get("vehicle_model")
        selected_energy_type = data.get("vehicle_energy_type")
        if model and selected_energy_type and model.energy_type != selected_energy_type:
            self.add_error("vehicle_model", "所選車型與動力類型不一致。")
        if model and not selected_energy_type:
            data["vehicle_energy_type"] = model.energy_type
            self.cleaned_data["vehicle_energy_type"] = model.energy_type
        color = data.get("color")
        if model and color and color.vehicle_model_id != model.id:
            self.add_error("color", "請選擇此車型可用的車色。")

        installment_fields = (
            "installment_company",
            "installment_periods",
            "installment_opening_fee",
            "installment_monthly",
        )
        # 網路平台訂單車款由平台收（使用者 2026-10-15 選 A）：不選付款方式、不帶售價，
        # 客人只付牌險、選號、其他費用與配件；車輛成本照常帶入，平台撥款在收支「實際撥款」記錄。
        is_platform = source_type == SalesOrder.SourceType.PLATFORM
        if is_platform:
            data["payment_type"] = SalesOrder.PaymentType.CASH
            self.cleaned_data["payment_type"] = SalesOrder.PaymentType.CASH
            self.errors.pop("payment_type", None)
        payment_splits = self._clean_payment_splits(data, is_platform)
        if non_performance and not is_platform:
            if any(row["method"] != SalesOrder.PaymentSplitMethod.CASH for row in payment_splits):
                self.add_error("payment_splits", NON_PERFORMANCE_PAYMENT_ERROR)
            payment_splits = [{"method": SalesOrder.PaymentSplitMethod.CASH, "amount": 0}]
        if payment_splits:
            payment_type = SalesOrder.payment_type_for_splits(payment_splits)
            data["payment_type"] = self.cleaned_data["payment_type"] = payment_type
            self.errors.pop("payment_type", None)
            amounts = [row["amount"] for row in payment_splits]
            if not self.fields["vehicle_price"].disabled:
                total = Decimal(sum(amounts)) if None not in amounts else None
                data["vehicle_price"] = self.cleaned_data["vehicle_price"] = total
        elif not data.get("payment_type"):
            data["payment_type"] = self.cleaned_data["payment_type"] = SalesOrder.PaymentType.CASH
        if data.get("payment_type") == SalesOrder.PaymentType.INSTALLMENT:
            option = resolve_installment_plan_option(
                model.pk if model else None,
                data.get("order_date") or self.instance.order_date or timezone.localdate(),
                data.get("installment_periods"),
            )
            if option and not data.get("installment_custom"):
                defaults = {
                    "installment_company": option.company.name,
                    "installment_opening_fee": option.opening_fee,
                    "installment_monthly": option.monthly_amount,
                }
                for field_name, value in defaults.items():
                    if data.get(field_name) in (None, ""):
                        data[field_name] = value
                        self.cleaned_data[field_name] = value
            for field_name in installment_fields:
                if data.get(field_name) in (None, ""):
                    self.add_error(field_name, "選擇分期付款時，此欄位為必填。")
            if data.get("installment_custom"):
                for field_name in ("installment_periods", "installment_monthly"):
                    if data.get(field_name) is not None and data[field_name] <= 0:
                        self.add_error(field_name, "自訂分期的期數與每期金額必須大於零。")
                if data.get("installment_opening_fee") is not None and data["installment_opening_fee"] < 0:
                    self.add_error("installment_opening_fee", "開辦費不可為負數。")
        else:
            data["installment_custom"] = False
            for field_name in installment_fields:
                value = "" if field_name == "installment_company" else 0
                data[field_name] = value
                self.cleaned_data[field_name] = value

        same_existing_model = bool(
            self.instance.pk
            and model
            and model.pk == self._initial_vehicle_model_id
            and self.instance.price_snapshot
        )
        if same_existing_model:
            recommended_price, _recommended_label = recommended_price_from_snapshot(
                self.instance.price_snapshot,
                data.get("payment_type"),
            )
        else:
            price_version = resolve_vehicle_price_version(
                model.pk if model else None,
                self.instance.order_date or timezone.localdate(),
            )
            recommended_price, _recommended_label = recommended_vehicle_price(
                price_version,
                data.get("payment_type"),
            )
        submitted_price = data.get("vehicle_price")
        if is_platform or non_performance:
            submitted_price = recommended_price = Decimal("0")
            data["vehicle_price"] = self.cleaned_data["vehicle_price"] = Decimal("0")
            self.errors.pop("vehicle_price", None)
        if submitted_price is None:
            if recommended_price is not None:
                submitted_price = recommended_price
                data["vehicle_price"] = recommended_price
                self.cleaned_data["vehicle_price"] = recommended_price
            else:
                self.add_error(
                    "vehicle_price",
                    "此車型沒有可帶入的售價版本，請輸入本次成交車價。",
                )
        final_price = data.get("vehicle_price")
        if payment_splits and final_price is not None:
            if len(payment_splits) == 1:
                payment_splits[0]["amount"] = int(final_price)
            elif sum(row["amount"] for row in payment_splits) != final_price:
                self.add_error(
                    "payment_splits",
                    f"沒有調價權限：各筆付款金額加總須等於車價 ${int(final_price):,}。",
                )
        data["payment_splits"] = self.cleaned_data["payment_splits"] = payment_splits
        # 成交車價與系統建議不同時不再要求填原因（使用者 2026-10-21 T-39），前後值由異動紀錄保留。

        registration_date = data.get("registration_date")
        insurance_period = (
            data.get("compulsory_insurance_period")
            or SalesOrder.CompulsoryInsurancePeriod.ONE_YEAR
        )
        data["compulsory_insurance_period"] = insurance_period
        self.cleaned_data["compulsory_insurance_period"] = insurance_period
        for field_name in ("plate_selection_fee", "lien_registration_fee"):
            if data.get(field_name) is None:
                data[field_name] = 0
                self.cleaned_data[field_name] = 0
        # 只有「指定號碼」收選號費；其他選號方式欄位隱藏，送出的殘值一律歸零（使用者 2026-10-17）。
        plate_choice = data.get("plate_choice")
        if plate_choice and plate_choice != SalesOrder.PlateChoice.WATCH:
            data["plate_selection_fee"] = 0
            self.cleaned_data["plate_selection_fee"] = 0
        # 牌險費不含選號與動保設定（使用者 2026-10-15）。三種狀態由輸入推導（使用者 2026-10-19）：
        # 空白＝照系統試算（牌險費存試算合計、領牌時重算）；0＝不向客人收；正數＝照填的收，試算不覆蓋。
        # 接待模式不開放財務欄位：新單照系統試算；沒有送出這個欄位時維持原狀態。
        is_gas = bool(model and model.energy_type == VehicleModel.EnergyType.GAS)
        plate_field_locked = self.fields["plate_insurance_fee"].disabled
        if plate_field_locked or self.add_prefix("plate_insurance_fee") not in self.data:
            plate_auto = self.instance.plate_insurance_auto if self.instance.pk else True
            if self.instance.pk and not plate_auto:
                data["plate_insurance_fee"] = self.instance.plate_insurance_fee
        else:
            plate_auto = data.get("plate_insurance_fee") is None
        # 分期單（本店、車行都算）留空＝不向客人收，牌險由本店吸收：支出照列、收入 0（T-195，使用者 2026-11-16）；
        # 客人或車行確實要付時由人員填正數。既有照試算的分期單存檔時維持原狀，不悄悄改成 0。
        if (
            plate_auto
            and data.get("payment_type") == SalesOrder.PaymentType.INSTALLMENT
            and not (
                self.instance.pk
                and self.instance.plate_insurance_auto
                and self.instance.payment_type == SalesOrder.PaymentType.INSTALLMENT
            )
        ):
            plate_auto = False
            data["plate_insurance_fee"] = self.cleaned_data["plate_insurance_fee"] = Decimal("0")
        if data.get("plate_insurance_fee") is not None and data["plate_insurance_fee"] < 0:
            self.add_error("plate_insurance_fee", "牌險費不可小於零。")
        preserve_completed_registration = bool(
            self.instance.pk and self.instance.is_delivered and model
            and model.pk == self._initial_vehicle_model_id
            and all(data.get(name) == getattr(self.instance, name) for name in (
                "registration_date", "plate_selection_fee", "lien_registration_fee",
            ))
            # 微電車一律三年（T-339）：舊單存的一年與畫面送回的三年視為同一期間，保留完成時的牌險、強制險金額。
            and normalized_insurance_period(model, insurance_period)
            == normalized_insurance_period(model, self.instance.compulsory_insurance_period)
        )
        if preserve_completed_registration:
            insurance_period = normalized_insurance_period(model, insurance_period)
            data["compulsory_insurance_period"] = insurance_period
            self.cleaned_data["compulsory_insurance_period"] = insurance_period
            for name in (
                "registration_plate_fee", "registration_license_fee", "registration_inspection_fee",
                "road_maintenance_fee", "license_tax_fee", "compulsory_insurance_fee", "registration_calculated_total",
            ):
                data[name] = getattr(self.instance, name)
            if data.get("plate_insurance_fee") is None:
                data["plate_insurance_fee"] = self.instance.plate_insurance_fee
        elif model and model.energy_type in VehicleModel.EnergyType.values:
            reference_date = (
                data.get("order_date") or self.instance.order_date or timezone.localdate()
            )
            insurance_period = registration_period_for(
                model, registration_date or reference_date, insurance_period
            )
            data["compulsory_insurance_period"] = insurance_period
            self.cleaned_data["compulsory_insurance_period"] = insurance_period
            rate_date = registration_fee_date(
                model, registration_date, reference_date, insurance_period
            )
            if (
                model.energy_type == VehicleModel.EnergyType.GAS
                and insurance_period == SalesOrder.CompulsoryInsurancePeriod.THREE_YEARS
            ):
                self.add_error("compulsory_insurance_period", "油車強制險只能選一年或兩年。")
            elif rate_date and has_registration_rate_basis(model, rate_date, insurance_period):
                try:
                    result = calculate_vehicle_registration_fee(
                        model,
                        rate_date,
                        insurance_period,
                    )
                except ManualRegistrationFeeRequired:
                    self.instance.registration_rate_class = "MANUAL"
                    self.instance.registration_calculated_total = 0
                    for field_name in (
                        "registration_plate_fee",
                        "registration_license_fee",
                        "registration_inspection_fee",
                        "road_maintenance_fee",
                        "license_tax_fee",
                        "compulsory_insurance_fee",
                        "registration_calculated_total",
                    ):
                        data[field_name] = 0
                        self.cleaned_data[field_name] = 0
                except UnsupportedRegistrationFee as exc:
                    self.add_error("vehicle_model", str(exc))
                else:
                    calculated_fields = {
                        "registration_rate_class": result.rate_class,
                        "registration_plate_fee": result.plate_fee,
                        "registration_license_fee": result.license_fee,
                        "registration_inspection_fee": result.inspection_fee,
                        "road_maintenance_fee": result.road_maintenance_fee,
                        "license_tax_fee": result.license_tax_fee,
                        "compulsory_insurance_fee": result.compulsory_insurance_fee,
                    }
                    for field_name, value in calculated_fields.items():
                        data[field_name] = value
                        self.cleaned_data[field_name] = value
                    calculated_total = result.fixed_and_variable_total
                    data["registration_calculated_total"] = calculated_total
                    self.cleaned_data["registration_calculated_total"] = (
                        calculated_total
                    )
                    self.instance.registration_rate_class = result.rate_class
                    self.instance.registration_calculated_total = calculated_total
            else:
                # 油車沒有排氣量（或微電車沒有固定規則）：規費無法試算，牌險依人員輸入，牌險手續費暫不計。
                self.instance.registration_rate_class = ""
                self.instance.registration_calculated_total = 0
                data["registration_calculated_total"] = Decimal("0")
                self.cleaned_data["registration_calculated_total"] = Decimal("0")
                if is_gas and model.displacement_cc:
                    # 油車強制險只看排氣量與年期，未排領牌日也先帶入，收支的強制險收支才有預設值。
                    try:
                        insurance_fee = compulsory_insurance(model.displacement_cc, int(insurance_period))
                    except UnsupportedRegistrationFee:
                        insurance_fee = None
                    if insurance_fee is not None:
                        data["compulsory_insurance_fee"] = insurance_fee
                        self.cleaned_data["compulsory_insurance_fee"] = insurance_fee
        elif model:
            self.instance.registration_rate_class = ""
            self.instance.registration_calculated_total = 0
            for field_name in (
                "registration_plate_fee",
                "registration_license_fee",
                "registration_inspection_fee",
                "road_maintenance_fee",
                "license_tax_fee",
                "compulsory_insurance_fee",
                "registration_calculated_total",
            ):
                data[field_name] = 0
                self.cleaned_data[field_name] = 0

        # 前端會把唯讀試算欄位送成空字串，DecimalField 會清理為 None，但模型欄位不接受 null；
        # 統一以 0 表示「尚未產生試算金額」，後續填入領牌日期時仍會重新試算。
        if data.get("registration_calculated_total") is None:
            data["registration_calculated_total"] = self.cleaned_data["registration_calculated_total"] = Decimal("0")
        if plate_auto:
            # 照系統試算：牌險費＝試算合計（油車沒有領牌日依訂單日預估；電動類依品牌規則）。
            # 配件用「贈送」選了強制險（T-309）：牌險費＝試算合計－強制險；這次存檔才加刪的贈送在配件存好後再套一次（order_save）。
            from sales.services.compulsory_gift import auto_plate_fee, compulsory_insurance_gifted
            self.compulsory_gifted_before = compulsory_insurance_gifted(self.instance)
            data["plate_insurance_fee"] = self.cleaned_data["plate_insurance_fee"] = auto_plate_fee(
                data["registration_calculated_total"], data.get("compulsory_insurance_fee"), self.compulsory_gifted_before,
            )
            if (
                self.instance.registration_rate_class == "MANUAL"
                and not plate_field_locked
            ):
                self.add_error("plate_insurance_fee", "此車款的牌險要依單據計算，請填寫牌險費。")
        self.instance.plate_insurance_auto = plate_auto

        # 牌險明細一律由系統試算（使用者 2026-10-21 T-38）：不再自行調整明細、不填調整原因；
        # 舊資料的 registration_manual／registration_adjustment_reason 保留在資料庫，表單不再讀寫。

        # 送達地點／託運目的地建單時不必填：客人可能還沒決定送到哪裡（使用者 2026-10-20）；
        # 交車頁會提醒尚未填寫，實際交付時由交付核對（DeliveryCompletionForm）要求填寫。

        # 證件照片與人工核對改為選填（使用者 2026-10-14）：後續流程沒有任何步驟依賴，簽署前也不必補齊。

        # 證件號碼格式（UAT U-05，使用者 2026-11-03 選 A）：只檢查新單與有改動的證號／車主類型，
        # 既有訂單沿用舊值時不擋，訂單頁自動儲存其他欄位不會被舊資料卡住。
        id_number = (data.get("owner_id_number") or "").strip().upper()
        owner_type = data.get("owner_type")
        if id_number and (
            not self.instance.pk
            or id_number != (self.instance.owner_id_number or "").strip().upper()
            or owner_type != self.instance.owner_type
        ):
            from sales.services.identity_number import owner_id_number_problem
            problem = owner_id_number_problem(owner_type, id_number)
            if problem:
                self.add_error("owner_id_number", problem)
        return data


class SalesSourceForm(forms.ModelForm):
    line_group_presence = forms.ChoiceField(
        label="是否有 LINE 群組",
        choices=(("no", "沒有群組"), ("yes", "有 LINE 群組")),
        widget=forms.RadioSelect,
        required=False,
    )

    class Meta:
        model = SalesSource
        fields = [
            "name", "responsible_person", "phone",
            "phone_secondary", "mobile", "other_contact", "address",
            "city", "district", "sym_vehicle_capacity",
            "suzuki_vehicle_capacity", "holiday_gift", "note", "active",
        ]
        widgets = {
            "other_contact": forms.TextInput(
                attrs={"placeholder": "例如：傳真、Email 或其他聯繫方式"}
            ),
            "note": forms.Textarea(
                attrs={
                    "rows": 3,
                    "placeholder": "例如：聯繫習慣、合作注意事項或其他需要記錄的資料",
                }
            ),
            "city": forms.HiddenInput(),
            "district": forms.HiddenInput(),
        }

    def __init__(self, *args, source_type=None, **kwargs):
        super().__init__(*args, **kwargs)
        # 通路類別由來源類型自動帶入；類型取自既有資料或進入的清單。
        valid_types = {value for value, _ in SalesSource.SourceType.choices}
        behavior = self.instance.source_type or (
            source_type if source_type in valid_types else SalesSource.SourceType.DEALER
        )
        self.source_type = behavior
        self.instance.source_type = behavior
        self.fields["name"].label = {
            SalesSource.SourceType.DEALER: "車行名稱",
            SalesSource.SourceType.PLATFORM: "平台名稱",
            SalesSource.SourceType.STORE: "人員名稱",
        }.get(behavior, "名稱")
        self.fields["line_group_presence"].initial = (
            "yes" if self.instance.has_line_group else "no"
        )
        if behavior == SalesSource.SourceType.PLATFORM:
            # 網路平台不送年節禮（使用者 2026-11-17，T-202）：不顯示勾選，資料欄位保留不動。
            self.fields.pop("holiday_gift")
        for field in self.fields.values():
            field.widget.attrs.setdefault("class", "form-control")
        apply_mobile_keyboard_attrs(self)

    def clean(self):
        from sales.services.taiwan_address import infer_taiwan_region, is_valid_district

        cleaned_data = super().clean()
        is_dealer = self.source_type == SalesSource.SourceType.DEALER
        has_line_group = (
            is_dealer and cleaned_data.get("line_group_presence") == "yes"
        )
        self.instance.has_line_group = has_line_group
        address = cleaned_data.get("address", "")
        if is_dealer:
            city, district = infer_taiwan_region(address)
            cleaned_data["city"] = city
            cleaned_data["district"] = district
            self.instance.city = city
            self.instance.district = district
        else:
            city = cleaned_data.get("city", "")
            district = (cleaned_data.get("district") or "").strip()
        if district and not city:
            self.add_error("city", "無法判定縣市，請確認地址內容。")
        elif city and not is_valid_district(city, district):
            self.add_error("district", "系統判定的行政區與縣市不一致。")
        return cleaned_data

    def save(self, commit=True):
        source = super().save(commit=False)
        source.source_type = self.source_type
        source.has_line_group = (
            source.source_type == SalesSource.SourceType.DEALER
            and self.cleaned_data.get("line_group_presence") == "yes"
        )
        if commit:
            source.save()
            self.save_m2m()
        return source


class SalesSourceStaffForm(forms.ModelForm):
    staff_stores = forms.MultipleChoiceField(
        label="所在店",
        choices=SalesSource.StaffStore.choices,
        widget=forms.CheckboxSelectMultiple,
        required=False,
        help_text="可同時勾選永湛與馭盛。",
    )

    class Meta:
        model = SalesSource
        fields = [
            "name", "staff_stores", "phone", "staff_commission", "active",
        ]
        labels = {
            "name": "姓名",
            "phone": "電話",
            "staff_commission": "傭金",
        }
        help_texts = {
            "staff_commission": "每筆歸屬此銷售人員的基礎傭金，供後續人員傭金結算引用。",
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.instance.source_type = SalesSource.SourceType.STORE
        if not self.is_bound:
            self.fields["staff_stores"].initial = list(self.instance.staff_stores or [])
        self.fields["staff_commission"].widget.attrs.update(
            {"inputmode": "numeric", "min": "0", "step": "1"}
        )
        for field in self.fields.values():
            if not isinstance(field.widget, (forms.CheckboxInput, forms.CheckboxSelectMultiple)):
                field.widget.attrs.setdefault("class", "form-control")
        apply_mobile_keyboard_attrs(self)

    def save(self, commit=True):
        source = super().save(commit=False)
        source.source_type = SalesSource.SourceType.STORE
        source.staff_stores = list(self.cleaned_data.get("staff_stores") or [])
        if commit:
            source.save()
        return source


class SalesSourceCooperationForm(forms.Form):
    sym = forms.BooleanField(label="三陽 SYM", required=False)
    suzuki_gas = forms.BooleanField(label="台鈴油車", required=False)
    suzuki_electric = forms.BooleanField(label="台鈴電車", required=False)

    FIELD_BY_SCOPE = {
        SalesSourceBrandPolicy.CooperationScope.SYM: "sym",
        SalesSourceBrandPolicy.CooperationScope.SUZUKI_GAS: "suzuki_gas",
        SalesSourceBrandPolicy.CooperationScope.SUZUKI_ELECTRIC: "suzuki_electric",
    }

    def __init__(self, *args, cooperation_states=None, **kwargs):
        super().__init__(*args, **kwargs)
        cooperation_states = cooperation_states or {}
        if not self.is_bound:
            for scope, field_name in self.FIELD_BY_SCOPE.items():
                self.fields[field_name].initial = bool(cooperation_states.get(scope))

    def selected_scopes(self):
        return {
            scope: bool(self.cleaned_data[field_name])
            for scope, field_name in self.FIELD_BY_SCOPE.items()
        }


class SalesSourceCooperationProfileForm(forms.ModelForm):
    class Meta:
        model = SalesSourceCooperationProfile
        fields = ["cooperates", "relationship_type", "note"]
        widgets = {
            "note": forms.Textarea(
                attrs={
                    "rows": 2,
                    "placeholder": "例如：合作習慣、價格表提供方式或停放注意事項",
                }
            )
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # 舊版畫面與既有自動化送出時可能沒有帶關係類型；視為「一般」，
        # 避免僅新增聯絡資料或 LINE 群組時被新的合作欄位阻擋。
        self.fields["relationship_type"].required = False
        for field in self.fields.values():
            if not isinstance(field.widget, forms.CheckboxInput):
                field.widget.attrs.setdefault("class", "form-control")
        apply_mobile_keyboard_attrs(self)

    def clean_relationship_type(self):
        return (
            self.cleaned_data.get("relationship_type")
            or SalesSourceCooperationProfile.RelationshipType.GENERAL
        )


class SalesSourcePlatformContactForm(forms.ModelForm):
    class Meta:
        model = SalesSourcePlatformContact
        fields = [
            "contact_person", "phone", "extension", "mobile", "email",
            "note", "active", "display_order",
        ]
        widgets = {
            "note": forms.Textarea(attrs={"rows": 2}),
            "display_order": forms.HiddenInput(),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if not self.instance.pk and not self.is_bound:
            self.fields["active"].initial = True
        for field in self.fields.values():
            if not isinstance(field.widget, (forms.CheckboxInput, forms.HiddenInput)):
                field.widget.attrs.setdefault("class", "form-control")
        self.fields["email"].widget.attrs.update(
            {"inputmode": "email", "autocomplete": "email", "spellcheck": "false"}
        )
        apply_mobile_keyboard_attrs(self)


SalesSourcePlatformContactFormSet = inlineformset_factory(
    SalesSource,
    SalesSourcePlatformContact,
    form=SalesSourcePlatformContactForm,
    extra=0,
    can_delete=True,
)


def _brand_choices(current_value=""):
    brand_rows = list(
        VehicleBrand.objects.filter(active=True).select_related("parent")
    )
    brand_rows.sort(key=brand_tree_sort_key)
    brands = [(brand.name, brand.hierarchy_label) for brand in brand_rows]
    current = (current_value or "").strip()
    if current and current.casefold() not in {name.casefold() for name, _ in brands}:
        brands.append((current, current))
    return [("", "請選擇品牌"), *brands]


def _apply_brand_choice(form):
    current = getattr(form.instance, "brand", "")
    form.fields["brand"].choices = _brand_choices(current)
    form.fields["brand"].widget.attrs.update(
        {
            "class": "form-control",
            "data-searchable-select": "1",
            "data-search-placeholder": "輸入品牌名稱",
        }
    )


class VehicleBrandForm(forms.ModelForm):
    class Meta:
        model = VehicleBrand
        fields = ["name", "parent", "aliases", "display_order", "active", "note"]
        widgets = {
            "aliases": forms.Textarea(attrs={"rows": 3}),
            "note": forms.Textarea(attrs={"rows": 2}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        parent_queryset = VehicleBrand.objects.filter(parent__isnull=True)
        if self.instance.pk:
            parent_queryset = parent_queryset.exclude(pk=self.instance.pk)
            if self.instance.parent_id:
                parent_queryset = parent_queryset | VehicleBrand.objects.filter(
                    pk=self.instance.parent_id
                )
        self.fields["parent"].queryset = parent_queryset.distinct().order_by(
            "display_order", "name"
        )
        self.fields["parent"].empty_label = "獨立主品牌"
        if self.instance.pk:
            from .services.vehicle_brands import vehicle_brand_is_used

            if vehicle_brand_is_used(self.instance.name):
                self.fields["name"].disabled = True
                self.fields["name"].help_text = (
                    "此品牌已有車型或規則使用，名稱已鎖定；其他寫法請新增為別名。"
                )
        for field in self.fields.values():
            field.widget.attrs.setdefault("class", "form-control")

    def clean_name(self):
        name = (self.cleaned_data.get("name") or "").strip()
        duplicate = VehicleBrand.objects.filter(name__iexact=name)
        if self.instance.pk:
            duplicate = duplicate.exclude(pk=self.instance.pk)
        if duplicate.exists():
            raise forms.ValidationError("已有相同品牌；請編輯既有資料或新增別名。")
        return name

    def clean(self):
        cleaned = super().clean()
        parent = cleaned.get("parent")
        if parent and parent.parent_id:
            self.add_error("parent", "所屬品牌必須是主品牌，不能建立三層品牌。")
        if parent and self.instance.pk and self.instance.sub_brands.exists():
            self.add_error("parent", "此品牌已有子品牌，不能再改為其他品牌的子品牌。")
        aliases = re.split(r"[、,，\n\r]+", cleaned.get("aliases") or "")
        normalized = []
        seen = {(cleaned.get("name") or "").strip().casefold()}
        for alias in aliases:
            alias = alias.strip()
            key = alias.casefold()
            if alias and key not in seen:
                seen.add(key)
                normalized.append(alias)
        cleaned["aliases"] = "、".join(normalized)
        candidate_keys = {
            item.casefold()
            for item in [cleaned.get("name") or "", *normalized]
            if item
        }
        others = VehicleBrand.objects.all()
        if self.instance.pk:
            others = others.exclude(pk=self.instance.pk)
        for other in others:
            other_keys = {other.name.casefold()}
            other_keys.update(
                item.strip().casefold()
                for item in re.split(r"[、,，\n\r]+", other.aliases or "")
                if item.strip()
            )
            if candidate_keys & other_keys:
                self.add_error(
                    "aliases",
                    f"名稱或別名已由「{other.name}」使用，請避免重複。",
                )
                break
        return cleaned


class SalesSourceBrandPolicyForm(forms.ModelForm):
    class Meta:
        model = SalesSourceBrandPolicy
        fields = [
            "cooperation_scope", "commission_adjustment", "effective_from",
            "effective_to", "note",
        ]
        labels = {
            "cooperation_scope": "合作類別",
            "commission_adjustment": "傭金加減額",
        }
        widgets = {"effective_from": DateInput(), "effective_to": DateInput()}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for field in self.fields.values():
            field.widget.attrs.setdefault("class", "form-control")
        apply_mobile_keyboard_attrs(self)


SalesSourceBrandPolicyFormSet = inlineformset_factory(
    SalesSource,
    SalesSourceBrandPolicy,
    form=SalesSourceBrandPolicyForm,
    extra=0,
    can_delete=True,
)


class InstallmentCompanyForm(forms.ModelForm):
    class Meta:
        model = InstallmentCompany
        fields = ["name", "customer_service_phone", "active", "note"]
        widgets = {"note": forms.Textarea(attrs={"rows": 2})}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for field in self.fields.values():
            field.widget.attrs.setdefault("class", "form-control")
        self.fields["name"].widget.attrs.setdefault("autofocus", True)
        apply_mobile_keyboard_attrs(self)


class InstallmentPlanVersionForm(forms.ModelForm):
    class Meta:
        model = InstallmentPlanVersion
        fields = ["announced_on", "effective_from", "effective_to", "note", "active"]
        widgets = {
            "announced_on": DateInput(), "effective_from": DateInput(),
            "effective_to": DateInput(), "note": forms.Textarea(attrs={"rows": 2}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for field in self.fields.values():
            field.widget.attrs.setdefault("class", "form-control")
        apply_mobile_keyboard_attrs(self)


class InstallmentPlanOptionForm(forms.ModelForm):
    class Meta:
        model = InstallmentPlanOption
        fields = [
            "periods", "monthly_amount", "company", "opening_fee",
            "expected_disbursement_method", "expected_disbursement_rate",
            "expected_disbursement_fixed_amount", "extra_disbursement_bonus",
        ]
        widgets = {
            "expected_disbursement_rate": forms.NumberInput(
                attrs={"min": "0", "max": "100", "step": "0.01"}
            ),
            "expected_disbursement_fixed_amount": forms.NumberInput(
                attrs={"min": "0", "step": "1", "inputmode": "numeric"}
            ),
            "extra_disbursement_bonus": forms.NumberInput(
                attrs={"min": "0", "step": "1", "inputmode": "numeric"}
            ),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["company"].queryset = InstallmentCompany.objects.filter(
            Q(active=True) | Q(pk=self.instance.company_id)
        ).order_by("name")
        for field in self.fields.values():
            field.widget.attrs.setdefault("class", "form-control")
        self.fields["expected_disbursement_rate"].help_text = (
            "以本單車款售價乘上此比例試算。"
        )
        self.fields["expected_disbursement_fixed_amount"].help_text = (
            "每張套用此方案的訂單都先帶入這個預估金額。"
        )
        self.fields["extra_disbursement_bonus"].help_text = (
            "例如和潤另給 300 元；系統會加進預估撥款與對帳金額，會隨車價收入計入淨利，不要再填到獎勵與補助。"
        )
        self.fields["extra_disbursement_bonus"].required = False
        apply_mobile_keyboard_attrs(self)

    def clean(self):
        cleaned = super().clean()
        cleaned["extra_disbursement_bonus"] = (
            cleaned.get("extra_disbursement_bonus") or Decimal("0")
        )
        method = cleaned.get("expected_disbursement_method")
        rate = cleaned.get("expected_disbursement_rate")
        fixed_amount = cleaned.get("expected_disbursement_fixed_amount")
        if method == InstallmentPlanOption.ExpectedDisbursementMethod.RATE:
            if rate is None:
                self.add_error(
                    "expected_disbursement_rate",
                    "按比例試算時，請填寫預估撥款比例。",
                )
            cleaned["expected_disbursement_fixed_amount"] = None
        elif method == InstallmentPlanOption.ExpectedDisbursementMethod.FIXED:
            if fixed_amount is None:
                self.add_error(
                    "expected_disbursement_fixed_amount",
                    "固定金額時，請填寫預估撥款金額。",
                )
            cleaned["expected_disbursement_rate"] = None
        elif method == InstallmentPlanOption.ExpectedDisbursementMethod.MANUAL:
            cleaned["expected_disbursement_rate"] = None
            cleaned["expected_disbursement_fixed_amount"] = None
        return cleaned


InstallmentPlanOptionFormSet = inlineformset_factory(
    InstallmentPlanVersion,
    InstallmentPlanOption,
    form=InstallmentPlanOptionForm,
    extra=0,
    can_delete=True,
)


class DealerRegionSelectMultiple(forms.SelectMultiple):
    """車行多選依區域分組（T-234）：選項加縣市 data 屬性，可搜尋多選依車行聯絡資料的縣市順序分組；值不變。"""

    def create_option(self, name, value, *args, **kwargs):
        option = super().create_option(name, value, *args, **kwargs)
        instance = getattr(value, "instance", None)
        if instance is not None:
            option["attrs"].update(dealer_option_attrs(getattr(instance, "city", "")))
        return option


class BonusBrandSelectMultiple(forms.SelectMultiple):
    def create_option(self, name, value, label, selected, index, subindex=None, attrs=None):
        option = super().create_option(name, value, label, selected, index, subindex, attrs)
        option['attrs']['data-bonus-brand'] = str(value).casefold()
        return option


class BonusVehicleModelSelectMultiple(forms.SelectMultiple):
    allowed_brands = frozenset()
    allowed_energy = ''

    def create_option(self, name, value, label, selected, index, subindex=None, attrs=None):
        option = super().create_option(name, value, label, selected, index, subindex, attrs)
        if hasattr(value, 'instance'):
            model = value.instance
            option['attrs'].update({'data-bonus-brand': model.brand.casefold(), 'data-bonus-energy': model.energy_type})
            if ((self.allowed_brands and model.brand.casefold() not in self.allowed_brands)
                    or (self.allowed_energy and model.energy_type != self.allowed_energy)):
                # 只隱藏候選項，不清除既有選取；不相符資料仍由 clean 拒絕。
                option['attrs']['hidden'] = True
        return option


class DealerVolumeBonusRuleForm(forms.ModelForm):
    name = forms.CharField(label="規則名稱", max_length=120, required=False,
        help_text="可留白，依目前品牌與能源自動命名；自行填寫時保留自訂名稱。",
        widget=forms.TextInput(attrs={"placeholder": "留白自動命名，或輸入自訂名稱"}))
    dealers = forms.ModelMultipleChoiceField(label="適用車行", queryset=SalesSource.objects.none(), required=False, widget=DealerRegionSelectMultiple)
    brands = forms.MultipleChoiceField(label="品牌", required=False, widget=BonusBrandSelectMultiple)
    period_type = forms.ChoiceField(label="統計方式", choices=DealerVolumeBonusRule.PeriodType.choices, required=False, widget=forms.RadioSelect)
    period_year = forms.IntegerField(label="年份", min_value=1900, max_value=9999, required=False)
    period_month = forms.ChoiceField(label="月份", choices=[(str(month), f"{month} 月") for month in range(1, 13)], required=False)
    period_quarter = forms.ChoiceField(label="季度", choices=[(str(quarter), f"第 {quarter} 季（{quarter * 3 - 2}～{quarter * 3} 月）") for quarter in range(1, 5)], required=False)
    period_months = forms.MultipleChoiceField(label="適用月份（可複選）", choices=[(str(month), f"{month} 月") for month in range(1, 13)], required=False, widget=forms.CheckboxSelectMultiple)
    period_quarters = forms.MultipleChoiceField(label="適用季度（可複選）", choices=[(str(quarter), f"第 {quarter} 季（{quarter * 3 - 2}～{quarter * 3} 月）") for quarter in range(1, 5)], required=False, widget=forms.CheckboxSelectMultiple)

    class Meta:
        model = DealerVolumeBonusRule
        fields = ["name", "dealers", "brands", "energy_type", "vehicle_models", "period_type", "period_year", "period_month", "period_quarter", "period_months", "period_quarters", "starts_on", "ends_on", "active", "note"]
        widgets = {
            "starts_on": DateInput(), "ends_on": DateInput(),
            "note": forms.Textarea(attrs={"rows": 2}),
            "vehicle_models": BonusVehicleModelSelectMultiple(),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        names = self.instance.brand_names
        choices = _brand_choices()[1:]
        choices.extend((name, name) for name in names if name not in {value for value, _ in choices})
        self.fields["brands"].choices = choices
        self.initial["brands"] = names
        self.fields["brands"].widget.attrs.update({"data-searchable-select": "1", "data-search-placeholder": "不限品牌；搜尋並複選，合併計算台數"})
        effective = self.instance.starts_on or timezone.localdate()
        self.initial.update(period_year=effective.year, period_month=str(effective.month), period_quarter=str((effective.month - 1) // 3 + 1))
        periods = list(self.instance.periods.all()) if self.instance.pk else []
        dates = [period.starts_on for period in periods] or [effective]
        self.initial.update(period_months=[str(day.month) for day in dates], period_quarters=list(dict.fromkeys(str((day.month - 1) // 3 + 1) for day in dates)))
        self.conditions_locked = bool(self.instance.pk and self.instance.settlements.exists())
        self.locked_periods = [period for period in periods if period.settlements.exists()] if self.conditions_locked else []
        self.locked_period_values = [str(period.starts_on.month if self.instance.period_type == 'month' else (period.starts_on.month - 1) // 3 + 1) for period in self.locked_periods]
        if not self.instance.pk:
            self.initial["period_type"] = DealerVolumeBonusRule.PeriodType.MONTH
        for name in ("starts_on", "ends_on"):
            self.fields[name].required = False
        # 適用車行可複選（T-148，使用者 2026-11-11 選 Y：每家各自計算台數與門檻）；未選＝全部車行。
        selected_dealers = [dealer.pk for dealer in self.instance.dealer_list]
        self.fields["dealers"].queryset = SalesSource.objects.filter(
            Q(active=True) | Q(pk__in=selected_dealers), source_type=SalesSource.SourceType.DEALER,
        ).order_by("name")
        self.initial["dealers"] = selected_dealers
        self.fields["dealers"].widget.attrs.update({"data-searchable-select": "1", "data-search-placeholder": "全部車行；搜尋並複選，每家各自計算台數"})
        self.fields["energy_type"].choices = [("", "不限能源"), *VehicleModel.EnergyType.choices]
        selected = self.instance.vehicle_models.values_list("pk", flat=True) if self.instance.pk else []
        self.fields["vehicle_models"].queryset = VehicleModel.objects.filter(Q(active=True) | Q(pk__in=selected)).order_by("brand", "name", "model_year")
        self.fields["vehicle_models"].widget.attrs.update({"data-searchable-select": "1", "data-search-placeholder": "搜尋符合品牌、能源的車型", "data-search-empty-message": "沒有符合條件的車型"})
        for field in self.fields.values():
            if not isinstance(field.widget, (forms.CheckboxInput, forms.RadioSelect, forms.CheckboxSelectMultiple)):
                field.widget.attrs.setdefault("class", "form-control")
        if self.conditions_locked:
            self.fields['name'].required = False  # 舊規則可無名稱；管理期間不能代填而改動快照。
            for name, field in self.fields.items():
                if name not in {'period_months', 'period_quarters'}:
                    field.disabled = True
        model_widget = self.fields['vehicle_models'].widget
        model_widget.allowed_brands = {name.casefold() for name in (self['brands'].value() or [])}
        model_widget.allowed_energy = self['energy_type'].value() or ''
        apply_mobile_keyboard_attrs(self)

    def clean(self):
        data = super().clean()
        from .services.bonus_periods import bonus_period_dates
        period_type = data["period_type"] = data.get("period_type") or DealerVolumeBonusRule.PeriodType.CUSTOM
        self.period_ranges = []
        if period_type == DealerVolumeBonusRule.PeriodType.CUSTOM:
            for field in ("starts_on", "ends_on"):
                if not data.get(field):
                    self.add_error(field, "請填寫自訂期間日期。")
            if data.get('starts_on') and data.get('ends_on'):
                self.period_ranges = [(data['starts_on'], data['ends_on'])]
        else:
            period_field = "period_month" if period_type == DealerVolumeBonusRule.PeriodType.MONTH else "period_quarter"
            multiple_field = f'{period_field}s'
            selected = data.get(multiple_field, [])
            if not selected and 'period_selection_version' not in self.data and multiple_field not in self.data and data.get(period_field):
                selected = [data[period_field]]  # 相容舊版單期 POST；新版清空不回填。
            if not data.get('period_year'):
                self.add_error('period_year', '請填寫年份。')
            if not selected:
                self.add_error(multiple_field, '請至少選擇一個月份／季度。')
            if data.get('period_year') and selected:
                self.period_ranges = [bonus_period_dates(period_type, data['period_year'], number) for number in sorted(set(selected), key=int)]
                if not self.conditions_locked:
                    data['starts_on'], data['ends_on'] = self.period_ranges[0]
        dealers = list(data.get("dealers") or [])
        # 舊單選欄位只在過渡期同步（選一家時），下一版收斂刪除。
        self.instance.dealer = dealers[0] if len(dealers) == 1 else None
        names = list(dict.fromkeys(data.get("brands", [])))
        data["brands"] = names
        # 單品牌仍保存舊欄位；多品牌以名稱快照集合為準，不用分隔字串儲存。
        self.instance.brand = names[0] if len(names) == 1 else ""
        for model in data.get("vehicle_models", []):
            if names and model.brand.casefold() not in {name.casefold() for name in names}:
                self.add_error("vehicle_models", "指定車型不屬於所選品牌，請調整品牌或車型。")
                break
            if data.get("energy_type") and model.energy_type != data["energy_type"]:
                self.add_error("vehicle_models", "指定車型與能源別不一致，請調整能源別或車型。")
                break
        if any((period.starts_on, period.ends_on) not in self.period_ranges for period in self.locked_periods):
            raise forms.ValidationError("已結算期間不可取消；可增減其他未結算期間。")
        return data

    @transaction.atomic
    def _save_m2m(self):
        DealerVolumeBonusRule.objects.select_for_update().get(pk=self.instance.pk)
        if self.instance.settlements.exists() and not self.conditions_locked:
            raise ValidationError("此規則剛完成結算，請重新載入再操作。")
        if not self.conditions_locked:
            super()._save_m2m()
            self.instance.brands.all().delete()
            DealerVolumeBonusBrand.objects.bulk_create([
                DealerVolumeBonusBrand(rule=self.instance, brand=name) for name in self.cleaned_data["brands"]
            ])
            self.instance.dealer_links.all().delete()
            DealerVolumeBonusRuleDealer.objects.bulk_create([
                DealerVolumeBonusRuleDealer(rule=self.instance, dealer=dealer)
                for dealer in self.cleaned_data["dealers"]
            ])
        existing = list(self.instance.periods.all())
        for period in existing:
            if (period.starts_on, period.ends_on) not in self.period_ranges:
                if period.settlements.exists() or period.group_settlements.filter(cancelled_at__isnull=True).exists():
                    raise ValidationError("已結算期間不可取消；要取消請先到給付頁取消結算。")
                period.delete()
        for start, end in self.period_ranges:
            DealerVolumeBonusPeriod.objects.get_or_create(rule=self.instance, starts_on=start, ends_on=end)

    @transaction.atomic
    def save(self, commit=True):
        return super().save(commit=commit)


class DealerVolumeBonusTierForm(forms.ModelForm):
    class Meta:
        model = DealerVolumeBonusTier
        fields = ["minimum_quantity", "bonus_per_vehicle"]
        widgets = {name: forms.NumberInput(attrs={"class": "form-control", "min": minimum, "step": "1", "inputmode": "numeric"})
                   for name, minimum in (("minimum_quantity", 1), ("bonus_per_vehicle", 0))}


class FirstRowWhenEmptyFormSet(BaseInlineFormSet):
    """新資料給第一列可直接填；已有明細時不再多一列空白，要新增按「＋ 新增」（使用者 2026-10-22 T-85）。"""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if self.instance.pk and self.get_queryset().exists():
            self.extra = 0


class BaseDealerVolumeBonusTierFormSet(FirstRowWhenEmptyFormSet):

    def clean(self):
        super().clean()
        if any(self.errors):
            return
        rows = [form.cleaned_data for form in self.forms if form.cleaned_data and not form.cleaned_data.get("DELETE")]
        if not rows:
            raise forms.ValidationError("請至少新增一段台數門檻。")
        quantities = [row.get("minimum_quantity") for row in rows]
        if len(quantities) != len(set(quantities)):
            raise forms.ValidationError("最低台數不可重複。")


DealerVolumeBonusTierFormSet = inlineformset_factory(
    DealerVolumeBonusRule,
    DealerVolumeBonusTier,
    form=DealerVolumeBonusTierForm,
    formset=BaseDealerVolumeBonusTierFormSet,
    extra=1,
    can_delete=True,
)


class LegacyImportUploadForm(forms.ModelForm):
    sheets = forms.MultipleChoiceField(
        label="要匯入的頁籤（營運 Excel）",
        choices=(("銷貨", "銷貨"), ("進貨", "進貨")),
        initial=["銷貨", "進貨"],
        required=False,
        widget=forms.CheckboxSelectMultiple,
        help_text="不勾的頁籤完全不讀取。進貨會建立車輛庫存，銷貨訂單才能連到實體車輛；只勾銷貨時，訂單不連車輛。通路名冊匯入不適用。",
    )

    class Meta:
        model = LegacyImportBatch
        fields = ["import_type", "source_file"]
        widgets = {
            "source_file": forms.ClearableFileInput(
                attrs={"accept": ".xlsx,application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"}
            )
        }

    def clean_source_file(self):
        return validate_excel_upload(self.cleaned_data.get("source_file"))

    def clean(self):
        cleaned = super().clean()
        if cleaned.get("import_type") == LegacyImportBatch.ImportType.OPERATIONS and not cleaned.get("sheets"):
            self.add_error("sheets", "請至少選一個要匯入的頁籤。")
        return cleaned


class LegacyImportRowCorrectionForm(forms.Form):
    DECISION_CHOICES = (
        ("correct", "修正後匯入"),
        ("exclude", "不匯入此列"),
    )

    INVENTORY_FIELDS = (
        ("received_on", "進貨日期", "date", False),
        ("model_number", "車種型號", "text", True),
        ("identifier_raw", "引擎／車身號碼", "text", True),
        ("color", "顏色", "text", False),
        ("quantity", "數量（1 為可售、0 為歷史已售）", "integer", True),
        ("manufactured_year_month", "出廠年月", "year_month", False),
    )
    SALES_FIELDS = (
        ("transaction_type", "交易類型", "transaction_type", True),
        ("model_number", "車種型號", "text", True),
        ("identifier_raw", "引擎／車身號碼", "text", False),
        ("owner_name", "車主姓名", "text", True),
        ("color", "顏色", "text", False),
        ("registration_date", "實際領牌日期", "date", False),
        ("order_date", "訂單日期", "date", False),
        ("plate_number", "車牌號碼", "text", False),
        ("historical_received_price", "歷史收款價", "decimal", False),
        ("cash_received", "現金收款", "decimal", False),
        ("card_received", "刷卡收款", "decimal", False),
        ("payment_confirmed", "已確認收款", "boolean", False),
        ("dealer_name", "來源名稱", "text", False),
        ("installment_company", "分期公司", "text", False),
        ("installment_periods", "分期期數", "integer", False),
        ("owner_birth_date", "西元生日", "date", False),
        ("owner_id_number", "身分證字號", "text", False),
        ("owner_address", "戶籍地址", "textarea", False),
        ("owner_phone", "手機", "text", False),
        ("owner_email", "Email", "email", False),
        ("invoice_date", "發票日期", "date", False),
        ("balance_invoice_number", "尾款發票號碼", "text", False),
        ("bank_name", "銀行名稱／分行", "text", False),
        ("remittance_account", "匯款帳戶", "text", False),
        ("trade_in_plate", "舊車牌照號碼", "text", False),
        ("old_owner_same_as_owner", "新舊車主為同一人", "boolean", False),
        ("old_owner_name", "舊車車主", "text", False),
        ("old_owner_id_number", "舊車主身分證", "text", False),
        ("old_vehicle_engine_number", "舊車引擎號碼", "text", False),
        ("old_vehicle_brand", "舊車廠牌", "text", False),
        ("old_vehicle_displacement_cc", "舊車排氣量", "integer", False),
        ("old_vehicle_manufactured_year_month", "舊車出廠年月", "year_month", False),
        ("scrapped_on", "舊車報廢日期", "date", False),
        ("recycled_on", "舊車回收日期", "date", False),
        ("vehicle_control_account", "車控帳號", "text", False),
        ("battery_plan", "電池合約方案", "text", False),
        ("battery_activated_on", "電池合約啟用日期", "date", False),
        ("battery_account", "電池合約帳號", "text", False),
        ("standard_gift", "標配贈品", "textarea", False),
        ("company_voucher", "公司禮券、匯款", "text", False),
        ("company_gift", "公司贈品（併入「其他」）", "textarea", False),
        ("other_fulfillment", "其他", "textarea", False),
        ("platform_gift", "平台贈品", "text", False),
        ("customer_service_phone", "客服電話", "text", False),
        ("installment_info", "分期資訊", "textarea", False),
        ("sales_category", "銷售方案分類", "text", False),
    )
    CHANNEL_FIELDS = (
        ("name", "車行／平台名稱", "text", True),
        ("contact_name", "其他聯絡姓名（併入備註）", "text", False),
        ("phone", "電話", "text", False),
        ("phone_2", "電話二", "text", False),
        ("extension", "分機", "text", False),
        ("mobile", "手機", "text", False),
        ("email", "Email", "text", False),
        ("fax", "傳真", "text", False),
        ("address", "地址", "textarea", False),
        ("sym_vehicle_capacity", "三陽排車容量", "integer", False),
        ("suzuki_vehicle_capacity", "台鈴油電共用排車容量", "integer", False),
        ("note", "備註", "textarea", False),
    )

    decision = forms.ChoiceField(
        label="這一列要怎麼處理？",
        choices=DECISION_CHOICES,
        widget=forms.RadioSelect,
    )
    reason = forms.CharField(
        label=NOTE_LABEL, required=False,
        widget=forms.Textarea(attrs={"class": "form-control", "rows": 2, "placeholder": "例如：Excel 重複列，保留較完整的一筆"}),
        help_text="可留白，系統會記下處理方式、處理人員與時間。",
    )

    def __init__(self, *args, row: LegacyImportRow, **kwargs):
        self.row = row
        super().__init__(*args, **kwargs)
        if row.sheet_name == "進貨":
            schema = self.INVENTORY_FIELDS
        elif row.sheet_name == "銷貨":
            schema = self.SALES_FIELDS
        else:
            schema = self.CHANNEL_FIELDS
        self.editable_keys = [key for key, *_ in schema]
        self.year_month_keys = []
        self.required_when_correcting = [key for key, _, _, required in schema if required]
        for key, label, kind, required in schema:
            display_label = f"{label}（修正時必填）" if required else label
            initial = row.mapped_data.get(key)
            if kind == "date":
                field = forms.DateField(
                    label=display_label,
                    required=False,
                    input_formats=["%Y-%m-%d"],
                    widget=forms.DateInput(attrs={"type": "date"}),
                )
            elif kind == "integer":
                field = forms.IntegerField(label=display_label, required=False, min_value=0)
            elif kind == "decimal":
                field = forms.DecimalField(label=display_label, required=False, max_digits=14, decimal_places=0)
            elif kind == "boolean":
                field = forms.BooleanField(label=display_label, required=False)
            elif kind == "transaction_type":
                field = forms.ChoiceField(
                    label=display_label,
                    required=False,
                    choices=SalesOrder.TransactionType.choices,
                )
            elif kind == "year_month":
                # 也接受 6 碼 YYYYMM（T-93，跟訂單頁舊車出廠年月一樣），存檔前補回 YYYY/MM。
                field = forms.RegexField(
                    label=display_label,
                    required=False,
                    regex=r"^\d{4}/?(0[1-9]|1[0-2])$",
                    error_messages={"invalid": "請使用 YYYY/MM 或 6 碼 YYYYMM，例如 2026/08、202608。"},
                )
                self.year_month_keys.append(key)
            elif kind == "textarea":
                field = forms.CharField(label=display_label, required=False, widget=forms.Textarea(attrs={"class": "form-control", "rows": 2}))
            elif kind == "email":
                field = forms.CharField(
                    label=display_label,
                    required=False,
                )
            else:
                field = forms.CharField(label=display_label, required=False)
            if required:
                field.widget.attrs["data-required-when-correcting"] = "true"
            field.initial = initial
            self.fields[key] = field
        self.fields["decision"].initial = "exclude" if row.excluded else "correct"
        latest_correction = row.corrections.order_by("-created_at", "-pk").first()
        if latest_correction:
            self.fields["reason"].initial = latest_correction.reason
        self.order_fields(["decision", *self.editable_keys, "reason"])
        for field in self.fields.values():
            if not isinstance(field.widget, (forms.CheckboxInput, forms.RadioSelect)):
                field.widget.attrs["class"] = "form-control"
        from sales.services.import_row_review import build_import_row_review

        self.review = build_import_row_review(row, {key: label for key, label, *_ in schema})
        for key, note in self.review["notes"].items():
            if key in self.fields:
                self.fields[key].review_note = note
                self.fields[key].widget.attrs["data-import-review-field"] = "true"
                self.fields[key].widget.attrs["aria-describedby"] = f"{self[key].id_for_label}_review"
        review_keys = [key for key in self.review["notes"] if key in self.fields]
        if review_keys:
            primary = next((key for key in review_keys if key != "identifier_raw"), review_keys[0])
            self.fields[primary].widget.attrs["data-import-review-primary"] = "true"

    def clean(self):
        cleaned = super().clean()
        if cleaned.get("decision") == "correct":
            for key in self.required_when_correcting:
                if cleaned.get(key) in (None, ""):
                    self.add_error(key, "選擇修正後匯入時，此欄位必須填寫。")
            owner_email = cleaned.get("owner_email")
            if owner_email:
                try:
                    validate_email(owner_email)
                except ValidationError:
                    self.add_error("owner_email", "請輸入有效的 Email，或將錯放的電話／地址清空。")
        action = dict(self.DECISION_CHOICES).get(cleaned.get("decision"), "人工處理")
        cleaned["reason"] = note_or_summary(cleaned.get("reason"), f"{action}（{self.row.sheet_name}第 {self.row.source_row} 列）")
        return cleaned

    def cleaned_mapping(self):
        mapping = {key: self.cleaned_data.get(key) for key in self.editable_keys}
        for key in self.year_month_keys:
            value = mapping.get(key) or ""
            if len(value) == 6:
                mapping[key] = f"{value[:4]}/{value[4:]}"
        return mapping


class OrderEditForm(SalesOrderForm):
    class Meta(SalesOrderForm.Meta):
        fields = [*SalesOrderForm.Meta.fields, "trade_in_intent"]

    confirm_completed_correction = forms.BooleanField(
        label="我確認這是完成後修正，交付狀態不變；金額調整後會核對應收差額。",
        required=False,
    )
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["trade_in_intent"].required = False
        if self.instance.is_delivered:
            self.fields["confirm_completed_correction"].required = True
        else:
            self.fields.pop("confirm_completed_correction")
        # 訂金只在左側「訂金與費用」步驟修改（使用者 2026-10-21 T-44）；訂單表單不再帶訂金欄位，自動儲存不會動到訂金。
        for name in ("deposit_amount", "deposit_date", "deposit_method"):
            self.fields.pop(name, None)
        self.unallocate_requested = False
        if self.instance.allocated_vehicle_id:
            # 已配車時改車型／車色先跳警告，確認後才取消配車並存檔（使用者 2026-11-06 T-122 方案 B）。
            warning = (
                f"這張單已經配了 {self.instance.allocated_vehicle.identifier} 這台車，確定要換車嗎？"
                "按「確定」會取消原本的配車、改成新的車型或車色，原車回到可銷售，訂單回到待配車；按「取消」維持原樣。"
            )
            for name in ("vehicle_model", "color"):
                if name in self.fields:
                    # 車色選項會由前端依車型重建，原值另外帶給前端比對。
                    self.fields[name].widget.attrs.update({
                        "data-autosave-confirm": warning, "data-unallocate-confirm": "1",
                        "data-unallocate-original": str(getattr(self.instance, f"{name}_id") or ""),
                    })

    def clean(self):
        data = super().clean()
        data["trade_in_intent"] = (data.get("trade_in_intent") or "unknown") if "trade_in_intent" in self.data else self.instance.trade_in_intent
        if self.instance.allocated_vehicle_id:
            changed = [
                (name, label) for name, label in (("vehicle_model", "車型"), ("color", "車色"))
                if data.get(name) and data[name].pk != getattr(self.instance, f"{name}_id")
            ]
            if changed:
                blocker = self.instance.unallocation_blocker
                vehicle = self.instance.allocated_vehicle.identifier
                for name, label in changed:
                    if blocker:
                        self.add_error(name, f"已配車（{vehicle}），不能改{label}：{blocker}")
                    elif self.data.get("_confirm_unallocate") != "1":
                        self.add_error(name, f"已配了 {vehicle} 這台車，換{label}要先在確認視窗按「確定」換車。")
                if not blocker and self.data.get("_confirm_unallocate") == "1":
                    self.unallocate_requested = True
        return data


class AccessoryProductChoiceField(forms.ModelChoiceField):
    allow_other = True

    def to_python(self, value):
        if value == "other" and self.allow_other:
            return None
        return super().to_python(value)


class AccessoryLineForm(forms.ModelForm):
    # 先選類別再選名稱（使用者 2026-11-09 T-138 方案 A）；類別只用來篩選，不存在訂單配件明細上。
    accessory_category = forms.ModelChoiceField(
        label="類別", queryset=AccessoryCategory.objects.none(), required=False, empty_label="全部類別",
    )
    accessory_product = AccessoryProductChoiceField(queryset=AccessoryProduct.objects.none(), required=False)
    custom_name = forms.CharField(label="其他配件名稱", required=False, max_length=160)
    class Meta:
        model = AccessoryLine
        fields = [
            "accessory_product",
            "quantity",
            "line_type",
            "amount",
            "labor_fee",
            "note",
        ]

    def __init__(self, *args, allow_manual=False, purchase_only=False, product_choices_cache=None, **kwargs):
        self.allow_manual = allow_manual
        # 訂單頁 formset 的每一列共用同一份配件名稱清單（T-281 h）；沒傳時每列各自查詢（建單精靈等照舊）。
        self.product_choices_cache = product_choices_cache
        super().__init__(*args, **kwargs)
        if purchase_only:
            self.fields["line_type"].choices = [("purchase", "加購")]
            # 已存贈品可原樣保留，不因撤權轉為收費；不可新增或增加贈品。
            if self.instance.pk and self.instance.line_type == "gift":
                self.fields["line_type"].choices.append(("gift", "贈送（保留原項目）"))
        self.purchase_only = purchase_only
        self.original_accessory_product_id = self.instance.accessory_product_id
        # 草稿重新載入時會帶入自訂名稱；只有沒有帶入時才用已存明細的名稱。
        self.initial.setdefault("custom_name", self.instance.name if not self.instance.accessory_product_id else "")
        # 清單找不到的配件（例如手機架）所有人都可選「其他」自行填名稱與售價（使用者 2026-10-10）；
        # 主檔配件的售價與工資仍只有調價權限可改。
        self.fields["accessory_product"].queryset = AccessoryProduct.objects.filter(
            Q(active=True) | Q(pk=self.instance.accessory_product_id)
        ).order_by("name")
        self.fields["accessory_product"].label = "配件名稱"
        # 精簡列在寬版把欄名收進表頭，自填名稱靠提示字辨識（使用者 2026-10-21 T-50）。
        self.fields["custom_name"].widget.attrs.setdefault("placeholder", "填寫配件名稱")
        self.fields["accessory_product"].choices = [("", self.fields["accessory_product"].empty_label),
                                                    *self._grouped_product_choices(),
                                                    ("other", "自行填寫名稱")]
        # 已選配件的預設類別：所屬類別裡排序最前的那一個（T-179 起可屬於多個類別）。
        current_category = next(iter(c.pk for c in self.instance.accessory_product.sorted_categories()), None) if self.instance.accessory_product_id else None
        self.fields["accessory_category"].queryset = AccessoryCategory.objects.filter(
            Q(active=True) | Q(pk=current_category)
        )
        self.initial.setdefault("accessory_category", current_category)
        if self.instance.name and not self.instance.accessory_product_id:
            self.initial["accessory_product"] = "other"
        for field_name in (
            "accessory_product",
            "quantity",
            "line_type",
            "amount",
            "labor_fee",
        ):
            self.fields[field_name].required = False
        for field_name in ("amount", "labor_fee"):
            if not allow_manual:
                # 主檔配件鎖定售價；選「其他」時由畫面解除鎖定讓人填寫（伺服器對主檔配件一律改回主檔售價）。
                self.fields[field_name].widget.attrs["readonly"] = True
                self.fields[field_name].widget.attrs["tabindex"] = "-1"
                self.fields[field_name].widget.attrs["data-price-locked"] = "1"
        for field in self.fields.values():
            field.widget.attrs.setdefault("class", "form-control")
        apply_mobile_keyboard_attrs(self)
        if not self.is_bound and not self.instance.pk:
            self.fields["amount"].initial = None
            self.fields["labor_fee"].initial = None

    def _grouped_product_choices(self):
        """配件名稱依類別分組（optgroup），沒有類別的放最後「未分類」；畫面上選了類別就只顯示那一組。
        屬於多個類別的配件（T-179）放進每一個所屬分組，同一個值在各組各出現一次。"""
        cache = self.product_choices_cache
        if cache is None:
            return self._query_grouped_product_choices()
        # 已選的是停用配件時清單多這一項，另外計算；其餘各列（含新增列）的清單都一樣。
        product = self.instance.accessory_product if self.instance.accessory_product_id else None
        key = None if product is None or product.active else product.pk
        if key not in cache:
            cache[key] = self._query_grouped_product_choices()
        return copy.deepcopy(cache[key])

    def _query_grouped_product_choices(self):
        groups = {}
        for product in self.fields["accessory_product"].queryset.prefetch_related("categories"):
            categories = product.sorted_categories()
            for category in categories:
                groups.setdefault((0, category.sort_order, category.name), []).append((product.pk, product.name))
            if not categories:
                groups.setdefault((1, 0, "未分類"), []).append((product.pk, product.name))
        return [(key[2], sorted(items, key=lambda item: item[1])) for key, items in sorted(groups.items())]

    def clean(self):
        data = super().clean()
        product = data.get("accessory_product")
        if self.purchase_only and data.get("line_type") == "gift" and (
            not self.instance.pk or self.instance.line_type != "gift" or
            getattr(product, "pk", None) != self.original_accessory_product_id or
            data.get("quantity") != self.instance.quantity or
            (not product and (data.get("custom_name") or "").strip() != self.instance.name)
        ):
            self.add_error("line_type", "沒有新增或變更贈送配件的權限，請洽 admin。")
        custom_name = (data.get("custom_name") or "").strip()
        if product is not None and product.is_credit:
            return self._clean_credit(data, product)
        if product is not None and product.is_compulsory_insurance:
            return self._clean_compulsory_insurance(data, product)
        if not product and self.instance.pk and self.instance.is_compulsory_insurance and custom_name == self.instance.name:
            # 主檔已斷開連結的贈送強制險歷史列：原樣保留（T-309）。
            for key in ("amount", "labor_fee", "quantity", "line_type"):
                data[key] = self.cleaned_data[key] = getattr(self.instance, key)
            return data
        if not product and self.instance.pk and self.instance.is_credit and custom_name == self.instance.name:
            # 主檔已斷開連結的配件金歷史列：原樣保留面額，不當成自行填寫的負數。
            for key in ("amount", "labor_fee", "quantity", "line_type"):
                data[key] = self.cleaned_data[key] = getattr(self.instance, key)
            return data
        self.instance.is_credit = False
        self.instance.is_compulsory_insurance = False
        if self.data.get(self.add_prefix("accessory_product")) == "other" and not custom_name:
            self.add_error("custom_name", "請填寫其他配件名稱。")
            return data
        # 自行填寫的名稱要歸到固定 7 類之一（使用者 2026-11-13 T-153）：在「全部類別」選了也要再選類別，
        # 不能存成未分類。只檢查新增或改了名稱的列，既有自填列原樣保留不擋。
        # 贈送不會加進清單（使用者 2026-11-14 T-177 選 B），不必選類別。
        if (self.data.get(self.add_prefix("accessory_product")) == "other" and not data.get("accessory_category")
                and data.get("line_type") != AccessoryLine.LineType.GIFT
                and (not self.instance.pk or custom_name != self.instance.name)):
            self.add_error("accessory_category", "自行填寫名稱要先選類別，名稱會存進這個類別。")
        if not product and custom_name:
            # 數量空白視為 1、工資空白視為 0；類型與售價影響收費，仍須填寫。
            if data.get("quantity") in (None, ""):
                data["quantity"] = 1
            if data.get("labor_fee") is None:
                data["labor_fee"] = Decimal("0")
            for name in ("line_type", "amount"):
                if data.get(name) in (None, ""):
                    self.add_error(name, "臨時配件請填寫類型與售價（無費用填 0）。")
            for name in ("amount", "labor_fee"):
                if data.get(name) is not None and data[name] < 0:
                    self.add_error(name, "金額不可小於零。")
            if data.get("line_type") == "gift":
                data["amount"] = data["labor_fee"] = Decimal("0")
            self.instance.name = custom_name
            return data
        if not product:
            if self.instance.pk and self.instance.name:
                return data
            data["DELETE"] = True
            self.cleaned_data["DELETE"] = True
            return data

        if data.get("quantity") in (None, ""):
            data["quantity"] = 1
        if data.get("line_type") in (None, ""):
            self.add_error("line_type", "填寫配件名稱後，此欄位為必填。")
        if data.get("line_type") == "gift":
            data["amount"] = data["labor_fee"] = Decimal("0")
            self.instance.name = product.name
        elif self.allow_manual:
            defaults = {"amount": product.sale_price, "labor_fee": product.labor_fee}
            for key, default in defaults.items():
                if data.get(key) is None:
                    data[key] = getattr(self.instance, key) if self.instance.pk and product.pk == self.original_accessory_product_id else default
                if data[key] < 0:
                    self.add_error(key, "金額不可小於零。")
            self.instance.name = product.name
        elif not self.instance.pk or product.pk != self.original_accessory_product_id or data.get("line_type") != self.instance.line_type:
            data["amount"] = product.sale_price
            data["labor_fee"] = product.labor_fee
            self.cleaned_data["amount"] = product.sale_price
            self.cleaned_data["labor_fee"] = product.labor_fee
            self.instance.name = product.name
        else:
            data["amount"] = self.instance.amount
            data["labor_fee"] = self.instance.labor_fee
            self.cleaned_data["amount"] = self.instance.amount
            self.cleaned_data["labor_fee"] = self.instance.labor_fee
        return data

    def _clean_credit(self, data, product):
        """配件金（T-305）：面額一律由主檔帶出，有調價權限也改不了；不能贈送、數量 1、沒有工資。
        已存的同一筆配件金保留當時的面額（主檔之後改金額不回頭改舊單）。"""
        if data.get("line_type") == AccessoryLine.LineType.GIFT:
            self.add_error("line_type", "配件金不能設為贈送。")
        same = self.instance.pk and self.instance.is_credit and product.pk == self.original_accessory_product_id
        values = {
            "amount": self.instance.amount if same else product.sale_price,
            "labor_fee": Decimal("0"), "quantity": 1, "line_type": AccessoryLine.LineType.PURCHASE,
        }
        for key, value in values.items():
            data[key] = self.cleaned_data[key] = value
        self.instance.name = product.name
        self.instance.is_credit = True
        self.instance.is_compulsory_insurance = False
        return data

    def _clean_compulsory_insurance(self, data, product):
        """贈送強制險（T-309）：只能用「贈送」選，0 元、數量 1；送了之後牌險費扣掉強制險（services/compulsory_gift.py）。"""
        line_type = data.get("line_type") or AccessoryLine.LineType.GIFT
        if line_type != AccessoryLine.LineType.GIFT:
            self.add_error("line_type", "強制險只能用「贈送」選，不能當一般加購賣。")
        elif self.purchase_only and "line_type" not in self.errors and not (
            self.instance.pk and self.instance.is_compulsory_insurance
            and product.pk == self.original_accessory_product_id
        ):
            self.add_error("line_type", "沒有新增或變更贈送配件的權限，請洽 admin。")
        values = {
            "amount": Decimal("0"), "labor_fee": Decimal("0"), "quantity": 1,
            "line_type": AccessoryLine.LineType.GIFT,
        }
        for key, value in values.items():
            data[key] = self.cleaned_data[key] = value
        self.instance.name = product.name
        self.instance.is_credit = False
        self.instance.is_compulsory_insurance = True
        return data


class BaseAccessoryFormSet(BaseInlineFormSet):
    """整張訂單的配件金規則（筆數、車行單；`services/accessory_credit.py` 的常數，T-305）。"""

    def clean(self):
        super().clean()
        from sales.services.accessory_credit import credit_row_errors

        credit_forms = [
            form for form in self.forms
            if getattr(form, "cleaned_data", None) and not self._should_delete_form(form) and form.instance.is_credit
        ]
        # 訂單頁先驗證訂單表單，來源改成車行時這裡已讀到新來源。
        errors = credit_row_errors(len(credit_forms), getattr(self.instance, "source_type", None))
        for index, messages in errors.items():
            for message in messages:
                credit_forms[index].add_error("accessory_product", message)
        # 一張單最多送一筆強制險（T-309）。
        compulsory_forms = [
            form for form in self.forms
            if getattr(form, "cleaned_data", None) and not self._should_delete_form(form)
            and form.instance.is_compulsory_insurance
        ]
        for form in compulsory_forms[1:]:
            form.add_error("accessory_product", "每張訂單最多送 1 筆強制險。")


AccessoryFormSet = inlineformset_factory(
    SalesOrder,
    AccessoryLine,
    form=AccessoryLineForm,
    formset=BaseAccessoryFormSet,
    extra=1,
    can_delete=True,
)


class OtherFeeLineForm(forms.ModelForm):
    class Meta:
        model = OtherFeeLine
        fields = ["name", "amount"]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["name"].required = False
        self.fields["amount"].required = False
        for field in self.fields.values():
            field.widget.attrs.setdefault("class", "form-control")
        apply_mobile_keyboard_attrs(self)
        if not self.is_bound and not self.instance.pk and "amount" not in self.initial:
            self.fields["amount"].initial = None

    def clean(self):
        data = super().clean()
        name = (data.get("name") or "").strip()
        amount = data.get("amount")
        if not name and amount in (None, ""):
            data["DELETE"] = True
            self.cleaned_data["DELETE"] = True
            return data
        if not name:
            self.add_error("name", "填寫金額後，請輸入費用項目名稱。")
        if amount in (None, ""):
            self.add_error("amount", "填寫費用項目後，請輸入金額。")
        return data


OtherFeeFormSet = inlineformset_factory(
    SalesOrder,
    OtherFeeLine,
    form=OtherFeeLineForm,
    extra=1,
    can_delete=True,
)


class BaseOrderPageAccessoryFormSet(BaseAccessoryFormSet):
    """訂單頁配件明細（T-281 h）：各列與新增列共用同一份配件名稱清單，不必每列各查一次。"""

    def __init__(self, *args, **kwargs):
        self._product_choices_cache = {}
        super().__init__(*args, **kwargs)

    def get_form_kwargs(self, index):
        return {**super().get_form_kwargs(index), "product_choices_cache": self._product_choices_cache}

    def share_product_options(self):
        """既有列的配件名稱清單與新增列相同時，只輸出已選的那一項並標 data-shared-options；
        載入時由 _order_form_scripts.html 從新增列範本複製完整清單、標回同一個選項，送出的值不變。"""
        if self.is_bound:
            return self
        full = list(self.empty_form.fields["accessory_product"].choices)
        for form in self.forms:
            field = form.fields["accessory_product"]
            if list(field.choices) != full:
                continue
            value = form["accessory_product"].value()
            value = "" if value is None else str(value)
            label = _first_choice_label(full, value)
            if label is None:
                continue
            field.choices = [(value, label)]
            field.widget.attrs["data-shared-options"] = "accessory-product"
        return self


def _first_choice_label(choices, value):
    """Select 標 selected 的規則：依序第一個值相同的選項（分組內也算）。"""
    for key, label in choices:
        for sub_key, sub_label in (label if isinstance(label, (list, tuple)) else [(key, label)]):
            if str("" if sub_key is None else sub_key) == value:
                return sub_label
    return None


# 訂單頁只列已存的明細，不多一列空白（使用者 2026-10-21 T-43）；新增一律按「＋ 新增」。
OrderPageAccessoryFormSet = inlineformset_factory(
    SalesOrder,
    AccessoryLine,
    form=AccessoryLineForm,
    formset=BaseOrderPageAccessoryFormSet,
    extra=0,
    can_delete=True,
)


class BaseOrderPageOtherFeeFormSet(BaseInlineFormSet):
    """其他費用放在左側「訂金與費用」步驟、訂單表單外（使用者 2026-10-21 T-44）：以 form 屬性併入訂單表單一起自動儲存。"""

    def add_fields(self, form, index):
        super().add_fields(form, index)
        for field in form.fields.values():
            field.widget.attrs["form"] = "order-form"


OrderPageOtherFeeFormSet = inlineformset_factory(
    SalesOrder,
    OtherFeeLine,
    form=OtherFeeLineForm,
    formset=BaseOrderPageOtherFeeFormSet,
    extra=0,
    can_delete=True,
)


def existing_vehicle_message(vehicle):
    """重複號碼要說清楚那台車在哪、什麼狀態、該怎麼處理，並連到車輛與訂單（UAT U-01、測試客戶甲單）。"""
    from django.urls import reverse
    Status = VehicleInventory.Status
    order = SalesOrder.objects.filter(allocated_vehicle=vehicle).only("pk", "number").first()
    order_part = format_html("，已配給訂單 {}", order.number) if order else ""
    # 連結做成 44px 高的按鈕，手機上點得到。
    order_link = (
        format_html('<a class="button ghost compact" href="{}">打開訂單 {}</a>', reverse("order_detail", args=[order.pk]), order.number)
        if order else ""
    )
    if vehicle.status == Status.AVAILABLE:
        hint = "這台車已在庫存，不必再進車；請直接到訂單配車。"
    elif vehicle.status in {Status.SOLD, Status.DELIVERED, Status.RESERVED}:
        hint = "同一台車不能再進車；若是另一台新車，請核對號碼。若這張訂單與上面的訂單是同一筆交易，請不要重複開單。"
    else:
        hint = "同一台車不能再進車；要恢復這台車，請到車輛資料處理。"
    return format_html(
        '此號碼已存在：{}／{}，狀態「{}」{}。{}<span class="field-error__actions">'
        '<a class="button ghost compact" href="{}">查看這台車</a>{}</span>',
        vehicle.vehicle_model, vehicle.color.label, vehicle.get_status_display(), order_part, hint,
        reverse("inventory_edit", args=[vehicle.pk]), order_link,
    )


class PinnedOptionSelect(forms.Select):
    """值以 home- 開頭的選項（本店門市）加 data-pinned，可搜尋選單固定排最上面（T-230）。"""

    def create_option(self, name, value, *args, **kwargs):
        option = super().create_option(name, value, *args, **kwargs)
        if str(value).startswith("home-"):
            option["attrs"]["data-pinned"] = "1"
        return option


class VehicleInventoryForm(forms.ModelForm):
    CORE_FIELDS = (
        "vehicle_model",
        "color",
        "engine_number",
        "frame_number",
        "received_on",
        "manufactured_year_month",
    )
    CORE_LOCKED_STATUSES = {
        VehicleInventory.Status.RESERVED,
        VehicleInventory.Status.DELIVERED,
        VehicleInventory.Status.SOLD,
        VehicleInventory.Status.TRANSFERRED_OUT,
    }
    FINAL_STATUSES = {
        VehicleInventory.Status.DELIVERED,
        VehicleInventory.Status.SOLD,
        VehicleInventory.Status.TRANSFERRED_OUT,
    }

    class Meta:
        model = VehicleInventory
        fields = [
            "vehicle_model",
            "color",
            "engine_number",
            "frame_number",
            "acquisition_type",
            "transfer_source_name",
            "current_dealer",
            "received_on",
            "manufactured_year_month",
            "condition_note",
            "condition_photo",
            "condition_resolution",
            "resale_price",
            "disposition",
            "disposition_dealer",
            "disposition_dealer_name",
            "disposition_on",
            "note",
        ]
        widgets = {
            "disposition_on": DateInput(),
            "note": forms.Textarea(attrs={"rows": 2, "placeholder": "例如：員購車、無電瓶、已配電"}),
            "acquisition_type": forms.RadioSelect(
                attrs={"data-acquisition-type": "1", "class": "acquisition-choice"}
            ),
            "transfer_source_name": forms.TextInput(
                attrs={
                    "list": "transfer-source-options",
                    "autocomplete": "off",
                    "placeholder": "例如：○○機車行",
                    "data-transfer-source": "1",
                }
            ),
            "received_on": DateInput(),
            "manufactured_year_month": YearMonthSelect(),
            "condition_note": forms.Textarea(attrs={"rows": 3}),
            "condition_resolution": forms.Textarea(attrs={"rows": 3}),
            "condition_photo": forms.ClearableFileInput(
                attrs={"accept": "image/*", "capture": "environment"}
            ),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # 舊頁面或未送出來源時沿用目前值（新增時為公司進車）。
        self.fields["acquisition_type"].required = False
        core_fields_locked = bool(
            self.instance.pk
            and self.instance.status in self.CORE_LOCKED_STATUSES
        )
        model_id = (
            self.instance.vehicle_model_id
            if core_fields_locked
            else (
                self.data.get("vehicle_model")
                if self.is_bound
                else self.instance.vehicle_model_id
            )
        )
        if str(model_id or "").isdigit():
            self.fields["color"].queryset = VehicleColor.objects.filter(
                vehicle_model_id=model_id,
                active=True,
            ).select_related("vehicle_model").order_by("name")
        else:
            self.fields["color"].queryset = VehicleColor.objects.none()
        self.fields["vehicle_model"].label_from_instance = lambda model: (
            f"{model.model_number or model.name}／{model.model_year or '年份待補'}"
        )
        self.fields["color"].label_from_instance = lambda color: color.label
        self.fields["vehicle_model"].widget.attrs.update(
            {
                "data-searchable-select": "1",
                "data-search-placeholder": "輸入型號或年份",
            }
        )
        self.fields["current_dealer"].queryset = location_dealer_queryset(
            self.instance.current_dealer_id if self.instance.pk else None
        )
        self.fields["current_dealer"].empty_label = "本店"
        disposition_dealer_queryset = SalesSource.objects.filter(
            Q(active=True, source_type=SalesSource.SourceType.DEALER)
            | Q(pk=self.instance.disposition_dealer_id or 0)
        ).order_by("name")
        self.fields["disposition_dealer"].queryset = disposition_dealer_queryset
        self.fields["disposition_dealer"].empty_label = "未指定車行"
        self.fields["disposition_dealer"].widget.attrs.update(
            {"data-searchable-select": "1", "data-search-placeholder": "輸入車行名稱"}
        )
        self.fields["disposition"].help_text = "車已調給其他車行或被車行領走時填寫；一般在庫車輛留空。"
        self.fields["current_dealer"].widget.attrs.update(
            {
                "data-searchable-select": "1",
                "data-search-placeholder": "輸入本店或車行名稱",
            }
        )
        self._use_home_locations()
        self.core_fields_locked = core_fields_locked
        self.final_fields_locked = bool(
            self.instance.pk and self.instance.status in self.FINAL_STATUSES
        )
        if self.instance.pk and self.instance.color_id:
            self.fields["color"].queryset = VehicleColor.objects.filter(
                vehicle_model_id=model_id or self.instance.vehicle_model_id,
            ).filter(Q(active=True) | Q(pk=self.instance.color_id)).select_related("vehicle_model").order_by("name")
        if self.core_fields_locked:
            locked_fields = list(self.CORE_FIELDS)
            if self.final_fields_locked:
                locked_fields.append("current_dealer")
            for field_name in locked_fields:
                self.fields[field_name].disabled = True
                self.fields[field_name].help_text = (
                    "此車輛已完成交付，僅可補充車況與處理紀錄。"
                    if self.final_fields_locked
                    else "此車輛已進入配車或交付流程，為避免訂單資料不一致，目前不可修改。"
                )
        holdable = {VehicleInventory.Status.AVAILABLE, VehicleInventory.Status.CONDITION_ISSUE}
        if self.instance.status in holdable:
            self.fields["condition_hold"] = forms.BooleanField(
                label="標記車況異常（暫停配車）", required=False,
                initial=self.instance.status == VehicleInventory.Status.CONDITION_ISSUE,
                help_text="只適用未配車的車輛；處理完成後取消勾選即恢復可銷售。",
            )
        if self.instance.is_registered_vehicle:
            self.fields["resale_price"].required = True
            self.fields["resale_price"].help_text = (
                f"已領牌車（{self.instance.registered_plate_number}），只能以領牌車交易再售。"
            )
        else:
            self.fields.pop("resale_price")
        for field in self.fields.values():
            field.widget.attrs.setdefault("class", "form-control")
        apply_mobile_keyboard_attrs(self)

    def _use_home_locations(self):
        """T-230 B：實際位置最上面固定本店門市（馭盛、永湛），選了存「實際存放門市」、不放車行。
        沒有本店門市資料時維持原本的「本店／車行」選單。"""
        self.home_locations = home_location_map()
        if not self.home_locations:
            return
        dealer_field = self.fields["current_dealer"]
        self.location_dealers = {str(dealer.pk): dealer for dealer in dealer_field.queryset}
        self.fields["current_dealer"] = forms.ChoiceField(
            label=dealer_field.label, required=False,
            help_text="放在本店請選本店門市；放在車行時選車行名稱。",
            choices=location_choice_list(self.home_locations, self.location_dealers),
            widget=PinnedOptionSelect(attrs=dealer_field.widget.attrs),
        )
        self.initial["current_dealer"] = current_location_value(self.instance, self.home_locations)

    def clean_current_dealer(self):
        value = self.cleaned_data.get("current_dealer")
        if not getattr(self, "home_locations", None):
            return value
        self.location_store_choice = self.home_locations.get(value)
        return self.location_dealers.get(value)

    def clean_acquisition_type(self):
        return (
            self.cleaned_data.get("acquisition_type")
            or self.instance.acquisition_type
            or VehicleInventory.AcquisitionType.COMPANY
        )

    def clean(self):
        cleaned = super().clean()
        if cleaned.get("condition_hold") and not (cleaned.get("condition_note") or "").strip():
            self.add_error("condition_note", "標記車況異常時，請填寫車況說明。")
        if cleaned.get("disposition_dealer") and not (cleaned.get("disposition_dealer_name") or "").strip():
            cleaned["disposition_dealer_name"] = cleaned["disposition_dealer"].name
        if not cleaned.get("disposition") and (
            cleaned.get("disposition_dealer") or cleaned.get("disposition_on")
        ):
            self.add_error("disposition", "已填去向車行或日期時，請選擇去向。")
        if "acquisition_type" not in self.data and "transfer_source_name" not in self.data:
            # 舊頁面沒有來源欄位：保留原本的調車來源，不因空值被清掉。
            cleaned["transfer_source_name"] = self.instance.transfer_source_name
        return cleaned

    IDENTIFIER_FIELDS = (
        ("engine_number", "normalized_engine_number", "引擎號碼"),
        ("frame_number", "normalized_frame_number", "車身號碼"),
    )

    def _post_clean(self):
        super()._post_clean()
        # 模型驗證之後才查重複：先加錯誤會讓欄位變空，再多冒出「油車必須填寫引擎號碼」。
        self._check_duplicate_identifiers()

    def _check_duplicate_identifiers(self):
        # 儲存時以標準化號碼（去空格、連字號，轉大寫）判斷唯一；
        # 只比原始輸入會漏掉大小寫不同的重複，等到 model.save() 才變成 500（UAT U-01）。
        for field_name, normalized_field, label in self.IDENTIFIER_FIELDS:
            if field_name not in self.fields or self.fields[field_name].disabled or self.has_error(field_name):
                continue
            normalized = normalize_vehicle_identifier(self.cleaned_data.get(field_name))
            if not normalized:
                continue
            duplicate = VehicleInventory.objects.filter(**{normalized_field: normalized})
            if self.instance.pk:
                duplicate = duplicate.exclude(pk=self.instance.pk)
            existing = duplicate.select_related("vehicle_model", "color").first()
            if existing:
                self.add_error(
                    field_name,
                    format_html("此{}已存在（大小寫、空格與連字號視為相同）。{}", label, existing_vehicle_message(existing)),
                )

    def save(self, commit=True):
        vehicle = super().save(commit=False)
        if "condition_hold" in self.fields:
            hold = self.cleaned_data.get("condition_hold")
            if hold and vehicle.status == VehicleInventory.Status.AVAILABLE:
                vehicle.status = VehicleInventory.Status.CONDITION_ISSUE
            elif not hold and vehicle.status == VehicleInventory.Status.CONDITION_ISSUE:
                vehicle.status = VehicleInventory.Status.AVAILABLE
        chosen_store = getattr(self, "location_store_choice", None)
        if chosen_store is not None and (not vehicle.pk or "current_dealer" in self.changed_data):
            vehicle.location_store = chosen_store  # T-230 B：選本店門市＝改實際存放門市
        if not vehicle.location_store_id:
            vehicle.location_store = (
                Store.objects.filter(active=True, code__iexact="HQ").first()
                or Store.objects.filter(active=True).order_by("id").first()
            )
            if vehicle.location_store is None:
                raise ValidationError("目前沒有本店資料，請先聯絡系統管理員建立本店。")
        if not vehicle.ownership_store_id:
            vehicle.ownership_store = vehicle.location_store
        if commit:
            vehicle.save()
            self.save_m2m()
        return vehicle

    def clean_condition_photo(self):
        return validate_image_upload(self.cleaned_data.get("condition_photo"))


class VehicleModelMasterForm(forms.ModelForm):
    brand = forms.ChoiceField(label="品牌")
    existing_family = forms.ModelChoiceField(
        label="套用既有機種",
        queryset=VehicleModelFamily.objects.none(),
        required=False,
        empty_label="建立新機種",
        help_text="新增年式／規格時可直接選既有機種；選取後以既有品牌與機種名稱為準。",
    )

    model_number = forms.CharField(
        label="原廠型號",
        help_text="同一年式／規格可填多個原廠型號，請用頓號、逗號或換行分隔。",
        widget=forms.Textarea(attrs={"rows": 2, "placeholder": "例如：EV060L、EV062、EV062FL"}),
    )

    class Meta:
        model = VehicleModel
        fields = [
            "brand",
            "energy_type",
            "name",
            "model_number",
            "model_year",
            "model_code",
            "displacement_cc",
            "motor_power_kw",
            "horsepower_hp",
            "electric_registration_class",
            "active",
        ]
        labels = {
            "brand": "品牌",
            "energy_type": "能源別",
            "name": "機種",
            "model_number": "型號",
            "model_code": "型式",
        }
        widgets = {
            "model_year": forms.NumberInput(
                attrs={"min": "1900", "max": "2200", "inputmode": "numeric"}
            ),
            "displacement_cc": forms.NumberInput(attrs={"inputmode": "numeric"}),
            "motor_power_kw": forms.NumberInput(
                attrs={"min": "0", "step": "0.01", "inputmode": "decimal"}
            ),
            "horsepower_hp": forms.NumberInput(
                attrs={"min": "0", "step": "0.01", "inputmode": "decimal"}
            ),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        _apply_brand_choice(self)
        self.fields["existing_family"].queryset = VehicleModelFamily.objects.filter(
            active=True
        ).order_by("brand", "name")
        if self.instance.pk and self.instance.family_id:
            self.fields["existing_family"].queryset = VehicleModelFamily.objects.filter(
                Q(active=True) | Q(pk=self.instance.family_id)
            ).order_by("brand", "name")
            self.initial["existing_family"] = self.instance.family_id
            self.fields["existing_family"].label = "所屬機種"
            self.fields["existing_family"].disabled = True
            self.fields["existing_family"].help_text = (
                "若年份或所屬機種需要修正，請使用頁面下方的「年式資料修正」。"
            )
            self.fields["name"].label = "機種名稱（套用所有年式）"
            self.fields["name"].help_text = (
                "修改後會同步套用到這個機種的所有年式；訂單、庫存及商務設定仍會保留。"
            )
            codes = list(
                self.instance.factory_model_codes.filter(active=True)
                .order_by("code")
                .values_list("code", flat=True)
            )
            if codes:
                self.initial["model_number"] = "、".join(codes)
        self.fields["brand"].required = False
        self.fields["name"].required = False
        self.fields["model_year"].required = True
        self.fields["model_number"].required = True
        self.fields["model_code"].required = True
        self.order_fields(
            [
                "existing_family",
                "brand",
                "energy_type",
                "name",
                "model_number",
                "model_year",
                "model_code",
                "displacement_cc",
                "motor_power_kw",
                "horsepower_hp",
                "electric_registration_class",
                "active",
            ]
        )
        for field in self.fields.values():
            field.widget.attrs.setdefault("class", "form-control")
        apply_mobile_keyboard_attrs(self)

    def clean(self):
        cleaned = super().clean()
        existing_family = cleaned.get("existing_family")
        if existing_family:
            cleaned["brand"] = existing_family.brand
            if not self.instance.pk:
                cleaned["name"] = existing_family.name
        brand = (cleaned.get("brand") or "").strip()
        name = canonical_vehicle_model_name(cleaned.get("name"))
        cleaned["name"] = name
        if not existing_family and not brand:
            self.add_error("brand", "建立新機種時請選擇品牌。")
        if not existing_family and not name:
            self.add_error("name", "建立新機種時請填寫機種名稱。")
        if (
            self.instance.pk
            and existing_family
            and name
            and name.casefold() != existing_family.name.casefold()
            and VehicleModelFamily.objects.filter(
                brand__iexact=existing_family.brand,
                name__iexact=name,
            )
            .exclude(pk=existing_family.pk)
            .exists()
        ):
            self.add_error(
                "name",
                f"{existing_family.brand} 已有「{name}」機種；請使用年式資料修正的合併或移動功能，避免產生重複機種。",
            )
        model_numbers = tuple(
            dict.fromkeys(
                canonical_vehicle_model_number(value)
                for value in re.split(r"[、,，\n\r]+", cleaned.get("model_number") or "")
                if value.strip()
            )
        )
        cleaned["factory_model_numbers"] = model_numbers
        model_code = (cleaned.get("model_code") or "").strip()
        model_year = cleaned.get("model_year")
        duplicate = VehicleModel.objects.filter(
            brand__iexact=brand,
            name__iexact=name,
            model_year=model_year,
            model_code=model_code,
        )
        if self.instance.pk:
            duplicate = duplicate.exclude(pk=self.instance.pk)
        if (
            brand
            and name
            and model_numbers
            and model_year
            and model_code
            and duplicate.exists()
        ):
            raise forms.ValidationError(
                "此機種已有相同年份與型式的設定；請編輯既有設定並加入原廠型號。"
            )
        if (
            self.instance.pk
            and self.instance.vehicleinventory_set.exists()
            and cleaned.get("energy_type") != self.instance.energy_type
        ):
            self.add_error(
                "energy_type",
                "此車型已有庫存資料，為避免引擎／車身號碼規則失效，不能變更能源別。",
            )
        if cleaned.get("energy_type") == VehicleModel.EnergyType.LIGHT_ELECTRIC:
            cleaned["electric_registration_class"] = (
                VehicleModel.ElectricRegistrationClass.LIGHT
            )
        elif (
            cleaned.get("energy_type") == VehicleModel.EnergyType.ELECTRIC
            and not cleaned.get("electric_registration_class")
        ):
            self.add_error(
                "electric_registration_class",
                "電動車請依原廠認證選擇輕型或重型領牌級別。",
            )
        return cleaned

    def save(self, commit=True):
        vehicle_model = super().save(commit=False)
        model_numbers = self.cleaned_data.get("factory_model_numbers") or ()
        if model_numbers:
            vehicle_model.model_number = model_numbers[0]
        if not commit:
            return vehicle_model

        vehicle_model.save()
        self.save_m2m()
        factory_codes = []
        for code in model_numbers:
            normalized_code = normalize_vehicle_model_master_value(code)
            factory_code, created = VehicleFactoryModelCode.objects.get_or_create(
                family=vehicle_model.family,
                normalized_code=normalized_code,
                defaults={"code": code, "active": True},
            )
            if not created and not factory_code.active:
                factory_code.active = True
                factory_code.save(update_fields=["active", "updated_at"])
            factory_codes.append(factory_code)
        vehicle_model.factory_model_codes.set(factory_codes)
        return vehicle_model


class VehicleModelFamilyMoveForm(forms.Form):
    target_family = forms.ModelChoiceField(
        label="移至正確機種",
        queryset=VehicleModelFamily.objects.none(),
        empty_label="請選擇正確機種",
        help_text=(
            "只列出相同品牌的其他機種；若目標已有相同年份與型式，"
            "系統會安全合併並保留兩邊的關聯資料。"
        ),
    )

    def __init__(self, *args, vehicle_model, **kwargs):
        super().__init__(*args, **kwargs)
        self.vehicle_model = vehicle_model
        current_family_id = vehicle_model.family_id
        self.fields["target_family"].queryset = (
            VehicleModelFamily.objects.filter(
                brand__iexact=vehicle_model.brand,
                active=True,
            )
            .exclude(pk=current_family_id)
            .order_by("name", "id")
        )
        self.fields["target_family"].widget.attrs.setdefault("class", "form-control")

    def clean_target_family(self):
        target = self.cleaned_data["target_family"]
        if target.pk == self.vehicle_model.family_id:
            raise ValidationError("目前已屬於這個機種，不需要移動。")
        if target.brand.casefold() != self.vehicle_model.brand.casefold():
            raise ValidationError("只能移動到相同品牌的機種。")
        return target


class VehicleModelVersionMergeForm(forms.Form):
    target_model = forms.ModelChoiceField(
        label="保留哪一筆年式資料",
        queryset=VehicleModel.objects.none(),
        empty_label="請選擇要保留的年式／規格",
        help_text="目前這筆會併入所選資料；訂單、庫存、顏色與商務設定都會保留。",
    )

    def __init__(self, *args, vehicle_model, **kwargs):
        super().__init__(*args, **kwargs)
        self.vehicle_model = vehicle_model
        if vehicle_model.family_id and vehicle_model.model_year:
            self.fields["target_model"].queryset = (
                vehicle_model.family.versions.exclude(pk=vehicle_model.pk)
                .filter(model_year=vehicle_model.model_year)
                .order_by("model_code", "model_number", "id")
            )
        self.fields["target_model"].widget.attrs.setdefault("class", "form-control")

    def clean_target_model(self):
        target = self.cleaned_data["target_model"]
        if target.family_id != self.vehicle_model.family_id:
            raise ValidationError("只能合併同一機種下的年式資料。")
        if target.model_year != self.vehicle_model.model_year:
            raise ValidationError("只能合併相同年份的重複資料。")
        return target


class VehicleModelYearCorrectionForm(forms.Form):
    model_year = forms.IntegerField(
        label="正確年份",
        min_value=1900,
        max_value=2200,
        widget=forms.NumberInput(
            attrs={
                "class": "form-control",
                "inputmode": "numeric",
                "placeholder": "例如：2023",
            }
        ),
        help_text="只修正年份；顏色、售價、分期、庫存及訂單等資料都會保留。",
    )

    def __init__(self, *args, vehicle_model, **kwargs):
        super().__init__(*args, **kwargs)
        self.vehicle_model = vehicle_model
        if not self.is_bound:
            self.initial["model_year"] = vehicle_model.model_year

    def clean_model_year(self):
        model_year = self.cleaned_data["model_year"]
        if model_year == self.vehicle_model.model_year:
            raise ValidationError("目前已是這個年份，不需要修正。")
        return model_year


class LegacyVehicleModelLinkForm(forms.Form):
    vehicle_model = forms.ModelChoiceField(
        label="對應至既有車型",
        queryset=VehicleModel.objects.none(),
        empty_label="請選擇車型",
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["vehicle_model"].queryset = VehicleModel.objects.order_by(
            "brand", "name", "model_year", "model_number"
        )
        self.fields["vehicle_model"].widget.attrs.update(
            {
                "class": "form-control",
                "data-searchable-select": "1",
                "data-search-placeholder": "輸入品牌、車型、型號或年份",
            }
        )


class LegacySalesSourceLinkForm(forms.Form):
    sales_source = forms.ModelChoiceField(
        label="對應至既有通路",
        queryset=SalesSource.objects.none(),
        empty_label="請選擇車行或平台",
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["sales_source"].queryset = SalesSource.objects.order_by(
            "source_type", "name"
        )
        self.fields["sales_source"].widget.attrs.update(
            {
                "class": "form-control",
                "data-searchable-select": "1",
                "data-search-placeholder": "輸入車行或平台名稱",
            }
        )


class LegacyVehicleModelQuickCreateForm(forms.ModelForm):
    brand = forms.ChoiceField(label="品牌")
    colors = forms.CharField(
        label="已知顏色",
        required=False,
        help_text="可用逗號、頓號或換行分隔；系統會自動去除重複顏色。",
        widget=forms.Textarea(attrs={"rows": 2, "placeholder": "例如：白、灰、黑"}),
    )

    class Meta:
        model = VehicleModel
        fields = [
            "brand",
            "energy_type",
            "name",
            "model_number",
            "model_year",
            "model_code",
            "displacement_cc",
            "motor_power_kw",
            "horsepower_hp",
            "electric_registration_class",
        ]
        labels = {
            "brand": "品牌",
            "energy_type": "能源別",
            "name": "機種",
            "model_number": "型號",
            "model_year": "年份",
            "model_code": "型式",
        }
        widgets = {
            "model_year": forms.NumberInput(
                attrs={"min": "1900", "max": "2200", "inputmode": "numeric"}
            ),
            "displacement_cc": forms.NumberInput(attrs={"inputmode": "numeric"}),
            "motor_power_kw": forms.NumberInput(
                attrs={"min": "0", "step": "0.01", "inputmode": "decimal"}
            ),
            "horsepower_hp": forms.NumberInput(
                attrs={"min": "0", "step": "0.01", "inputmode": "decimal"}
            ),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        _apply_brand_choice(self)
        for field_name in ("brand", "energy_type", "name", "model_number", "model_year", "model_code"):
            self.fields[field_name].required = True
        for field in self.fields.values():
            field.widget.attrs.setdefault("class", "form-control")
        apply_mobile_keyboard_attrs(self)

    def cleaned_colors(self):
        raw = self.cleaned_data.get("colors", "")
        values = re.split(r"[、,，\n\r]+", raw)
        unique = []
        seen = set()
        for value in values:
            name = value.strip()
            key = name.casefold()
            if name and key not in seen:
                seen.add(key)
                unique.append(name)
        return unique

    def save(self, commit=True):
        vehicle_model = super().save(commit=commit)
        if commit:
            for color_name in self.cleaned_colors():
                VehicleColor.objects.get_or_create(
                    vehicle_model=vehicle_model,
                    name=color_name,
                    defaults={"active": True},
                )
        return vehicle_model


class LegacySalesSourceQuickCreateForm(forms.ModelForm):
    source_type = forms.ChoiceField(
        label="來源類型",
        choices=SalesSource.SourceType.choices,
        help_text="車行與網路平台會進入各自對帳流程；本店來源不套車行傭金。通路類別由系統自動帶入。",
    )

    class Meta:
        model = SalesSource
        fields = ["name", "address"]
        labels = {
            "name": "來源名稱",
            "address": "地址（選填）",
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for field in self.fields.values():
            field.widget.attrs.setdefault("class", "form-control")
        apply_mobile_keyboard_attrs(self)

    @transaction.atomic
    def save(self, commit=True):
        source = super().save(commit=False)
        source.source_type = self.cleaned_data["source_type"]
        source.category = SalesSourceCategory.default_for(source.source_type)
        if commit:
            source.save()
        return source


class VehiclePriceVersionForm(forms.ModelForm):
    class Meta:
        model = VehiclePriceVersion
        fields = [
            "suggested_price",
            "suggested_price_includes_registration",
            "cash_price",
            "announced_on",
            "effective_from",
            "effective_to",
            "source_note",
            "active",
        ]
        labels = {
            "suggested_price": "分期總價",
            "suggested_price_includes_registration": "此分期總價包含牌險",
            "cash_price": "現金價",
            "announced_on": "原廠／公司通知日期",
            "effective_from": "訂單生效日期",
            "effective_to": "結束日期（選填）",
            "source_note": "來源文件／調整原因",
        }
        help_texts = {
            "suggested_price": "原廠或公司公布的正式售價；是否包含牌險請依下方勾選。",
            "suggested_price_includes_registration": "若公告價格不含牌險，請取消勾選；系統不會自行加減價格。",
            "cash_price": "內部實際採用的現金車價；牌險依車型規則或正式單據另計。",
            "effective_from": "建立訂單時，系統依訂單日期套用當日有效版本。",
            "effective_to": "不填表示持續有效；價格調整時請新增版本，不要覆蓋舊版本。",
            "source_note": "例如營業通報月份、文件名稱或人工調整原因。",
        }
        widgets = {
            "suggested_price": forms.NumberInput(attrs={"inputmode": "numeric"}),
            "cash_price": forms.NumberInput(attrs={"inputmode": "numeric"}),
            "announced_on": DateInput(),
            "effective_from": DateInput(),
            "effective_to": DateInput(),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for field in self.fields.values():
            field.widget.attrs.setdefault("class", "form-control")
        for field_name in (
            "suggested_price",
            "cash_price",
        ):
            if not self.is_bound and self.initial.get(field_name) in (None, 0):
                self.initial[field_name] = ""
        apply_mobile_keyboard_attrs(self)


class AccessoryProductForm(forms.ModelForm):
    class Meta:
        model = AccessoryProduct
        fields = ["name", "kind", "categories", "sale_price", "labor_fee", "cost", "active", "note"]
        widgets = {"categories": forms.CheckboxSelectMultiple}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if "kind" in self.fields:
            # 沒送種類（舊畫面、草稿）就沿用原本的種類，新增時是一般配件。
            self.fields["kind"].required = False
            self.fields["kind"].help_text = (
                "配件金：客人買配件時可折抵的金額，只折配件、最多折到配件小計 0 元，不走折扣核准。"
                "強制險：只能在訂單用「贈送」選，售價固定 0；送了牌險費會扣掉強制險。"
            )
        self.fields["sale_price"].help_text = "配件金填可折抵的金額（例 1000），訂單上會帶出 −1,000。"
        # 配件金沒有工資，可以留空；一般配件仍必填（clean 檢查）。
        self.fields["labor_fee"].required = False
        # 配件金在資料庫存負數售價，畫面上一律顯示成正的配件金金額（T-305）。
        if self.instance.pk and self.instance.is_credit and not self.is_bound:
            self.initial["sale_price"] = self.instance.credit_amount
        # 類別可隨時改、可複選（T-138、T-179）；停用的類別只保留這一項已選的。都不勾就是未分類。
        current = list(self.instance.categories.values_list("pk", flat=True)) if self.instance.pk else []
        self.fields["categories"].queryset = AccessoryCategory.objects.filter(
            Q(active=True) | Q(pk__in=current)
        ).order_by("sort_order", "name")
        self.fields["categories"].help_text = "可複選：同一項配件會出現在每個勾選的類別，改名稱、售價、工資或停用只要改一次。"
        # 核取方塊（類別、啟用）不套 form-control：套了會變成 48px 高的輸入框，勾勾與文字對不齊（2.10.1）。
        for name, field in self.fields.items():
            if name not in {"categories", "active"}:
                field.widget.attrs.setdefault("class", "form-control")
        for field_name in ("sale_price", "labor_fee", "cost"):
            if not self.is_bound and self.initial.get(field_name) in (None, 0):
                self.initial[field_name] = ""
        apply_mobile_keyboard_attrs(self)

    def clean(self):
        data = super().clean()
        kind = (data.get("kind") if "kind" in self.fields else None) or self.instance.kind
        if "kind" in self.fields:
            data["kind"] = kind
        if self.instance.pk and kind != self.instance.kind and self.instance.order_lines.exists():
            self.add_error("kind", "已有訂單使用這一項，不能改種類；請另外新增一筆。")
            return data
        price, labor = data.get("sale_price"), data.get("labor_fee")
        if kind == AccessoryProduct.Kind.CREDIT:
            if price is not None and price <= 0:
                self.add_error("sale_price", "請填配件金金額（大於 0）。")
            if labor:
                self.add_error("labor_fee", "配件金沒有安裝工資，請留 0。")
            if data.get("cost"):
                self.add_error("cost", "配件金沒有成本，請留空。")
            if price is not None and price > 0:
                data["sale_price"] = -price
            data["labor_fee"] = Decimal("0")
        elif kind == AccessoryProduct.Kind.COMPULSORY_INSURANCE:
            # 強制險（T-309）：只能贈送，售價與工資固定 0；金額看訂單的強制險試算，不在主檔填。
            if price:
                self.add_error("sale_price", "強制險只能贈送，售價請填 0。")
            if labor:
                self.add_error("labor_fee", "強制險沒有安裝工資，請留 0。")
            data["labor_fee"] = Decimal("0")
        else:
            if labor is None and "labor_fee" not in self.errors:
                self.add_error("labor_fee", forms.Field.default_error_messages["required"])
            for name, value in (("sale_price", price), ("labor_fee", labor)):
                if value is not None and value < 0:
                    self.add_error(name, "金額不可小於零。")
        return data


class AccessoryProductBulkForm(AccessoryProductForm):
    """配件清單上直接修改（T-178）：沿用單筆表單的驗證（名稱不重複、金額格式），不含內部備註。
    金額照實帶出目前值（0 也顯示），避免沒動到的欄位因為空白而被當成修改。"""

    class Meta(AccessoryProductForm.Meta):
        fields = ["name", "categories", "sale_price", "labor_fee", "cost", "active"]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for field_name in ("sale_price", "labor_fee", "cost"):
            self.initial[field_name] = getattr(self.instance, field_name)
        if self.instance.is_credit:
            self.initial["sale_price"] = self.instance.credit_amount


class AccessoryCategoryForm(forms.ModelForm):
    """配件類別（T-138；使用者 2026-11-14 T-179 恢復自行管理）：名稱、排序（數字小的排前面）、啟用。"""

    class Meta:
        model = AccessoryCategory
        fields = ["name", "sort_order", "active"]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["sort_order"].help_text = "數字小的排前面。"
        for name, field in self.fields.items():
            if name != "active":
                field.widget.attrs.setdefault("class", "form-control")
        apply_mobile_keyboard_attrs(self)


class AccessoryProductMergeForm(forms.Form):
    """把重複或打錯的配件併到另一項（T-138）：訂單上的配件名稱與金額不變，只改掛到保留的那一項，原項目停用。"""

    target = forms.ModelChoiceField(label="併入哪一項", queryset=AccessoryProduct.objects.none(), empty_label="請選擇要保留的配件")

    def __init__(self, *args, source, **kwargs):
        super().__init__(*args, **kwargs)
        # 一般配件與配件金不能互相合併（T-305）：合併只改掛主檔，金額正負會對不上。
        self.fields["target"].queryset = AccessoryProduct.objects.filter(active=True, kind=source.kind).exclude(pk=source.pk).order_by("name")
        self.fields["target"].widget.attrs.update({"class": "form-control"})


class VehicleSettlementCostRuleForm(forms.ModelForm):
    class Meta:
        model = VehicleSettlementCostRule
        fields = [
            "vehicle_model",
            "amount",
            "announced_on",
            "effective_from",
            "effective_to",
            "note",
            "active",
        ]
        widgets = {
            "amount": forms.NumberInput(attrs={"inputmode": "numeric"}),
            "announced_on": DateInput(),
            "effective_from": DateInput(),
            "effective_to": DateInput(),
            "note": forms.Textarea(attrs={"rows": 3}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # T-286：機種工作區改唯讀後，停用機種的成本版本也在這裡設定；停用的排在後面並標「（停用）」。
        self.fields["vehicle_model"].queryset = VehicleModel.objects.order_by(
            "-active", "brand", "name", "-model_year"
        )
        self.fields["vehicle_model"].label = "機種／型號／年份"
        self.fields["vehicle_model"].label_from_instance = lambda vehicle: (
            f"{vehicle.name}／{vehicle.model_number or '型號待補'}／"
            f"{vehicle.model_year or '年份待補'}{'' if vehicle.active else '（停用）'}"
        )
        for field in self.fields.values():
            field.widget.attrs.setdefault("class", "form-control")
        apply_mobile_keyboard_attrs(self)


class VehicleColorMasterForm(forms.ModelForm):
    class Meta:
        model = VehicleColor
        fields = ["name", "code", "active"]
        labels = {"name": "顏色"}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for field in self.fields.values():
            field.widget.attrs.setdefault("class", "form-control")
        # 原廠色碼選填；有填時各畫面顯示「名稱 色碼」，例如「帕瑪森白 W17」（T-223）。
        self.fields["code"].widget.attrs.update({"placeholder": "例如 W17", "autocapitalize": "characters",
                                                 "spellcheck": "false", "autocomplete": "off", "maxlength": "20"})

    def clean_code(self):
        return "".join((self.cleaned_data.get("code") or "").split()).upper()

    def has_changed(self):
        # 官網預填色名未修改時，表單值與預填相同；新列有色名仍須建立。
        if not self.instance.pk and self.is_bound and (self.data.get(self.add_prefix("name")) or "").strip():
            return True
        return super().has_changed()


class BaseVehicleColorFormSet(BaseInlineFormSet):
    def get_queryset(self):
        return super().get_queryset().order_by("-active", "name", "id")

    @staticmethod
    def _is_used_color(color):
        return bool(
            color.pk
            and (
                color.vehicleinventory_set.exists()
                or color.salesorder_set.exists()
            )
        )

    def _should_delete_form(self, form):
        return super()._should_delete_form(form) and not self._is_used_color(
            form.instance
        )

    def clean(self):
        super().clean()
        names = {}
        for index, form in enumerate(self.forms, start=1):
            if not hasattr(form, "cleaned_data"):
                continue
            if form.cleaned_data.get("DELETE"):
                color = form.instance
                if self._is_used_color(color):
                    # 舊頁面或驗證失敗後可能殘留隱藏的 DELETE。已被歷史資料
                    # 使用的顏色一律安全轉為停用，避免把「取消啟用」誤判成刪除。
                    form.cleaned_data["DELETE"] = False
                    form.cleaned_data["active"] = False
                    form.instance.active = False
                    continue
                continue
            name = (form.cleaned_data.get("name") or "").strip()
            if not name:
                continue
            key = name.casefold()
            if key in names:
                form.add_error("name", f"與第 {names[key]} 列顏色重複。")
            else:
                names[key] = index


VehicleColorMasterFormSet = inlineformset_factory(
    VehicleModel,
    VehicleColor,
    form=VehicleColorMasterForm,
    formset=BaseVehicleColorFormSet,
    extra=1,
    can_delete=True,
)


NON_PERFORMANCE_LEDGER_FIELDS = ("actual_disbursement", "vehicle_cost")
NON_PERFORMANCE_LEDGER_HELP = "代交車、中獎車沒有車價收入與車輛成本，固定為 0。"


def non_performance_ledger(profile):
    """收支的車價收入、車輛成本是否標「不適用」（T-320）：代交車、中獎車且不是 Excel 匯入單。"""
    order = getattr(profile, "order", None) if profile.order_id else None
    return bool(order and order.zero_vehicle_finance)


class OrderOperationsForm(forms.ModelForm):
    confirm_legacy_finance = forms.BooleanField(
        label="我已核對本單收支，採目前金額計入淨利", required=False,
        help_text="請先逐項確認金額，並填寫本次更新說明；不會變更收款狀態。",
    )
    financial_revision = forms.CharField(required=False, widget=forms.HiddenInput())
    # 系統同步、不能在此修改的欄位：說明從哪裡來、要改去哪裡（使用者 2026-11-03 p3：「自動同步」不算說明清楚）。
    SYNCED_FIELD_HELP = {
        "dealer_name": "跟著訂單的車行；要改請按頁首「變更車行」。",
        "installment_fee_income": "＝訂單的分期開辦費；要改請到「訂車與配件」的分期資料。",
        "installment_transfer_confirmed": "分期公司撥款在「統一撥款對帳」入帳後自動打勾。",
        "card_fee_income": "＝下方收款列「向客戶收取手續費」的合計。",
        "card_fee_expense": "＝收款紀錄的銀行實扣手續費合計。",
        "actual_disbursement": "已在「統一撥款對帳」入帳；要更正請到對帳頁取消入帳。",
    }
    # 直接打 6 碼年月（使用者 2026-10-22 T-93）；資料庫仍是日期欄位，存成當月 1 日。
    old_vehicle_manufactured_on = YearMonthDateField(label="舊車出廠年月", required=False)
    vehicle_control_password = forms.CharField(
        label="車控密碼",
        required=False,
        widget=forms.PasswordInput(render_value=False),
        help_text="留空表示保留目前密碼。",
    )
    battery_password = forms.CharField(
        label="電池合約密碼",
        required=False,
        widget=forms.PasswordInput(render_value=False),
        help_text="留空表示保留目前密碼。",
    )
    change_reason = forms.CharField(
        label=NOTE_LABEL,
        required=False,
        help_text=NOTE_HELP,
        widget=forms.Textarea(attrs={"rows": 2}),
    )

    class Meta:
        model = OrderOperationsProfile
        exclude = [
            "order",
            "vehicle_cost_manual",
            "vehicle_cost_rule",
            "vehicle_cost_registration_date",
            "vehicle_cost_locked_at",
            "vehicle_cost_locked_by",
            "incentive_rule",
            "incentive_registration_date",
            "incentive_locked_at",
            "incentive_locked_by",
            "manual_financial_fields",
            "dealer_commission_base",
            "dealer_commission_adjustment",
            "dealer_commission_policy",
            "dealer_commission_registration_date",
            "dealer_commission_locked_at",
            "vehicle_control_password_encrypted",
            "battery_password_encrypted",
            "updated_by",
            # 發票號碼與發票日期改在領牌步驟編輯（T-388 `RegistrationInvoiceForm`），收支表單不重複顯示。
            "invoice_date",
            "balance_invoice_number",
            # 各單位補助進度改由補助申請項目彙整；舊欄位保留在資料庫，不再編輯或顯示。
            "industry_bureau_status",
            "environment_ministry_status",
            "local_government_status",
        ]
        widgets = {
            "subsidy_applied_on": DateInput(),
            "scrapped_on": DateInput(),
            "recycled_on": DateInput(),
            "battery_activated_on": DateInput(),
            "other_fulfillment": forms.Textarea(attrs={"rows": 2}),
            "installment_info": forms.Textarea(attrs={"rows": 2}),
        }

    # 訂單工作台把營運資料拆到各步驟：舊車與報廢、補助追蹤在補助步驟，車控與贈品在交車步驟，其餘在收支步驟。
    # T-428（使用者 2026-12-04 選 B）：舊車主銀行與帳號跟撥款帳戶同一區段、同一套權限；完全選填。
    OLD_OWNER_BANK_FIELDS = ("old_owner_bank_name", "old_owner_remittance_account")
    SUBSIDY_SECTION_FIELDS = {"subsidy_amount", "bank_name", "remittance_account", "subsidy_applied_on", *OLD_OWNER_BANK_FIELDS}
    OLD_VEHICLE_SECTION_FIELDS = {
        "old_vehicle_engine_number", "old_vehicle_brand",
        "old_vehicle_displacement_cc", "old_vehicle_manufactured_on", "scrapped_on", "recycled_on",
    }
    FULFILLMENT_SECTION_FIELDS = {
        "vehicle_control_account", "vehicle_control_password", "battery_plan", "battery_activated_on",
        "battery_account", "battery_password", "battery_rate_plan", "vehicle_control_confirmed",
    }
    # 贈品與履約拿掉（使用者 2026-10-21 T-57）：欄位與既有值保留在資料庫，任何區段都不再顯示或寫入。
    RETIRED_FULFILLMENT_FIELDS = {
        "helmet", "company_gift_or_remittance", "platform_gift", "other_fulfillment", "customer_service_phone",
    }
    SECTION_COMMON_FIELDS = {"financial_revision", "change_reason"}

    def __init__(self, *args, section=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.section = section
        # 交車前確認：承辦人勾選即完成，確認人與時間由畫面送出時記錄。
        self.fields["vehicle_control_confirmed"] = forms.BooleanField(
            label="車控與電池合約已確認", required=False, initial=bool(self.instance.vehicle_control_confirmed_at))
        if section == "subsidy":
            keep = self.SUBSIDY_SECTION_FIELDS | self.SECTION_COMMON_FIELDS
        elif section == "old_vehicle":
            keep = self.OLD_VEHICLE_SECTION_FIELDS | self.SECTION_COMMON_FIELDS
        elif section == "fulfillment":
            keep = self.FULFILLMENT_SECTION_FIELDS | self.SECTION_COMMON_FIELDS
        elif section == "finance":
            keep = (set(self.fields) - self.SUBSIDY_SECTION_FIELDS - self.OLD_VEHICLE_SECTION_FIELDS
                    - self.FULFILLMENT_SECTION_FIELDS)
        elif section == "standalone":
            # 獨立營運資料頁也拿掉補助撥款追蹤（使用者 2026-10-22 T-88）：值保留，銀行與帳戶改在補助申請項目標題列編輯。
            keep = set(self.fields) - self.SUBSIDY_SECTION_FIELDS
        else:
            keep = set(self.fields)
        # 分期資訊由訂單同步、訂單與配件已看得到，收支頁不再顯示也不從表單寫入（使用者 2026-10-21 T-48）。
        keep.discard("installment_info")
        keep -= self.RETIRED_FULFILLMENT_FIELDS
        for name in list(self.fields):
            if name not in keep:
                self.fields.pop(name)
        # 畫面上沒有這組欄位（沒有汰舊，或部署切換期間的舊版頁面）時送出，不可把已存的舊車主帳號清成空白。
        if self.is_bound:
            for name in self.OLD_OWNER_BANK_FIELDS:
                if name in self.fields and self.add_prefix(name) not in self.data:
                    self.fields.pop(name)
        # 畫面上已有小標「舊車主銀行與帳號」，欄名跟撥款帳戶那組一樣叫「銀行」「匯款帳戶」。
        for name, label in zip(self.OLD_OWNER_BANK_FIELDS, ("銀行", "匯款帳戶")):
            if name in self.fields:
                self.fields[name].label = label
        self._default_vehicle_control_password()
        self._default_vehicle_control_account()
        synced_fields = {
            "dealer_name",
            "installment_fee_income",
            "installment_info",
            "payment_confirmed",
            "installment_transfer_confirmed",
            "card_fee_income",
            "card_fee_expense",
        }
        self.initial["financial_revision"] = self.instance.updated_at.isoformat() if self.instance.updated_at else ""
        for name in ("vehicle_control_account", "battery_account"):
            if name in self.fields:
                self.fields[name].widget.attrs["autocomplete"] = "off"
                self.fields[name].widget.attrs["data-no-recent-values"] = ""
        for name in ("vehicle_control_password", "battery_password"):
            if name in self.fields:
                self.fields[name].widget.attrs["autocomplete"] = "new-password"
        if "confirm_legacy_finance" in self.fields and self.instance.legacy_finance_reconciliation.get("status") not in ("missing", "mismatch", "invalid", "preserved_changes"):
            self.fields.pop("confirm_legacy_finance")
        if self.instance.legacy_finance_reconciliation:
            synced_fields.discard("vehicle_cost")
        if self.instance.payment_disbursement_snapshot:
            synced_fields.add("actual_disbursement")
        # 代交車、中獎車（T-320）：車價收入、車輛成本固定 0，收支畫面標「不適用」、不能修改（匯入單照舊）。
        not_applicable = NON_PERFORMANCE_LEDGER_FIELDS if non_performance_ledger(self.instance) else ()
        synced_fields.update(not_applicable)
        for name, field in self.fields.items():
            field.widget.attrs.setdefault("class", "form-control")
            if name in synced_fields:
                field.disabled = True
                field.help_text = (NON_PERFORMANCE_LEDGER_HELP if name in not_applicable
                                   else self.SYNCED_FIELD_HELP.get(name, "由訂單或收款紀錄自動同步。"))
            if isinstance(field, forms.DecimalField):
                field.required = False
                if name in {
                    "registration_tax_expense",
                    "compulsory_insurance_expense",
                    "plate_selection_expense",
                    "registration_tax_income",
                    "compulsory_insurance_income",
                    "plate_selection_income",
                    "agency_fee_income",
                    "installment_fee_expense",
                    "sales_bonus",
                    "promotion_subsidy",
                    "installment_interest_subsidy",
                    "actual_disbursement",
                }:
                    field.help_text = (
                        "系統會先帶入，可人工修改；修改後不再被訂單同步覆蓋。"
                    )
                if not self.is_bound and self.initial.get(name) in (None, 0, Decimal("0")):
                    self.initial[name] = ""
        apply_mobile_keyboard_attrs(self)

    def _default_vehicle_control_password(self):
        """還沒存過車控密碼時預設新車主手機號碼，以明碼顯示讓人員核對或修改（使用者 2026-10-15）。"""
        field = self.fields.get("vehicle_control_password")
        order = getattr(self.instance, "order", None)
        if field is None or order is None or self.instance.vehicle_control_password_encrypted:
            return
        digits = re.sub(r"\D", "", order.owner_phone or "")
        if digits.startswith("886"):
            digits = "0" + digits[3:]
        if not re.fullmatch(r"09\d{8}", digits):
            return
        field.widget = forms.TextInput()
        field.initial = digits
        field.help_text = "預設為新車主手機號碼，可直接修改；儲存後加密保存。"

    def _default_vehicle_control_account(self):
        """車控帳號空白時預設新車主 Email 中 @ 之前的部分，可直接修改後儲存（使用者 2026-11-11 T-144）。"""
        field = self.fields.get("vehicle_control_account")
        order = getattr(self.instance, "order", None)
        if field is None or order is None or self.is_bound or self.instance.vehicle_control_account:
            return
        local, at, _domain = (order.owner_email or "").strip().partition("@")
        local = local.strip()
        if not at or not local:
            return
        self.initial["vehicle_control_account"] = local[: field.max_length] if field.max_length else local
        field.help_text = "預設為新車主 Email 中 @ 之前的部分，可直接修改。"

    def clean(self):
        cleaned = super().clean()
        for name, field in self.fields.items():
            if isinstance(field, forms.DecimalField) and cleaned.get(name) is None:
                cleaned[name] = Decimal("0")
        if cleaned.get("financial_revision") != self.initial.get("financial_revision"):
            raise forms.ValidationError(self.STALE_REVISION_MESSAGE, code=self.STALE_REVISION_CODE)
        return cleaned

    # 版本衝突不是哪個欄位填錯（使用者 2026-10-22 T-92）：同頁自動儲存改用這句，不再要人「修正下列欄位」。
    STALE_REVISION_CODE = "stale_revision"
    STALE_REVISION_MESSAGE = "這張訂單剛被系統或他人更新，請重新整理頁面後再修改。"

    @property
    def stale_revision(self):
        return self.has_error(NON_FIELD_ERRORS, self.STALE_REVISION_CODE)


CONFIRMED_PAYMENT_LOCKED_FIELDS = (
    "receipt_kind", "received_amount", "received_on", "payment_method", "receiving_account",
    "card_principal", "card_fee_charged", "bank_card_fee",
)
CONFIRMED_PAYMENT_HELP = "已確認入帳；勾錯可取消勾選「已確認」後修改。"


def lock_confirmed_payment_fields(form, read_only=False):
    """已確認收款為入帳事實；畫面鎖定欄位，模型另有同樣的防改保護。
    勾錯可單獨取消「已確認」（使用者 2026-10-17）；已沖銷的收款連勾選也鎖定。"""
    payment = form.instance
    locked = set(form.fields) if read_only else set()
    form.payment_locked = bool(payment.pk and payment.confirmed)
    form.payment_reversed = bool(form.payment_locked and payment.reversal_entries.exists())
    if form.payment_locked:
        locked |= set(CONFIRMED_PAYMENT_LOCKED_FIELDS) & set(form.fields)
        if form.payment_reversed and "confirmed" in form.fields:
            locked.add("confirmed")
        if payment.proof and "proof" in form.fields:
            locked.add("proof")
    for name in locked:
        form.fields[name].disabled = True
    if form.payment_locked and not form.payment_reversed and "received_amount" in form.fields:
        form.fields["received_amount"].help_text = CONFIRMED_PAYMENT_HELP
    return locked


def check_duplicate_receipt(form, cleaned, *, order, kind):
    """新確認的收款若與既有已確認收款同日同額，須明確勾選非重複。"""
    form.duplicate_of = None
    if form.instance.pk and form.instance.confirmed:
        return
    if not cleaned.get("confirmed") or order is None:
        return
    from sales.services.payment_ledger import find_duplicate_receipt

    duplicate = find_duplicate_receipt(
        form.instance, order=order, received_amount=cleaned.get("received_amount"),
        received_on=cleaned.get("received_on"), kind=kind,
    )
    if duplicate is None:
        return
    form.duplicate_of = duplicate
    if not cleaned.get("duplicate_confirmed"):
        form.add_error(
            "duplicate_confirmed",
            f"與「{duplicate.item_name}」同日同額（{duplicate.received_amount:,.0f} 元），"
            "如確實為另一筆收款請勾選確認。",
        )


class PaymentRecordForm(forms.ModelForm):
    receipt_kind = forms.ChoiceField(label="款項分類", choices=PaymentRecord.ReceiptKind.choices, required=False)
    duplicate_confirmed = forms.BooleanField(
        label="確認非重複收款", required=False,
        help_text="與另一筆已確認收款同日同額時，確認這是另一筆實際收到的款項。",
    )

    # 收款明細只留「向客戶收取手續費」（使用者 2026-10-21 T-54）：刷卡本金、銀行實扣手續費、收款帳戶、
    # 收款證明、備註不在表單裡，儲存時不會寫入，既有值與檔案保留；刷卡手續費支出照舊由收款列加總（以後為 0）。
    class Meta:
        model = PaymentRecord
        fields = [
            "item_name",
            "receipt_kind",
            "expected_amount",
            "received_amount",
            "card_fee_charged",
            "received_on",
            "payment_method",
            "confirmed",
        ]
        widgets = {
            "received_on": DateInput(),
        }

    def __init__(self, *args, read_only=False, parent_order=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.read_only = read_only
        self.parent_order = parent_order
        self.original_expected_amount = self.instance.expected_amount or Decimal("0")
        self.fields["payment_method"].widget = forms.Select(
            choices=[
                ("", "請選擇"),
                ("現金", "現金"),
                ("匯款", "匯款"),
                ("刷卡", "刷卡"),
                ("分期撥款", "分期撥款"),
                ("其他", "其他"),
            ]
        )
        self.fields["payment_method"].label = "收款方式"
        # 訂單頁自動儲存：勾選確認入帳前先確認，入帳後金額與日期會鎖定（使用者 2026-10-15）。
        if "confirmed" in self.fields:
            self.fields["confirmed"].widget.attrs.update({
                "data-autosave-confirm": "確認已收到這筆款項？確認入帳後，金額、日期與收款方式會鎖定。",
                # 鎖定前確認卡（T-130 第 3 層）：列出畫面上即將入帳的值，日期與方式空白時不能確認。
                "data-lock-confirm": "確認這筆款項已入帳", "data-lock-confirm-label": "確認入帳並鎖定",
                "data-lock-lead": "確認後會用下面這些值入帳，金額、日期與收款方式會鎖定；要改請先取消已確認。",
                "data-lock-fields": "item_name received_amount card_fee_charged received_on payment_method receiving_account",
                "data-lock-required": "received_amount received_on payment_method",
            })
        original_method = self.initial.get("payment_method")
        widget = self.fields["payment_method"].widget
        if original_method and original_method not in {key for key, _label in widget.choices}:
            widget.choices = [*widget.choices, (original_method, f"{original_method}（原資料）")]
        # 收款明細 formset 會把同一張訂單傳進來（parent_order），同一張單就直接用，不逐列再查訂單（T-281）。
        same_order = self.parent_order is not None and self.parent_order.pk == self.instance.order_id
        order = self.instance.order if self.instance.order_id and not same_order else self.parent_order
        if order is not None and order.source_type == SalesOrder.SourceType.DEALER:
            # 車行單向車行收錢：款項分類顯示「車行收款」，資料值仍是 customer（T-125 問題 2 方案 A）。
            self.fields["receipt_kind"].choices = [
                (value, "車行收款" if value == PaymentRecord.ReceiptKind.CUSTOMER else label)
                for value, label in self.fields["receipt_kind"].choices
            ]
        if self.instance and self.instance.system_key:
            self.fields["receipt_kind"].disabled = True
            self.fields["receipt_kind"].help_text = "由訂單自動同步。"
            # 系統列的項目名稱可以改，改過後同步不再覆寫（T-125 問題 1 方案 B）。
            self.fields["item_name"].help_text = "可以改名；改過後不會被系統改回。"
            self.fields["item_name"].required = False
            self.initial["receipt_kind"] = self.instance.effective_receipt_kind
            if self.instance.system_key == "platform_disbursement":
                # 平台撥款列與分期公司撥款同屬撥款，畫面上照實稱「平台撥款」（T-96）。
                self.fields["receipt_kind"].choices = [(PaymentRecord.ReceiptKind.LENDER, "平台撥款")]
                widget.choices = [*(choice for choice in widget.choices if choice[0] != "平台撥款"), ("平台撥款", "平台撥款")]
        for name, field in self.fields.items():
            field.widget.attrs.setdefault("class", "form-control")
            if isinstance(field, forms.DecimalField):
                field.required = False
                if self.initial.get(name) in (None, 0, Decimal("0")):
                    self.initial[name] = ""
        lock_confirmed_payment_fields(self, read_only=read_only)
        # 應收一律照系統計算（使用者 2026-10-21 T-46）：畫面不顯示、後端也不接受修改應收金額。
        self.fields["expected_amount"].disabled = True
        apply_mobile_keyboard_attrs(self)

    def clean(self):
        cleaned = super().clean()
        cleaned["receipt_kind"] = cleaned.get("receipt_kind") or self.instance.effective_receipt_kind
        if self.instance.system_key and not (cleaned.get("item_name") or "").strip():
            # 系統列沒送項目名稱（或清空）時保留原名稱，不算改名。
            cleaned["item_name"] = self.instance.item_name
        card_fee = cleaned.get("card_fee_charged") or Decimal("0")
        for name, field in self.fields.items():
            if isinstance(field, forms.DecimalField) and cleaned.get(name) is None:
                cleaned[name] = Decimal("0")
        for name in ("expected_amount", "received_amount"):
            if cleaned.get(name) is not None and cleaned[name] < 0:
                self.add_error(name, "收款金額不可為負數；退款請使用退款流程。")
        if card_fee and cleaned.get("payment_method") != "刷卡":
            self.add_error("payment_method", "填寫刷卡手續費時，付款方式必須選擇「刷卡」。")
        # 收款明細可直接刪除（使用者 2026-10-21 T-47 方案 A）：檢查在表單組 clean（刪除列不跑單列驗證）；
        # 刪除寫入處理紀錄快照、不能還原，系統列（訂金、尾款、分期撥款）刪除後由同步重建為未收的應收列。
        if self.read_only and self.has_changed():
            self.add_error(None, "已取消訂單的收款已結算，不能修改。")
        if not cleaned.get("DELETE"):
            check_duplicate_receipt(self, cleaned, order=self.instance.order if self.instance.order_id else None, kind=cleaned.get("receipt_kind"))
        return cleaned

    def save(self, commit=True):
        payment = super().save(commit=False)
        if payment.system_key and "item_name" in self.changed_data and payment.item_name:
            payment.item_name_overridden = True
        if commit:
            payment.save()
        return payment


class DeliveryPaymentForm(forms.ModelForm):
    PAYMENT_METHOD_CHOICES = (
        ("", "請選擇"),
        ("現金", "現金"),
        ("匯款", "匯款"),
        ("刷卡", "刷卡"),
        ("其他", "其他"),
    )

    received_amount = forms.DecimalField(
        label="實收金額",
        max_digits=12,
        decimal_places=0,
        min_value=Decimal("0"),
    )
    received_on = forms.DateField(
        label="收款日期",
        required=False,
        widget=DateInput(),
    )
    payment_method = forms.ChoiceField(
        label="收款方式",
        choices=PAYMENT_METHOD_CHOICES,
        required=False,
    )
    confirmed = forms.BooleanField(
        label="確認此筆尾款已收妥",
        required=False,
    )
    # 交車收尾款不再要求「確認非重複收款」，也不填收款帳戶（使用者 2026-10-21 T-64，與 T-29 訂金步驟一致）；
    # 收款證明也不在交車時上傳（2026-10-22 T-68）。既有的收款帳戶與已上傳證明保留在資料庫。
    class Meta:
        model = PaymentRecord
        fields = [
            "received_amount",
            "received_on",
            "payment_method",
            "note",
            "confirmed",
        ]
        labels = {
            "note": "收款備註",
        }

    def __init__(self, *args, due=None, **kwargs):
        super().__init__(*args, **kwargs)
        # 交車時收尾款（使用者 2026-10-22 T-75）：due＝交車判斷的應收（payment_summary 的 delivery_due）；
        # 應收大於 0 時實收必填且不得少於應收，應收為 0 時不必填。其他地方沿用尾款列的應收。
        self.due = due
        if due is not None:
            self.fields["received_amount"].required = due > 0
            self.fields["received_amount"].widget.attrs["data-delivery-due"] = f"{due:.0f}"
        if not self.is_bound:
            if not self.instance.received_amount:
                self.initial["received_amount"] = None
            # 收款日期不預填今天（T-130 第 1 層）：有實收時必須自己選日期（clean 會擋）。
            allowed_methods = {value for value, _label in self.PAYMENT_METHOD_CHOICES}
            if self.instance.payment_method not in allowed_methods:
                self.initial["payment_method"] = ""
        for field in self.fields.values():
            field.widget.attrs.setdefault("class", "form-control")
        self.fields["confirmed"].widget.attrs["class"] = "form-check"
        self.fields["received_amount"].widget.attrs.update(
            {"inputmode": "numeric", "min": "0"}
        )
        self.was_confirmed = bool(self.instance.pk and self.instance.confirmed)
        lock_confirmed_payment_fields(self)
        apply_mobile_keyboard_attrs(self)


    def clean(self):
        cleaned = super().clean()
        received = cleaned.get("received_amount") or Decimal("0")
        expected = self.instance.expected_amount or Decimal("0")
        if received > 0:
            if not cleaned.get("received_on"):
                self.add_error("received_on", "已有實收金額時，請填寫收款日期。")
            if not cleaned.get("payment_method"):
                self.add_error("payment_method", "已有實收金額時，請選擇收款方式。")
        if self.due is not None:
            if self.due > 0 and received < self.due:
                self.add_error("received_amount", f"應收 {self.due:,.0f} 元，實收金額不得少於應收（尚差 {self.due - received:,.0f} 元）。")
        elif cleaned.get("confirmed") and not self.was_confirmed and received < expected:
            shortage = expected - received
            self.add_error(
                "confirmed",
                f"尚差 {shortage:,.0f} 元，不可標記為已收清。",
            )
        return cleaned

    def save(self, actor_name, commit=True):
        payment = super().save(commit=False)
        if payment.confirmed and not self.was_confirmed:
            payment.confirmed_by = actor_name
            payment.confirmed_at = timezone.now()
        elif not payment.confirmed:
            payment.confirmed_by = ""
            payment.confirmed_at = None
        if commit:
            payment.save()
        return payment


class DepositStepForm(forms.Form):
    """訂單頁「訂金」步驟（使用者 2026-10-20 T-29 方案 A）：訂金只有一個數字，改了就自動儲存。
    「已收妥」打開＝確認入帳、關掉＝取消已確認；沒有收款帳戶、收款證明與非重複勾選。"""

    amount = forms.DecimalField(label="訂金金額", max_digits=12, decimal_places=0, min_value=Decimal("0"), required=False)
    received_on = forms.DateField(label="收款日期", required=False, widget=DateInput())
    method = forms.ChoiceField(label="收款方式", required=False)
    note = forms.CharField(label="收款備註", max_length=250, required=False)
    confirmed = forms.BooleanField(label="已收妥", required=False)

    def __init__(self, *args, order, payment, **kwargs):
        from sales.services.deposit_step import method_value
        super().__init__(*args, **kwargs)
        # 沒有訂金的單沒有訂金列（T-125）：用未存的空白列顯示表單，填了訂金才由服務建立。
        payment = payment if payment is not None else PaymentRecord(order=order, system_key="deposit")
        self.order, self.payment = order, payment
        self.fields["method"].choices = [("", "請選擇"), *SalesOrder.PaymentMethod.choices]
        confirmed = bool(payment.confirmed)
        self.initial.update({
            "amount": (payment.received_amount if confirmed else order.deposit_amount) or None,
            # 不再預填今天（T-130 第 1 層）：沒有日期就留空，標記已收妥前必須選。
            "received_on": payment.received_on or order.deposit_date,
            "method": method_value(order, payment.payment_method) if confirmed else order.deposit_method,
            "note": payment.note,
            "confirmed": confirmed,
        })
        for field in self.fields.values():
            field.widget.attrs.setdefault("class", "form-control")
        self.fields["amount"].widget.attrs.update(inputmode="numeric", min="0", placeholder="沒有訂金請留空")
        confirm = self.fields["confirmed"].widget.attrs
        confirm.update({"class": "deposit-receipt__input", "role": "switch"})
        # 已收妥即入帳：金額、日期、方式鎖定，要改先關掉「已收妥」（2026-10-17 取消已確認規則）。
        if confirmed:
            for name in ("amount", "received_on", "method"):
                self.fields[name].disabled = True
        else:
            confirm["data-autosave-confirm"] = "確認這筆訂金已收妥？打開後即入帳，金額、日期與方式會鎖定。"
            # 鎖定前確認卡（T-130 第 3 層）：列出即將入帳的訂金金額、日期與方式。
            confirm.update({
                "data-lock-confirm": "確認訂金已收妥", "data-lock-confirm-label": "確認收妥並鎖定",
                "data-lock-lead": "打開後這筆訂金就入帳，金額、日期與方式會鎖定；要改請先關掉「已收妥」。",
                "data-lock-fields": "amount received_on method", "data-lock-required": "amount received_on method",
            })
        if payment.pk and payment.reversal_entries.exists():
            self.fields["confirmed"].disabled = True
        from sales.services.deposit_step import deposit_warning
        # 收妥後也保留多收提醒（T-431 A-04），以實收金額判斷。
        self.deposit_warning = deposit_warning(order, payment.received_amount if confirmed else None)

    def clean(self):
        cleaned = super().clean()
        if self.payment.confirmed:
            return cleaned
        amount = cleaned.get("amount") or Decimal("0")
        from sales.services.deposit_step import deposit_limit_error
        limit_error = deposit_limit_error(self.order, amount)
        if limit_error:
            self.add_error("amount", limit_error)
        if cleaned.get("confirmed"):
            if amount <= 0:
                self.add_error("amount", "請先填訂金金額，才能標記已收妥。")
            if not cleaned.get("method"):
                self.add_error("method", "標記已收妥前請選收款方式。")
            if not cleaned.get("received_on"):
                self.add_error("received_on", "標記已收妥前請選收款日期。")
        return cleaned


class VehicleModelCommissionForm(forms.Form):
    base_dealer_commission = forms.DecimalField(
        label="車行基礎傭金",
        max_digits=12,
        decimal_places=0,
        min_value=Decimal("0"),
        help_text="車行銷售此車型時的預設傭金；特定車行的加減金額仍在通路資料維護。",
        widget=forms.NumberInput(attrs={"min": "0", "inputmode": "numeric"}),
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["base_dealer_commission"].widget.attrs.setdefault(
            "class", "form-control"
        )
        apply_mobile_keyboard_attrs(self)


class ReconciliationRecordForm(forms.ModelForm):
    duplicate_confirmed = forms.BooleanField(label="確認非重複收款", required=False)

    class Meta:
        model = PaymentRecord
        # 確認日期不手填，按下入帳當天由系統記錄（使用者 2026-10-22 T-96）。
        fields = [
            "expected_amount",
            "received_amount",
            "note",
        ]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.original_expected_amount = self.instance.expected_amount or Decimal("0")
        for field in self.fields.values():
            field.widget.attrs.setdefault("class", "form-control")
        self.fields["received_amount"].required = True
        # 沒填時指明是哪一欄（T-403 B-06），原本只寫「這個欄位是必須的」。
        self.fields["received_amount"].error_messages["required"] = "請先填實際金額，不能空白"
        # 保留舊版對帳表單／既有自動化只提交實收欄位的相容性；
        # 新版畫面仍會送出此值，未送出時沿用目前預計金額。
        self.fields["expected_amount"].required = False
        self.fields["expected_amount"].widget.attrs.update(
            {"min": "0", "step": "1", "inputmode": "numeric"}
        )
        self.was_confirmed = bool(self.instance.pk and self.instance.confirmed)
        lock_confirmed_payment_fields(self, read_only=self.instance.is_adjustment)
        apply_mobile_keyboard_attrs(self)

    def clean(self):
        cleaned = super().clean()
        if self.instance.is_adjustment:
            raise forms.ValidationError("沖銷與退款紀錄不可修改。")
        for name in ("expected_amount", "received_amount"):
            if cleaned.get(name) is not None and cleaned[name] < 0:
                self.add_error(name, "收款金額不可為負數；退款請使用退款流程。")
        # 對帳頁不另勾確認：填入實際金額即視為已入帳，訂單收支隨即同步。
        cleaned["confirmed"] = self.was_confirmed or bool(cleaned.get("received_amount"))
        if cleaned["confirmed"] and not self.was_confirmed:
            self.instance.received_on = cleaned["received_on"] = timezone.localdate()
        check_duplicate_receipt(self, cleaned, order=self.instance.order, kind=self.instance.effective_receipt_kind)
        expected = cleaned.get("expected_amount")
        if expected is None:
            expected = self.original_expected_amount
            cleaned["expected_amount"] = expected
        return cleaned

    def save(self, commit=True):
        payment = super().save(commit=False)
        payment.confirmed = self.cleaned_data["confirmed"]
        if payment.expected_amount != self.original_expected_amount:
            payment.expected_amount_overridden = True
        if commit:
            payment.save()
        return payment


DEALER_REWARD_UNIT_OTHER = "__other__"
DEALER_REWARD_UNITS = {
    DealerVehicleRewardItem.RewardType.PHYSICAL: [
        "件",
        "個",
        "組",
        "瓶",
        "罐",
        "盒",
        "條",
        "顆",
        "套",
    ],
    DealerVehicleRewardItem.RewardType.CASH_GIFT: ["元"],
    DealerVehicleRewardItem.RewardType.VOUCHER: ["元", "張", "份"],
    DealerVehicleRewardItem.RewardType.TRAVEL_POINTS: ["點"],
}
DEALER_REWARD_DEFAULT_UNITS = {
    DealerVehicleRewardItem.RewardType.PHYSICAL: "件",
    DealerVehicleRewardItem.RewardType.CASH_GIFT: "元",
    DealerVehicleRewardItem.RewardType.VOUCHER: "元",
    DealerVehicleRewardItem.RewardType.TRAVEL_POINTS: "點",
}
DEALER_REWARD_STANDARD_UNITS = list(
    dict.fromkeys(unit for units in DEALER_REWARD_UNITS.values() for unit in units)
)


class DealerRewardCatalogItemForm(forms.ModelForm):
    class Meta:
        model = DealerRewardCatalogItem
        fields = ["reward_type", "name", "unit", "active", "note"]
        widgets = {
            "name": forms.TextInput(attrs={"placeholder": "例如：全合成機油"}),
            "unit": forms.Select(attrs={"data-reward-unit": ""}),
            "note": forms.TextInput(attrs={"placeholder": "例如：固定採購品牌或供應商"}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["reward_type"].widget.attrs["data-reward-type"] = ""
        unit_field = self.fields["unit"]
        unit_field.required = False
        current_unit = (
            self.data.get(self.add_prefix("unit"), "")
            if self.is_bound
            else self.initial.get("unit", "") or getattr(self.instance, "unit", "")
        )
        choices = [("", "請選擇單位")]
        choices.extend((unit, unit) for unit in DEALER_REWARD_STANDARD_UNITS)
        if (
            current_unit
            and current_unit != DEALER_REWARD_UNIT_OTHER
            and current_unit not in DEALER_REWARD_STANDARD_UNITS
        ):
            choices.append((current_unit, f"目前單位：{current_unit}"))
        choices.append((DEALER_REWARD_UNIT_OTHER, "其他（自行輸入）"))
        unit_field.widget.choices = choices
        unit_field.widget.attrs.update(
            {
                "data-reward-units": json.dumps(
                    DEALER_REWARD_UNITS, ensure_ascii=False
                ),
                "data-reward-default-units": json.dumps(
                    DEALER_REWARD_DEFAULT_UNITS, ensure_ascii=False
                ),
                "data-reward-unit-other-value": (
                    self.data.get(self.add_prefix("unit_other"), "")
                    if self.is_bound
                    else ""
                ),
            }
        )
        for field in self.fields.values():
            field.widget.attrs.setdefault("class", "form-control")
        apply_mobile_keyboard_attrs(self)

    def clean_unit(self):
        reward_type = self.cleaned_data.get("reward_type")
        unit = (self.cleaned_data.get("unit") or "").strip()
        allowed_units = DEALER_REWARD_UNITS.get(reward_type, [])
        if not unit:
            return DEALER_REWARD_DEFAULT_UNITS.get(reward_type, "件")
        if unit == DEALER_REWARD_UNIT_OTHER:
            unit = self.data.get(self.add_prefix("unit_other"), "").strip()
            if not unit:
                raise ValidationError("請輸入其他單位。")
            if len(unit) > 20:
                raise ValidationError("其他單位不可超過 20 個字。")
            if unit in DEALER_REWARD_STANDARD_UNITS and unit not in allowed_units:
                raise ValidationError("請選擇符合獎勵類型的單位。")
            return unit
        if unit in DEALER_REWARD_STANDARD_UNITS and unit not in allowed_units:
            raise ValidationError("請選擇符合獎勵類型的單位。")
        return unit


class DealerRewardCostVersionForm(forms.ModelForm):
    class Meta:
        model = DealerRewardCostVersion
        fields = ["effective_from", "effective_to", "unit_cost", "active", "note"]
        widgets = {
            "effective_from": DateInput(),
            "effective_to": DateInput(),
            "unit_cost": forms.NumberInput(
                attrs={"min": "0", "step": "0.01", "inputmode": "decimal"}
            ),
            "note": forms.TextInput(attrs={"placeholder": "例如：供應商報價單"}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["effective_to"].help_text = "可留白，代表持續有效。"
        for field in self.fields.values():
            if not isinstance(field.widget, forms.CheckboxInput):
                field.widget.attrs.setdefault("class", "form-control")
        apply_mobile_keyboard_attrs(self)

    def clean(self):
        cleaned_data = super().clean()
        self.instance._skip_overlap_validation = True
        return cleaned_data


class BaseDealerRewardCostVersionFormSet(BaseInlineFormSet):
    def clean(self):
        super().clean()
        if any(self.errors):
            return
        active_periods = []
        for form in self.forms:
            if not form.cleaned_data or form.cleaned_data.get("DELETE"):
                continue
            if not form.cleaned_data.get("active"):
                continue
            start = form.cleaned_data.get("effective_from")
            end = form.cleaned_data.get("effective_to")
            if start:
                active_periods.append((start, end))
        active_periods.sort(key=lambda period: period[0])
        for previous, current in zip(active_periods, active_periods[1:]):
            if previous[1] is None or previous[1] >= current[0]:
                raise ValidationError("啟用中的成本版本期間不可重疊。")


DealerRewardCostVersionFormSet = inlineformset_factory(
    DealerRewardCatalogItem,
    DealerRewardCostVersion,
    form=DealerRewardCostVersionForm,
    formset=BaseDealerRewardCostVersionFormSet,
    extra=0,  # T-85：新項目靠 min_num 給第一列；已有版本不再多一列空白
    can_delete=True,
    min_num=1,
    validate_min=True,
)


class DealerRewardCatalogChoiceField(forms.ModelChoiceField):
    def label_from_instance(self, item):
        return f"{item.name} · {item.get_reward_type_display()}／{item.unit}"


class DealerVehicleRewardItemForm(forms.ModelForm):
    catalog_item = DealerRewardCatalogChoiceField(
        label="獎勵品項",
        queryset=DealerRewardCatalogItem.objects.none(),
    )

    class Meta:
        model = DealerVehicleRewardItem
        fields = ["catalog_item", "quantity", "note"]
        widgets = {
            "quantity": forms.NumberInput(
                attrs={"min": "0.01", "step": "0.01", "inputmode": "decimal"}
            ),
            "note": forms.TextInput(attrs={"placeholder": "此車型的選填說明"}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._original_catalog_item_id = self.instance.catalog_item_id
        catalog_items = DealerRewardCatalogItem.objects.filter(active=True)
        if self.instance.catalog_item_id:
            catalog_items = DealerRewardCatalogItem.objects.filter(
                Q(active=True) | Q(pk=self.instance.catalog_item_id)
            )
        self.fields["catalog_item"].queryset = catalog_items.order_by(
            "reward_type", "name", "unit"
        )
        self.fields["catalog_item"].widget.attrs["data-reward-catalog"] = ""
        for field in self.fields.values():
            field.widget.attrs.setdefault("class", "form-control")
        apply_mobile_keyboard_attrs(self)

    def save(self, commit=True):
        item = super().save(commit=False)
        catalog_item = self.cleaned_data["catalog_item"]
        item.reward_type = catalog_item.reward_type
        item.name = catalog_item.name
        item.unit = catalog_item.unit
        effective_on = getattr(self, "reward_effective_on", None) or timezone.localdate()
        if not (
            item.pk
            and self._original_catalog_item_id == catalog_item.pk
            and item.cost_effective_on_snapshot == effective_on
        ):
            cost_version = catalog_item.cost_version_on(effective_on)
            item.unit_cost_snapshot = cost_version.unit_cost if cost_version else None
            item.cost_effective_on_snapshot = effective_on
        if commit:
            item.save()
            self.save_m2m()
        return item


class BaseDealerVehicleRewardItemFormSet(BaseInlineFormSet):
    def clean(self):
        super().clean()
        if any(self.errors):
            return
        seen = set()
        for form in self.forms:
            if not form.cleaned_data or form.cleaned_data.get("DELETE"):
                continue
            key = (
                form.cleaned_data.get("catalog_item"),
            )
            if key in seen:
                raise ValidationError("同一方案不可重複填寫相同獎勵。")
            seen.add(key)

    def save(self, commit=True):
        for form in self.forms:
            form.reward_effective_on = self.instance.effective_from
        saved_items = super().save(commit=commit)
        if commit:
            for form in self.forms:
                if not form.cleaned_data or form.cleaned_data.get("DELETE"):
                    continue
                item = form.instance
                if (
                    item.pk
                    and item.catalog_item_id
                    and item.cost_effective_on_snapshot != self.instance.effective_from
                ):
                    cost_version = item.catalog_item.cost_version_on(
                        self.instance.effective_from
                    )
                    item.unit_cost_snapshot = (
                        cost_version.unit_cost if cost_version else None
                    )
                    item.cost_effective_on_snapshot = self.instance.effective_from
                    item.save(
                        update_fields=[
                            "unit_cost_snapshot",
                            "cost_effective_on_snapshot",
                            "updated_at",
                        ]
                    )
        return saved_items


# ---- 獎勵活動（T-149）：原廠獎勵活動與車行獎勵活動共用條件欄位 ----

class CampaignVehicleModelSelectMultiple(forms.SelectMultiple):
    def create_option(self, name, value, label, selected, index, subindex=None, attrs=None):
        option = super().create_option(name, value, label, selected, index, subindex, attrs)
        if hasattr(value, "instance"):
            model = value.instance
            option["attrs"].update({"data-campaign-brand": (model.brand or "").casefold(),
                                    "data-campaign-energy": model.energy_type})
        return option


class CampaignConditionsFormMixin:
    """品牌（多選）、能源別（多選）、指定年式（多選）與期間；同一條件任一符合、不同條件同時符合，空白不限。"""

    def _setup_conditions(self):
        names = list(self.instance.brands or []) if self.instance.pk else []
        choices = _brand_choices()[1:]
        known = {value.casefold() for value, _label in choices}
        choices.extend((name, name) for name in names if name.casefold() not in known)
        self.fields["brands"].choices = choices
        self.fields["brands"].widget.attrs.update(
            {"data-searchable-select": "1", "data-search-placeholder": "不限品牌；搜尋並複選", "data-campaign-brands": ""}
        )
        self.fields["energy_types"].choices = VehicleModel.EnergyType.choices
        self.fields["energy_types"].widget.attrs["data-campaign-energy-types"] = ""
        selected = list(self.instance.vehicle_models.values_list("pk", flat=True)) if self.instance.pk else []
        self.fields["vehicle_models"].queryset = VehicleModel.objects.filter(
            Q(active=True) | Q(pk__in=selected)
        ).order_by("brand", "name", "-model_year", "model_code")
        self.fields["vehicle_models"].widget.attrs.update(
            {"data-searchable-select": "1", "data-search-placeholder": "不限年式；搜尋並複選",
             "data-search-empty-message": "沒有符合條件的年式", "data-campaign-models": ""}
        )
        self.fields["effective_to"].help_text = "可留白，代表持續有效。"

    def _finish_widgets(self):
        for field in self.fields.values():
            if not isinstance(field.widget, (forms.CheckboxInput, forms.RadioSelect, forms.CheckboxSelectMultiple)):
                field.widget.attrs.setdefault("class", "form-control")
        apply_mobile_keyboard_attrs(self)

    def clean_conditions(self, data):
        from .services.campaign_conditions import has_vehicle_condition, matching_models

        brands = data.get("brands") or []
        energy_types = data.get("energy_types") or []
        model_ids = [model.pk for model in data.get("vehicle_models") or []]
        if not has_vehicle_condition(brands, energy_types, model_ids):
            raise ValidationError("請至少選擇一個品牌、能源別或指定年式，避免活動套用到全部車輛。")
        matched = list(matching_models(brands, energy_types, model_ids).values_list("pk", flat=True))
        if not matched:
            raise ValidationError("品牌、能源別與指定年式沒有交集，沒有任何年式符合，請調整條件。")
        self.matched_model_ids = set(matched)
        return self.matched_model_ids


class IncentiveCampaignForm(CampaignConditionsFormMixin, forms.ModelForm):
    """原廠獎勵活動（T-161）：金額改為項目列（另一個 formset），通路以活動為單位、預設全勾，可指定車行。"""

    DEALER_ALL = "all"
    DEALER_SELECTED = "selected"

    brands = forms.MultipleChoiceField(label="品牌", required=False, widget=forms.SelectMultiple)
    energy_types = forms.MultipleChoiceField(label="能源別", required=False, widget=forms.CheckboxSelectMultiple)
    source_types = forms.MultipleChoiceField(
        label="適用通路", required=False, choices=CAMPAIGN_SOURCE_TYPES, widget=forms.CheckboxSelectMultiple,
        help_text="活動的所有項目只套用到勾選的通路；三個全勾＝全部通路，都不勾＝暫停這個活動。",
    )
    dealer_mode = forms.ChoiceField(
        label="適用車行", choices=((DEALER_ALL, "全部車行"), (DEALER_SELECTED, "指定車行")),
        initial=DEALER_ALL, widget=forms.RadioSelect,
        help_text="比對收款車行：車行訂單，以及有指定歸屬車行的本店訂單；網路平台訂單不看這個條件。",
    )

    class Meta:
        model = IncentiveCampaign
        fields = [
            "name", "kind", "source_types", "dealers", "brands", "energy_types", "vehicle_models",
            "announced_on", "effective_from", "effective_to", "note", "active",
        ]
        widgets = {
            "kind": forms.RadioSelect,
            "dealers": DealerRegionSelectMultiple(),
            "vehicle_models": CampaignVehicleModelSelectMultiple(),
            "announced_on": DateInput(),
            "effective_from": DateInput(),
            "effective_to": DateInput(),
            "note": forms.Textarea(attrs={"rows": 2}),
            "name": forms.TextInput(attrs={"placeholder": "例如：11 月特簽"}),
        }
        help_texts = {
            "kind": "常態：每個項目只取開始日最新的一筆常態；加碼：累加在常態之上，須填結束日。",
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._setup_conditions()
        selected = list(self.instance.dealers.values_list("pk", flat=True)) if self.instance.pk else []
        self.fields["dealers"].queryset = SalesSource.objects.filter(
            Q(active=True) | Q(pk__in=selected), source_type=SalesSource.SourceType.DEALER,
        ).order_by("name")
        self.fields["dealers"].required = False
        self.fields["dealers"].label = "指定車行"
        self.fields["dealers"].widget.attrs.update(
            {"data-searchable-select": "1", "data-search-placeholder": "搜尋並複選車行", "data-campaign-dealers": ""}
        )
        self.fields["source_types"].widget.attrs["data-campaign-sources"] = ""
        self.fields["dealer_mode"].widget.attrs["data-campaign-dealer-mode"] = ""
        if self.instance.pk:
            self.initial["source_types"] = list(self.instance.source_types or [])
            self.initial["dealer_mode"] = self.DEALER_SELECTED if selected else self.DEALER_ALL
        else:
            self.initial.setdefault("source_types", list(ALL_CAMPAIGN_SOURCE_TYPES))
        self._finish_widgets()

    def clean(self):
        data = super().clean()
        if data.get("dealer_mode") == self.DEALER_SELECTED:
            if not data.get("dealers"):
                self.add_error("dealers", "選了「指定車行」，請至少選一家車行。")
        else:
            data["dealers"] = SalesSource.objects.none()
        try:
            self.clean_conditions(data)
        except ValidationError as exc:
            self.add_error(None, exc)
        return data

    def regular_conflicts(self, items):
        """同一天開始、涵蓋相同年式、通路與車行有交集，且有填同一個項目的常態不能並存（無法判斷取哪一筆）。"""
        data = self.cleaned_data
        start = data.get("effective_from")
        if data.get("kind") != IncentiveCampaign.Kind.REGULAR or not data.get("active") or not start:
            return []
        from .services.campaign_conditions import vehicle_matches

        sources = set(data.get("source_types") or [])
        dealers = {dealer.pk for dealer in data.get("dealers") or []}
        models = list(VehicleModel.objects.filter(pk__in=getattr(self, "matched_model_ids", set())))
        others = (IncentiveCampaign.objects.filter(kind=IncentiveCampaign.Kind.REGULAR, active=True, effective_from=start)
                  .exclude(pk=self.instance.pk).prefetch_related("vehicle_models", "items", "dealers"))
        conflicts = []
        for other in others:
            other_dealers = {dealer.pk for dealer in other.dealers.all()}
            if (set(other.item_amounts()) & set(items) and set(other.source_types or []) & sources
                    and (not dealers or not other_dealers or dealers & other_dealers)
                    and any(vehicle_matches(other, model) for model in models)):
                conflicts.append(other.name)
        return conflicts


class IncentiveCampaignItemForm(forms.ModelForm):
    class Meta:
        model = IncentiveCampaignItem
        fields = ["item", "amount"]
        widgets = {"amount": forms.NumberInput(attrs={"min": "0", "step": "1", "inputmode": "numeric"})}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["item"].choices = [("", "請選擇項目"), *INCENTIVE_ITEM_CHOICES]
        self.fields["item"].label = "項目"
        for field in self.fields.values():
            field.widget.attrs.setdefault("class", "form-control")
        apply_mobile_keyboard_attrs(self)


class BaseIncentiveCampaignItemFormSet(BaseInlineFormSet):
    def validate_unique(self):
        # 重複項目由 clean() 用白話訊息提示；資料庫仍有唯一限制把關。
        return

    def clean(self):
        super().clean()
        if any(self.errors):
            return
        seen = set()
        for form in self.forms:
            if not form.cleaned_data or form.cleaned_data.get("DELETE"):
                continue
            item = form.cleaned_data.get("item")
            if item in seen:
                raise ValidationError("同一個項目只能有一列，請合併金額。")
            seen.add(item)
        if not seen:
            raise ValidationError("請至少新增一個項目。")

    def items(self):
        return {form.cleaned_data["item"]: form.cleaned_data["amount"] for form in self.forms
                if form.cleaned_data and not form.cleaned_data.get("DELETE")}


IncentiveCampaignItemFormSet = inlineformset_factory(
    IncentiveCampaign,
    IncentiveCampaignItem,
    form=IncentiveCampaignItemForm,
    formset=BaseIncentiveCampaignItemFormSet,
    extra=0,
    can_delete=True,
    min_num=1,
    validate_min=False,  # 至少一列由 clean() 以白話訊息檢查
)


class DealerRewardCampaignForm(CampaignConditionsFormMixin, forms.ModelForm):
    brands = forms.MultipleChoiceField(label="品牌", required=False, widget=forms.SelectMultiple)
    energy_types = forms.MultipleChoiceField(label="能源別", required=False, widget=forms.CheckboxSelectMultiple)

    class Meta:
        model = DealerRewardCampaign
        fields = ["name", "dealers", "brands", "energy_types", "vehicle_models", "effective_from", "effective_to",
                  "note", "active"]
        widgets = {
            "vehicle_models": CampaignVehicleModelSelectMultiple(),
            "dealers": DealerRegionSelectMultiple(),
            "effective_from": DateInput(),
            "effective_to": DateInput(),
            "note": forms.Textarea(attrs={"rows": 2}),
            "name": forms.TextInput(attrs={"placeholder": "例如：11 月 SUZUKI 油車送機油"}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._setup_conditions()
        selected = list(self.instance.dealers.values_list("pk", flat=True)) if self.instance.pk else []
        self.fields["dealers"].queryset = SalesSource.objects.filter(
            Q(active=True) | Q(pk__in=selected), source_type=SalesSource.SourceType.DEALER,
        ).order_by("name")
        self.fields["dealers"].widget.attrs.update(
            {"data-searchable-select": "1", "data-search-placeholder": "全部車行；搜尋並複選指定車行"}
        )
        self._finish_widgets()

    def clean(self):
        data = super().clean()
        try:
            self.clean_conditions(data)
        except ValidationError as exc:
            self.add_error(None, exc)
        return data


class DealerRewardCampaignItemForm(DealerVehicleRewardItemForm):
    class Meta(DealerVehicleRewardItemForm.Meta):
        model = DealerRewardCampaignItem
        widgets = {
            **DealerVehicleRewardItemForm.Meta.widgets,
            "note": forms.TextInput(attrs={"placeholder": "選填說明"}),
        }


DealerRewardCampaignItemFormSet = inlineformset_factory(
    DealerRewardCampaign,
    DealerRewardCampaignItem,
    form=DealerRewardCampaignItemForm,
    formset=BaseDealerVehicleRewardItemFormSet,
    extra=0,
    can_delete=True,
    min_num=1,
    validate_min=True,
)


class DealerRewardQuickCatalogForm(DealerRewardCatalogItemForm):
    """車行獎勵活動表單內直接新增品項（T-149）：類型、名稱、單位，可選填單位成本。"""

    unit_cost = forms.DecimalField(label="單位成本（選填）", required=False, min_value=0, decimal_places=0)

    class Meta(DealerRewardCatalogItemForm.Meta):
        fields = ["reward_type", "name", "unit"]


class BasePaymentRecordFormSet(forms.BaseInlineFormSet):
    def get_form_kwargs(self, index):
        # 新增列（含空白範本列）也要知道訂單來源，車行單的款項分類才會顯示「車行收款」（T-125）。
        return {**super().get_form_kwargs(index), "parent_order": self.instance}

    def get_queryset(self):
        # 沖銷／退款為帳本調整紀錄，另以唯讀清單呈現，不進入可編輯明細。
        # 與 BaseModelFormSet 一樣只建一次：每次重新 filter 會讓每一列、管理表單都重查一次（T-281）。
        if not hasattr(self, "_receipt_queryset"):
            self._receipt_queryset = super().get_queryset().filter(entry_type=PaymentRecord.EntryType.RECEIPT)
        return self._receipt_queryset

    def clean(self):
        super().clean()
        # 收款明細可直接刪除，含已確認與系統列（使用者 2026-10-21 T-47）。標記刪除的列不跑單列驗證，
        # 在此只攔下已被沖銷的舊收款（帳本要保留沖銷關係）。
        if any(form.instance.pk and self._should_delete_form(form) and form.instance.reversal_entries.exists() for form in self.forms):
            raise forms.ValidationError("這筆收款已沖銷，不能刪除。")
        seen = {}
        for form in self.forms:
            data = getattr(form, "cleaned_data", None) or {}
            if data.get("DELETE") or not data.get("confirmed") or (form.instance.pk and form.instance.confirmed):
                continue
            if not data.get("received_amount") or not data.get("received_on"):
                continue
            key = (data.get("receipt_kind"), data["received_amount"], data["received_on"])
            if key in seen and not (data.get("duplicate_confirmed") or seen[key].cleaned_data.get("duplicate_confirmed")):
                raise forms.ValidationError(
                    f"本次新增了兩筆同日同額（{data['received_amount']:,.0f} 元）的收款；"
                    "如確實是兩筆款項，請在其中一筆勾選「確認非重複收款」。"
                )
            seen[key] = form


PaymentRecordFormSet = inlineformset_factory(
    SalesOrder,
    PaymentRecord,
    form=PaymentRecordForm,
    formset=BasePaymentRecordFormSet,
    extra=0,
    can_delete=True,
)


class QuickInventoryEntryForm(forms.Form):
    vehicle_model = forms.ModelChoiceField(
        label="車型",
        queryset=VehicleModel.objects.none(),
        empty_label="請選擇車型",
    )
    color = forms.ModelChoiceField(
        label="車色",
        queryset=VehicleColor.objects.none(),
        empty_label="請先選擇車型",
    )
    identifier = forms.CharField(
        label="引擎／車身號碼",
        max_length=80,
        widget=forms.TextInput(attrs={"autocomplete": "off", "autocapitalize": "characters"}),
    )
    received_on = forms.DateField(
        label="進車日期",
        initial=timezone.localdate,
        widget=DateInput(),
    )
    # 跟舊車出廠年月一樣直接打 6 碼 YYYYMM（例 202611），存回庫存的 YYYY/MM（使用者 2026-11-09 T-138）。
    manufactured_year_month = YearMonthTextField(label="出廠年月", required=False)
    condition_note = forms.CharField(
        label="車況說明",
        required=False,
        widget=forms.Textarea(attrs={"rows": 2, "placeholder": "選填"}),
    )
    acquisition_type = forms.ChoiceField(
        label="車輛來源",
        choices=VehicleInventory.AcquisitionType.choices,
        initial=VehicleInventory.AcquisitionType.COMPANY,
        # 未送出（舊頁面）時視為公司進車。
        required=False,
        widget=forms.Select(attrs={"data-acquisition-type": "1"}),
    )
    transfer_source_name = forms.CharField(
        label="調車來源",
        max_length=120,
        required=False,
        widget=forms.TextInput(
            attrs={
                "list": "transfer-source-options",
                "autocomplete": "off",
                "placeholder": "跟哪一家車行調車",
                "data-transfer-source": "1",
            }
        ),
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["vehicle_model"].queryset = VehicleModel.objects.filter(
            active=True
        ).order_by("brand", "name")
        model_id = self.data.get(f"{self.prefix}-vehicle_model") if self.is_bound else None
        if model_id and str(model_id).isdigit():
            self.fields["color"].queryset = VehicleColor.objects.filter(
                active=True,
                vehicle_model_id=model_id,
            ).select_related("vehicle_model").order_by("name")
            self.fields["color"].empty_label = "請選擇車色"
        # 車型清單很長：打字篩選品牌、車型、原廠型號、年份（使用者 2026-11-03）。
        self.fields["vehicle_model"].widget.attrs.update(
            {"data-searchable-select": "1", "data-search-placeholder": "輸入品牌、車型或原廠型號"}
        )
        self.fields["color"].widget.attrs.update(
            {"data-searchable-select": "1", "data-search-placeholder": "請先選擇車型"}
        )
        # 驗證失敗重畫時與前端載入的一樣只顯示車色名稱，不重複整串車型。
        self.fields["color"].label_from_instance = lambda color: color.label
        for field in self.fields.values():
            field.widget.attrs.setdefault("class", "form-control")
        apply_mobile_keyboard_attrs(self)

    def clean_identifier(self):
        return self.cleaned_data["identifier"].strip().upper()

    def has_changed(self):
        changed = set(self.changed_data)
        # 只改進車日期或來源的空白列不算一台車。
        changed -= {"received_on", "acquisition_type", "transfer_source_name"}
        return bool(changed)

    def clean(self):
        cleaned = super().clean()
        model = cleaned.get("vehicle_model")
        color = cleaned.get("color")
        if model and color and color.vehicle_model_id != model.pk:
            self.add_error("color", "此車色不屬於選定車型。")
        cleaned["acquisition_type"] = (
            cleaned.get("acquisition_type") or VehicleInventory.AcquisitionType.COMPANY
        )
        source = (cleaned.get("transfer_source_name") or "").strip()
        if cleaned["acquisition_type"] == VehicleInventory.AcquisitionType.DEALER_TRANSFER:
            if not source:
                self.add_error("transfer_source_name", "車行調車請填寫跟哪一家車行調車。")
        else:
            source = ""
        cleaned["transfer_source_name"] = source
        return cleaned


class BaseQuickInventoryEntryFormSet(BaseFormSet):
    def clean(self):
        super().clean()
        identifiers = {}
        active_forms = []
        for index, form in enumerate(self.forms, start=1):
            if not hasattr(form, "cleaned_data") or form.cleaned_data.get("DELETE"):
                continue
            if not form.has_changed():
                continue
            identifier = form.cleaned_data.get("identifier")
            if not identifier:
                continue
            normalized_identifier = normalize_vehicle_identifier(identifier)
            active_forms.append((form, normalized_identifier))
            if normalized_identifier in identifiers:
                form.add_error(
                    "identifier",
                    f"與第 {identifiers[normalized_identifier]} 列重複（空格與連字號不影響比對）。",
                )
            else:
                identifiers[normalized_identifier] = index
        if not active_forms:
            raise forms.ValidationError("請至少填寫一台車輛。")
        existing_identifiers = {}
        for vehicle in VehicleInventory.objects.filter(
            Q(normalized_engine_number__in=identifiers)
            | Q(normalized_frame_number__in=identifiers)
        ).select_related("vehicle_model", "color"):
            for value in (vehicle.normalized_engine_number, vehicle.normalized_frame_number):
                if value:
                    existing_identifiers[value] = vehicle
        for form, identifier in active_forms:
            if identifier in existing_identifiers:
                form.add_error("identifier", existing_vehicle_message(existing_identifiers[identifier]))


QuickInventoryEntryFormSet = formset_factory(
    QuickInventoryEntryForm,
    formset=BaseQuickInventoryEntryFormSet,
    extra=5,
    can_delete=True,
    max_num=100,
    validate_max=True,
)


QUICK_ACCESSORY_AMOUNT_ERRORS = {
    "invalid": "請輸入整數，例如 1200。",
    "max_decimal_places": "請輸入整數，例如 1200。",
    "max_digits": "金額太大，請確認位數。",
    "max_whole_digits": "金額太大，請確認位數。",
    "min_value": "金額不可小於零。",
}


def quick_accessory_name_key(name):
    """快速新增配件的重名比對（T-437）：全形半形視為相同（NFKC）、合併多餘空白、不分大小寫。"""
    import unicodedata
    return " ".join(unicodedata.normalize("NFKC", name or "").split()).casefold()


def _quick_accessory_amount(label, **kwargs):
    return forms.DecimalField(
        label=label,
        max_digits=12,
        decimal_places=0,
        min_value=0,
        error_messages=QUICK_ACCESSORY_AMOUNT_ERRORS,
        # 文字框＋數字鍵盤：打錯（例「一千二」）時原樣保留，錯誤寫在欄位下面。
        widget=forms.TextInput(attrs={"inputmode": "numeric", "autocomplete": "off"}),
        **kwargs,
    )


class QuickAccessoryEntryForm(forms.Form):
    """快速新增配件的一列（T-437）：規則同單筆新增（名稱必填、最多 160 字，金額是整數且不小於零）；
    種類固定一般配件、啟用中，類別單選（可選未分類），工資預設 0。"""

    name = forms.CharField(
        label="配件名稱",
        max_length=160,
        widget=forms.TextInput(attrs={"autocomplete": "off", "placeholder": "例如 SUI 前土除"}),
    )
    category = forms.ModelChoiceField(
        label="類別",
        queryset=AccessoryCategory.objects.none(),
        required=False,
        empty_label="未分類",
        widget=forms.Select(attrs={"data-row-category": "1"}),
    )
    sale_price = _quick_accessory_amount("售價")
    labor_fee = _quick_accessory_amount("工資", initial=0)
    cost = _quick_accessory_amount("參考成本（選填）", required=False)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["category"].queryset = AccessoryCategory.objects.filter(active=True).order_by("sort_order", "name")
        self.fields["cost"].widget.attrs["placeholder"] = "未維護"
        for field in self.fields.values():
            field.widget.attrs.setdefault("class", "form-control")
        apply_mobile_keyboard_attrs(self)

    def clean_name(self):
        return " ".join(self.cleaned_data["name"].split())

    def has_changed(self):
        # 只沿用了類別、工資還是預設 0 的列，算空白列。
        return bool(set(self.changed_data) - {"category", "labor_fee"})


class BaseQuickAccessoryEntryFormSet(BaseFormSet):
    default_error_messages = {
        **BaseFormSet.default_error_messages,
        "too_many_forms": "一次最多 %(num)d 列，請分批建立。",
    }

    def row_numbers(self):
        """畫面上的第幾列：刪除的列已藏起來，不算。"""
        numbers, visible = {}, 0
        for form in self.forms:
            if self._should_delete_form(form):
                continue
            visible += 1
            numbers[form.prefix] = visible
        return numbers

    def entries(self):
        return [
            form for form in self.forms
            if getattr(form, "cleaned_data", None) and not self._should_delete_form(form) and form.has_changed()
        ]

    def error_rows(self):
        numbers = self.row_numbers()
        return [numbers[form.prefix] for form in self.forms if form.prefix in numbers and form.errors]

    def clean(self):
        super().clean()
        numbers = self.row_numbers()
        names, active_forms = {}, []
        for form in self.forms:
            if self._should_delete_form(form) or not form.has_changed():
                continue
            name = getattr(form, "cleaned_data", {}).get("name")
            if not name:
                continue
            key = quick_accessory_name_key(name)
            active_forms.append((form, key))
            if key in names:
                form.add_error("name", f"與第 {names[key]} 列重複（空白、大小寫、全形半形不影響比對）。")
            else:
                names[key] = numbers[form.prefix]
        if not active_forms and not any(
            form.errors for form in self.forms if not self._should_delete_form(form) and form.has_changed()
        ):
            raise forms.ValidationError("請至少填寫一項配件。")
        if not names:
            return
        existing = {}
        for product in AccessoryProduct.objects.prefetch_related("categories").order_by("pk"):
            existing.setdefault(quick_accessory_name_key(product.name), product)
        for form, key in active_forms:
            product = existing.get(key)
            if product is not None:
                form.add_error("name", existing_accessory_message(product))


def existing_accessory_message(product):
    categories = "、".join(category.name for category in sorted(product.categories.all(), key=lambda c: (c.sort_order, c.name))) or "未分類"
    price = f"配件金 ${product.credit_amount:,.0f}" if product.is_credit else f"售價 ${product.sale_price:,.0f}"
    status = "啟用中" if product.active else "已停用"
    return f"已有同名配件「{product.name}」（{categories}・{price}・{status}），請改名或刪除此列。"


QuickAccessoryEntryFormSet = formset_factory(
    QuickAccessoryEntryForm,
    formset=BaseQuickAccessoryEntryFormSet,
    extra=5,
    can_delete=True,
    max_num=100,
    validate_max=True,
)


class SignedContractForm(forms.ModelForm):
    class Meta:
        model = SalesOrder
        fields = ["signed_contract"]
        widgets = {
            "signed_contract": forms.ClearableFileInput(
                attrs={"accept": "image/*,application/pdf", "capture": "environment"}
            )
        }

    def clean_signed_contract(self):
        return validate_document_upload(self.cleaned_data.get("signed_contract"))


class PrivacyConsentForm(forms.ModelForm):
    class Meta:
        model = SalesOrder
        fields = ["privacy_consent"]
        widgets = {
            "privacy_consent": forms.ClearableFileInput(
                attrs={"accept": "image/*,application/pdf", "capture": "environment"}
            )
        }

    def clean_privacy_consent(self):
        return validate_document_upload(self.cleaned_data.get("privacy_consent"))


class TaxConsentForm(forms.ModelForm):
    """欣鈴退稅同意書紙本上傳（T-174），比照個資同意書。"""

    class Meta:
        model = SalesOrder
        fields = ["tax_consent"]
        widgets = {
            "tax_consent": forms.ClearableFileInput(
                attrs={"accept": "image/*,application/pdf", "capture": "environment"}
            )
        }

    def clean_tax_consent(self):
        return validate_document_upload(self.cleaned_data.get("tax_consent"))


def allocation_queue(order):
    """同車型車色的待配車訂單，依接單時間（未接單者依建立時間）先來先配。"""
    from django.db.models.functions import Coalesce

    pending = SalesOrder.objects.filter(
        status=SalesOrder.Status.ALLOCATION_PENDING, vehicle_model_id=order.vehicle_model_id, color_id=order.color_id,
    )
    if order.transaction_type == SalesOrder.TransactionType.REGISTERED:
        pending = pending.filter(transaction_type=SalesOrder.TransactionType.REGISTERED)
    else:
        pending = pending.exclude(transaction_type=SalesOrder.TransactionType.REGISTERED)
    return list(pending.annotate(queue_at=Coalesce("accepted_at", "created_at")).order_by("queue_at", "pk").values_list("pk", flat=True))


class AllocationVehicleSelect(forms.Select):
    def create_option(self, name, value, label, selected, index, subindex=None, attrs=None):
        option = super().create_option(name, value, label, selected, index, subindex, attrs)
        vehicle = getattr(value, "instance", None)
        if vehicle is not None and getattr(vehicle, "effective_allocation_priority", False):
            option["attrs"]["data-allocation-priority"] = "true"
        return option


class AllocationVehicleChoiceField(forms.ModelChoiceField):
    widget = AllocationVehicleSelect

    def label_from_instance(self, vehicle):
        # 下拉同時列出車種名稱與車色，選車時不必另外對照（使用者 2026-10-12）。
        parts = [vehicle.vehicle_model.name, vehicle.color.label, vehicle.identifier,
                 f"出廠 {vehicle.manufactured_year_month or '未填寫'}"]
        if vehicle.registered_plate_number:
            parts.append(f"車牌 {vehicle.registered_plate_number}")
        parts.append(vehicle.actual_location_label)
        if getattr(vehicle, "effective_allocation_priority", False):
            parts.insert(0, "★ 優先配車")
        return "｜".join(parts)


class AllocationForm(forms.Form):
    vehicle = AllocationVehicleChoiceField(
        label="實體車輛", queryset=VehicleInventory.objects.none()
    )
    CHECK_QUEUE = True
    PRESELECT = True

    def __init__(self, order, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.order = order
        queryset = VehicleInventory.objects.filter(
            vehicle_model=order.vehicle_model,
            color=order.color,
            status=VehicleInventory.Status.AVAILABLE,
        )
        if order.transaction_type != SalesOrder.TransactionType.REGISTERED:
            # 已領牌車不是新車，只列給領牌車交易。
            queryset = queryset.filter(registered_plate_number="")
        # 優先配車排最前；同級再依出廠年月先進先出（未填排最後），最後看進車日期。
        from django.db.models import Case, IntegerField, Value, When
        self.fields["vehicle"].queryset = annotate_allocation_priority(
            queryset.select_related("location_store", "current_dealer", "vehicle_model", "color")
        ).annotate(
            missing_manufactured=Case(
                When(manufactured_year_month="", then=Value(1)),
                default=Value(0),
                output_field=IntegerField(),
            )
        ).order_by(
            "-effective_allocation_priority", "missing_manufactured",
            "manufactured_year_month", "received_on", "pk",
        )
        self.priority_vehicle_count = self.fields["vehicle"].queryset.filter(
            effective_allocation_priority=True
        ).count()
        self.priority_cutoff = allocation_priority_cutoff()
        self.priority_age_months = allocation_priority_age_months()
        self.fields["vehicle"].widget.attrs["class"] = "form-control"
        queue = allocation_queue(order) if self.CHECK_QUEUE else []
        self.queue_size = len(queue)
        self.queue_position = queue.index(order.pk) + 1 if order.pk in queue else None
        # 預選排第一的建議車輛（優先配車、最早出廠），多數情況直接按確認即可（使用者 2026-10-14）。
        self.suggested_vehicle = None
        if self.PRESELECT and not self.is_bound:
            self.suggested_vehicle = self.fields["vehicle"].queryset.first()
            if self.suggested_vehicle:
                self.initial["vehicle"] = self.suggested_vehicle.pk

    def clean(self):
        cleaned = super().clean()
        vehicle = cleaned.get("vehicle")
        if vehicle is None:
            return cleaned
        reasons = []
        if self.CHECK_QUEUE and self.queue_position and self.queue_position > 1:
            reasons.append(f"本單排第 {self.queue_position} 位")
        candidates = self.fields["vehicle"].queryset
        is_priority = vehicle.effective_allocation_priority
        # 先進先出只比較同一級（優先／一般）；跳過優先配車改為提醒，不強制填原因。
        first = candidates.filter(effective_allocation_priority=is_priority).exclude(manufactured_year_month="").first()
        if first and first.pk != vehicle.pk and first.manufactured_year_month < (vehicle.manufactured_year_month or "9999"):
            reasons.append(f"尚有較早出廠的車輛 {first.identifier}")
        advisories = []
        if not is_priority:
            priority_first = candidates.filter(effective_allocation_priority=True).first()
            if priority_first:
                advisories.append(f"尚有優先配車車輛 {priority_first.identifier}")
        # 未依順序配車不再要求填原因（使用者 2026-10-21 T-39），系統偵測到的情形照舊記入配車事件。
        cleaned["skip_notes"] = reasons + advisories
        return cleaned


class ReallocationForm(AllocationForm):
    # 改配是刻意換車：不檢查排隊、不預選；備註選填（使用者 2026-10-21 T-39）。
    CHECK_QUEUE = False
    PRESELECT = False

    reason = forms.CharField(
        label=NOTE_LABEL,
        max_length=250,
        required=False,
        help_text=NOTE_HELP,
        widget=forms.Textarea(attrs={"rows": 2, "class": "form-control"}),
    )


class RegistrationStageForm(forms.ModelForm):
    class Meta:
        model = SalesOrder
        # 領牌縣市已不需要（使用者 2026-10-15）；資料庫欄位保留給歷史訂單與報表。
        fields = ["registration_date", "final_plate_number"]
        widgets = {"registration_date": DateInput()}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._previous_calculated_balance = self.instance.calculated_balance
        self._previous_actual_balance = self.instance.actual_balance
        self.previous_registration_date = self.instance.registration_date
        self.previous_plate_number = self.instance.final_plate_number
        # 確認前日期與車牌可以分別事先填（使用者 2026-11-14 T-172 A′）；按「確認完成」時才要求兩者都有。
        # 確認後任何人仍可修改，但不能清空（T-147，2026-11-14 第 2 題選 (2)）。
        confirmed = bool(self.instance.registration_completed_at)
        self.fields["registration_date"].required = confirmed
        self.fields["final_plate_number"].required = confirmed
        # 已結算台數獎金的訂單維持訂單驗證原本的阻擋（台數獎金流程另由 T-148 重新設計）。
        self.fields["final_plate_number"].widget.attrs.update(
            {
                "class": "form-control",
                "autocapitalize": "characters",
                "autocomplete": "off",
                "spellcheck": "false",
                "placeholder": "例如 ABC-1234",
            }
        )
        self.fields["registration_date"].widget.attrs["class"] = "form-control"
        # 領牌日不預設今天，請填實際領牌日；規費（公路養管、牌照稅）依這一天計算（使用者 2026-11-07 T-127 p6 選 B，
        # 取代 2026-10-14「預設今天」：預設值會在補登舊單時把今天當領牌日，規費算錯又隨領牌完成鎖定）。
        self.fields["registration_date"].help_text = (
            "實際領牌日；規費依這一天計算。" if confirmed
            else "可先填預計日；按「確認完成」後才算實際領牌日，規費依這一天試算。"
        )

    def clean_final_plate_number(self):
        return self.cleaned_data["final_plate_number"].strip().upper()

    def _update_errors(self, errors):
        # 訂單驗證掛在本表單沒有的欄位（例如已結算台數獎金擋下改領牌日的 commission_recipient）時改成一般錯誤，
        # 照樣擋下並顯示原因，而不是丟出 ValueError（T-147 開放修改後才會遇到）。
        if hasattr(errors, "error_dict"):
            remapped = {}
            for field, messages in errors.error_dict.items():
                remapped.setdefault(field if field in self.fields else NON_FIELD_ERRORS, []).extend(messages)
            errors = ValidationError(remapped)
        super()._update_errors(errors)

    def clean(self):
        cleaned = super().clean()
        registration_date = cleaned.get("registration_date")
        model = self.instance.vehicle_model
        if registration_date:
            self.instance.compulsory_insurance_period = registration_period_for(
                model, registration_date, self.instance.compulsory_insurance_period
            )
        has_rate_basis = has_registration_rate_basis(
            model, registration_date, self.instance.compulsory_insurance_period
        )
        if registration_date and has_rate_basis:
            try:
                self._registration_result = calculate_vehicle_registration_fee(
                    model,
                    registration_date,
                    self.instance.compulsory_insurance_period,
                )
            except ManualRegistrationFeeRequired:
                self._manual_registration_fee = True
            except UnsupportedRegistrationFee as exc:
                self.add_error("registration_date", str(exc))
        return cleaned

    def save(self, commit=True):
        order = super().save(commit=False)
        if order.registration_manual:
            # 人工核定明細不能被領牌作業的重新試算覆寫。
            if order.registration_date and hasattr(self, "_registration_result"):
                result = self._registration_result
                order.registration_rate_class = result.rate_class
                order.registration_calculated_total = result.fixed_and_variable_total
        elif order.registration_date and hasattr(self, "_registration_result"):
            result = self._registration_result
            order.registration_rate_class = result.rate_class
            order.registration_plate_fee = result.plate_fee
            order.registration_license_fee = result.license_fee
            order.registration_inspection_fee = result.inspection_fee
            order.road_maintenance_fee = result.road_maintenance_fee
            order.license_tax_fee = result.license_tax_fee
            order.compulsory_insurance_fee = result.compulsory_insurance_fee
            # 試算合計不含選號與動保設定；只有照系統試算（牌險費留空）的訂單依領牌日重算牌險費，
            # 填 0（不向客人收）與自填金額都不覆蓋（使用者 2026-10-19）。
            calculated_total = result.fixed_and_variable_total
            order.registration_calculated_total = calculated_total
            if order.plate_insurance_auto:
                # 送強制險（T-309）：依領牌日重算後一樣扣掉強制險。
                from sales.services.compulsory_gift import auto_plate_insurance_fee
                order.plate_insurance_fee = auto_plate_insurance_fee(order, calculated_total)
            recalculated_balance = order.calculate_balance()
            if (
                self._previous_actual_balance == self._previous_calculated_balance
                or not order.balance_adjustment_reason
            ):
                order.actual_balance = recalculated_balance
        elif order.registration_date and getattr(
            self, "_manual_registration_fee", False
        ):
            order.registration_rate_class = "MANUAL"
            order.registration_plate_fee = 0
            order.registration_license_fee = 0
            order.registration_inspection_fee = 0
            order.road_maintenance_fee = 0
            order.license_tax_fee = 0
            order.compulsory_insurance_fee = 0
            order.registration_calculated_total = 0
        if commit:
            order.save()
        return order


class RegistrationInvoiceForm(forms.ModelForm):
    """領牌步驟「領牌資料與文件」的發票號碼與發票日期（T-388，使用者 2026-12-02 選 A：沿用既有欄位）。

    讀寫營運資料既有的 `balance_invoice_number`、`invoice_date`；畫面標籤叫「發票號碼」，
    資料庫欄位、verbose_name 與匯出欄名不變。和領牌日、車牌同一個表單自動儲存（`registration_save`），
    權限相同。只處理這次有送出的欄位：只送領牌日與車牌的請求不會清掉已有的發票資料。
    """

    class Meta:
        model = OrderOperationsProfile
        fields = ["balance_invoice_number", "invoice_date"]
        labels = {"balance_invoice_number": "發票號碼", "invoice_date": "發票日期"}
        widgets = {"invoice_date": DateInput()}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.previous = {name: getattr(self.instance, name) for name in self._meta.fields}
        if self.is_bound:
            for name in list(self.fields):
                if self.add_prefix(name) not in self.data:
                    self.fields.pop(name)
        if "balance_invoice_number" in self.fields:
            self.fields["balance_invoice_number"].widget.attrs.update(
                {"class": "form-control", "autocomplete": "off", "spellcheck": "false", "placeholder": "例如 AB12345678"}
            )
        if "invoice_date" in self.fields:
            self.fields["invoice_date"].widget.attrs["class"] = "form-control"

    def changed_values(self):
        """這次實際改變的欄位：{欄位: (改前, 改後)}；表單須已驗證。"""
        return {
            name: (self.previous[name], self.cleaned_data[name])
            for name in self.fields
            if (self.cleaned_data[name] or None) != (self.previous[name] or None)
        }


class DeliveryCompletionForm(forms.Form):
    VEHICLE_CONDITION_NORMAL = "正常"
    VEHICLE_CONDITION_DAMAGED = "發現刮傷或損壞"
    VEHICLE_CONDITION_OTHER = "其他狀況"
    VEHICLE_CONDITION_CHOICES = (
        (VEHICLE_CONDITION_NORMAL, "正常"),
        (VEHICLE_CONDITION_DAMAGED, "發現刮傷或損壞"),
        (VEHICLE_CONDITION_OTHER, "其他狀況"),
    )

    delivery_method = forms.ChoiceField(
        label="交付方式", choices=SalesOrder.DeliveryMethod.choices
    )
    delivery_destination = forms.CharField(
        label="送達地點／託運目的地", max_length=250, required=False
    )
    # 選填、留空就不記時間（使用者 2026-11-09 T-138「不要補時間，留空」）；車行領車常不知道確切時間。
    delivered_at = forms.DateTimeField(
        label="實際交付時間",
        required=False,
        widget=forms.DateTimeInput(attrs={"type": "datetime-local"}),
    )
    recipient_name = forms.CharField(label="實際收車人", max_length=160)
    recipient_phone = forms.CharField(label="收車人電話", max_length=30, required=False)
    carrier_name = forms.CharField(label="託運公司", max_length=160, required=False)
    handover_location = forms.CharField(label="實際交付地點", max_length=250)
    # 「交付車況」與「交付核對」四項、交付照片拿掉（使用者 2026-10-22 T-74）：不再是交車必填，
    # 交付紀錄的欄位與既有資料保留；特殊狀況寫在「交付備註／其他狀況說明」。
    note = forms.CharField(
        label="交付備註／其他狀況說明",
        required=False,
        widget=forms.Textarea(
            attrs={"rows": 2, "placeholder": "可記錄既有痕跡、客戶交代或其他特殊情況"}
        ),
    )

    def __init__(self, order, *args, **kwargs):
        self.order = order
        super().__init__(*args, **kwargs)
        if not self.is_bound:
            self.initial.update(
                {
                    "delivery_method": order.delivery_method,
                    "delivery_destination": order.delivery_destination,
                    # 實際交付時間不預填（T-130 第 1 層，2026-11-07）：由人自己選，交車確認卡再核對一次。
                    "recipient_name": order.owner_name,
                    "recipient_phone": order.owner_phone,
                    "handover_location": order.delivery_destination
                    or "馭盛國際有限公司",
                }
            )
        for field_name, field in self.fields.items():
            field.widget.attrs.setdefault("class", "form-control")
        self.fields["recipient_phone"].widget.attrs["inputmode"] = "tel"
        # 電動車交車前仍須確認車控與電池合約（2026-10-14 併入交車表單）；交付核對四項拿掉後單獨保留這一勾。
        if order.is_electric_vehicle:
            profile = getattr(order, "operations", None)
            self.fields["vehicle_control_checked"] = forms.BooleanField(
                label="已確認車控與電池合約",
                initial=bool(profile and profile.vehicle_control_confirmed_at),
                widget=forms.CheckboxInput(attrs={"class": "form-check"}),
            )

    def clean(self):
        data = super().clean()
        method = data.get("delivery_method")
        if method in {
            SalesOrder.DeliveryMethod.DIRECT_DELIVERY,
            SalesOrder.DeliveryMethod.CARRIER,
        } and not (data.get("delivery_destination") or "").strip():
            self.add_error("delivery_destination", "此交付方式必須填寫目的地。")
        if (
            method == SalesOrder.DeliveryMethod.CARRIER
            and not (data.get("carrier_name") or "").strip()
        ):
            self.add_error("carrier_name", "委託託運時必須填寫託運公司。")
        data["damage_found"] = False
        return data

    def _confirm_delivery_prep(self, order, actor_name):
        """交付核對已勾配件、贈品與履約（電動車另勾車控與電池合約），補記交車前確認；已確認的保留原紀錄。"""
        from sales.models import OrderOperationsProfile

        profile, _created = OrderOperationsProfile.objects.get_or_create(order=order)
        now = timezone.now()
        changed = []
        checks = []
        if order.is_electric_vehicle:
            checks.append(("vehicle_control", self.cleaned_data.get("vehicle_control_checked")))
        for prefix, checked in checks:
            if checked and not getattr(profile, f"{prefix}_confirmed_at"):
                setattr(profile, f"{prefix}_confirmed_at", now)
                setattr(profile, f"{prefix}_confirmed_by", actor_name)
                changed += [f"{prefix}_confirmed_at", f"{prefix}_confirmed_by"]
        if changed:
            profile.save(update_fields=[*changed, "updated_at"])
        order._state.fields_cache.pop("operations", None)

    @transaction.atomic
    def save(self, actor_name):
        from sales.services.payment_summary import payment_summary

        order = SalesOrder.objects.select_for_update().get(pk=self.order.pk)
        self._confirm_delivery_prep(order, actor_name)
        # 車行可先交車；未收清部分記為車行未付（只追蹤，不設額度）。
        on_account = (
            payment_summary(order)["customer_due"]
            if order.source_type == SalesOrder.SourceType.DEALER else Decimal("0")
        )
        order.delivery_method = self.cleaned_data["delivery_method"]
        order.delivery_destination = self.cleaned_data["delivery_destination"]
        order.save(update_fields=["delivery_method", "delivery_destination", "updated_at"])
        record = DeliveryRecord(
            order=order,
            recipient_name=self.cleaned_data["recipient_name"],
            recipient_phone=self.cleaned_data["recipient_phone"],
            carrier_name=self.cleaned_data["carrier_name"],
            handover_location=self.cleaned_data["handover_location"],
            # 交付車況與四項核對已不在畫面（T-74）：新紀錄留空／未勾，舊紀錄不動。
            vehicle_condition_note="",
            # 「已核對收款狀態」表示系統已核對；實際未收清金額另記為掛帳。
            payment_checked=True,
            on_account_amount=on_account,
            note=self.cleaned_data["note"],
            completed_by=actor_name,
        )
        record.full_clean(exclude=["vehicle_condition_note"])
        record.save()
        order.complete_delivery(self.cleaned_data["delivered_at"], actor_name)
        return order, record


class CancellationRequestForm(forms.Form):
    reason = forms.CharField(label=NOTE_LABEL, max_length=250, required=False, help_text=NOTE_HELP,
                             widget=forms.Textarea(attrs={"rows": 3}))

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for field in self.fields.values():
            field.widget.attrs.setdefault("class", "form-control")


class RefundCompletionForm(forms.Form):
    """取消結算：填寫沒收金額，應退＝已確認淨實收－沒收，由系統計算。"""

    forfeited_amount = forms.DecimalField(
        label="沒收金額", max_digits=12, decimal_places=0, min_value=0, required=False,
        help_text="依約定沒收訂金或扣除手續費；不沒收請填 0。",
    )
    forfeit_reason = forms.CharField(label="沒收備註（選填）", max_length=250, required=False)
    completed_on = forms.DateField(label="退款完成日期", widget=DateInput())
    method = forms.ChoiceField(
        label="退款方式", choices=[("", "請選擇"), *SalesOrder.PaymentMethod.choices], required=False,
    )
    reference = forms.CharField(
        label="退款帳號／交易資訊", max_length=250, required=False
    )
    proof = forms.FileField(label="退款證明", required=False)

    def __init__(self, order, *args, **kwargs):
        from sales.services.payment_ledger import ledger_totals

        self.order = order
        super().__init__(*args, **kwargs)
        self.ledger = ledger_totals(order)
        self.received = self.ledger["customer"]["net"]
        # 沒收金額與日期不預填（T-130 第 1 層）：沒收要自己填（不沒收填 0），日期自己選。
        self.fields["forfeited_amount"].required = True
        for field in self.fields.values():
            field.widget.attrs.setdefault("class", "form-control")
        self.fields["forfeited_amount"].widget.attrs.update(
            {"inputmode": "numeric", "min": "0", "max": str(self.received), "data-refund-received": str(self.received)}
        )
        apply_mobile_keyboard_attrs(self)

    @property
    def unconfirmed_amount(self):
        return self.ledger["customer"]["unconfirmed"] + self.ledger["lender"]["unconfirmed"]

    def clean(self):
        cleaned = super().clean()
        forfeited = cleaned.get("forfeited_amount") or Decimal("0")
        cleaned["forfeited_amount"] = forfeited
        if forfeited > self.received:
            self.add_error("forfeited_amount", f"沒收金額不可超過已收 {self.received:,.0f} 元。")
        if self.received - forfeited > 0 and not cleaned.get("method"):
            self.add_error("method", "有應退金額時，請選擇退款方式。")
        return cleaned

    def clean_proof(self):
        return validate_document_upload(self.cleaned_data.get("proof"))


class InstallmentDecisionForm(forms.ModelForm):
    note = forms.CharField(label="核貸備註", max_length=250, required=False)

    class Meta:
        model = SalesOrder
        fields = ["installment_status", "installment_applied_on", "installment_decided_on"]
        widgets = {"installment_applied_on": DateInput(), "installment_decided_on": DateInput()}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["installment_status"].required = False
        for field in self.fields.values():
            field.widget.attrs.setdefault("class", "form-control")

    def clean(self):
        cleaned = super().clean()
        status = cleaned.get("installment_status") or ""
        cleaned["installment_status"] = status
        decided = {SalesOrder.InstallmentStatus.APPROVED, SalesOrder.InstallmentStatus.REJECTED}
        if status in decided and not cleaned.get("installment_decided_on"):
            self.add_error("installment_decided_on", "核准或未核准時，請填寫決定日期。")
        if status and status != SalesOrder.InstallmentStatus.NONE and not cleaned.get("installment_applied_on"):
            self.add_error("installment_applied_on", "已送件時，請填寫分期申請日期。")
        if status not in decided:
            cleaned["installment_decided_on"] = None
        return cleaned


class ExceptionCloseForm(forms.Form):
    """領牌後棄單：沒收與退款同取消結算，車輛以已領牌車再售價釋回。"""

    reason = forms.CharField(label=NOTE_LABEL, max_length=250, required=False, help_text=NOTE_HELP)
    forfeited_amount = forms.DecimalField(
        label="沒收金額", max_digits=12, decimal_places=0, min_value=0, required=False,
        help_text="通常包含已支出的領牌規費與約定違約金；不沒收請填 0。",
    )
    forfeit_reason = forms.CharField(label="沒收備註（選填）", max_length=250, required=False)
    resale_price = forms.DecimalField(
        label="領牌車再售價", max_digits=12, decimal_places=0, min_value=1,
        help_text="車輛釋回庫存後只能以「領牌車」交易再售。",
    )
    completed_on = forms.DateField(label="結案／退款日期", widget=DateInput())
    method = forms.ChoiceField(
        label="退款方式", choices=[("", "請選擇"), *SalesOrder.PaymentMethod.choices], required=False,
    )
    reference = forms.CharField(label="退款帳號／交易資訊", max_length=250, required=False)
    proof = forms.FileField(label="退款證明", required=False)

    def __init__(self, order, *args, **kwargs):
        from sales.services.payment_ledger import ledger_totals

        super().__init__(*args, **kwargs)
        self.received = ledger_totals(order)["customer"]["net"]
        # 沒收金額與日期不預填（T-130 第 1 層）：沒收要自己填（不沒收填 0），日期自己選。
        self.fields["forfeited_amount"].required = True
        for field in self.fields.values():
            field.widget.attrs.setdefault("class", "form-control")
        apply_mobile_keyboard_attrs(self)

    def clean(self):
        cleaned = super().clean()
        forfeited = cleaned.get("forfeited_amount") or Decimal("0")
        cleaned["forfeited_amount"] = forfeited
        if forfeited > self.received:
            self.add_error("forfeited_amount", f"沒收金額不可超過已收 {self.received:,.0f} 元。")
        if self.received - forfeited > 0 and not cleaned.get("method"):
            self.add_error("method", "有應退金額時，請選擇退款方式。")
        return cleaned

    def clean_proof(self):
        return validate_document_upload(self.cleaned_data.get("proof"))


class PaymentReversalForm(forms.Form):
    payment = forms.ModelChoiceField(label="要沖銷的收款", queryset=PaymentRecord.objects.none())
    reason = forms.CharField(label=NOTE_LABEL, max_length=250, required=False, help_text=NOTE_HELP)

    def __init__(self, order, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["payment"].queryset = PaymentRecord.objects.filter(
            order=order, entry_type=PaymentRecord.EntryType.RECEIPT, confirmed=True,
            received_amount__gt=0, reversal_entries__isnull=True,
        ).order_by("received_on", "pk")
        self.fields["payment"].label_from_instance = lambda item: (
            f"{item.item_name}｜{item.received_amount:,.0f} 元｜{item.received_on or '未填日期'}"
        )
        for field in self.fields.values():
            field.widget.attrs.setdefault("class", "form-control")

    @property
    def has_choices(self):
        return self.fields["payment"].queryset.exists()


class OverpaymentRefundForm(forms.Form):
    KIND_CHOICES = (("customer", "客戶"), ("lender", "分期公司"))
    kind = forms.ChoiceField(label="退還對象", choices=KIND_CHOICES)
    amount = forms.DecimalField(label="退款金額", max_digits=12, decimal_places=0, min_value=1)
    refunded_on = forms.DateField(label="退款日期", widget=DateInput())
    method = forms.ChoiceField(label="退款方式", choices=SalesOrder.PaymentMethod.choices)
    reference = forms.CharField(label="退款帳號／交易資訊", max_length=120, required=False)
    reason = forms.CharField(label=NOTE_LABEL, max_length=250, required=False, help_text=NOTE_HELP)

    def __init__(self, order, summary, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.overpaid = {
            "customer": summary["customer_overpaid"], "lender": summary["lender_overpaid"],
        }
        choices = [(key, label) for key, label in self.KIND_CHOICES if self.overpaid[key] > 0]
        self.fields["kind"].choices = choices or self.KIND_CHOICES[:1]
        if not self.is_bound:
            first = choices[0][0] if choices else "customer"
            # 金額帶溢收額作建議；退款日期不預填（T-130 第 1 層）。
            self.initial.update({"kind": first, "amount": self.overpaid[first]})
        for field in self.fields.values():
            field.widget.attrs.setdefault("class", "form-control")
        apply_mobile_keyboard_attrs(self)

    @property
    def has_overpayment(self):
        return any(value > 0 for value in self.overpaid.values())


class BusinessHolidayForm(forms.ModelForm):
    class Meta:
        model = BusinessHoliday
        fields = ["date", "name", "active"]
        widgets = {"date": DateInput()}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for field in self.fields.values():
            field.widget.attrs.setdefault("class", "form-control")


class BrandRegistrationFeeRuleForm(forms.ModelForm):
    brand = forms.ChoiceField(label="品牌")

    class Meta:
        model = BrandRegistrationFeeRule
        fields = [
            "brand",
            "energy_type",
            "electric_registration_class",
            "calculation_type",
            "min_cc",
            "max_cc",
            "fixed_total",
            "fixed_registration_fee",
            "fixed_compulsory_insurance_fee",
            "insurance_period_years",
            "effective_from",
            "effective_to",
            "active",
            "note",
        ]
        widgets = {
            "effective_from": DateInput(),
            "effective_to": DateInput(),
            "note": forms.Textarea(attrs={"rows": 2}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        _apply_brand_choice(self)
        for field in self.fields.values():
            field.widget.attrs.setdefault("class", "form-control")
        for name in (
            "min_cc",
            "max_cc",
            "fixed_total",
            "fixed_registration_fee",
            "fixed_compulsory_insurance_fee",
            "insurance_period_years",
        ):
            self.fields[name].widget.attrs["inputmode"] = "numeric"
        self.fields["min_cc"].required = False
        self.fields["max_cc"].required = False
        self.fields["fixed_total"].required = False
        self.fields["electric_registration_class"].required = False
        self.fields["fixed_registration_fee"].required = False
        self.fields["fixed_compulsory_insurance_fee"].required = False
        self.fields["effective_to"].required = False
        self.fields["note"].required = False
        self.fields["calculation_type"].help_text = (
            "公式計算依領牌日與排氣量試算；固定整包直接採用總額；"
            "固定分項分別保存領牌規費與強制險；人工輸入不預帶金額。"
        )
        self.fields["fixed_total"].help_text = "不拆分明細，系統直接採用此牌險總額。"
        self.fields["fixed_registration_fee"].help_text = "固定分項時的領牌規費。"
        self.fields["fixed_compulsory_insurance_fee"].help_text = (
            "固定分項時的強制險金額。"
        )

    def clean_fixed_total(self):
        return self.cleaned_data.get("fixed_total") or 0

    def clean_fixed_registration_fee(self):
        return self.cleaned_data.get("fixed_registration_fee") or 0

    def clean_fixed_compulsory_insurance_fee(self):
        return self.cleaned_data.get("fixed_compulsory_insurance_fee") or 0

class PositionedPrintTemplateForm(forms.ModelForm):
    class Meta:
        model = PositionedPrintTemplate
        fields = [
            "name",
            "document_type",
            "version",
            "paper_size",
            "orientation",
            "width_mm",
            "height_mm",
            "background_file",
            "printer_offset_x_mm",
            "printer_offset_y_mm",
            "active",
            "note",
        ]
        widgets = {"note": forms.Textarea(attrs={"rows": 2})}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for field in self.fields.values():
            field.widget.attrs.setdefault("class", "form-control")
        self.fields["background_file"].widget.attrs["accept"] = ".xlsx,.xlsm,.pdf,.jpg,.jpeg,.png,.webp"

    def clean_background_file(self):
        return validate_template_background(self.cleaned_data.get("background_file"))


class PositionedPrintFieldForm(forms.ModelForm):
    field_key = forms.ChoiceField(label="資料欄位", choices=PRINT_FIELD_CHOICES)

    class Meta:
        model = PositionedPrintField
        fields = [
            "field_key",
            "label",
            "x_mm",
            "y_mm",
            "width_mm",
            "font_size",
            "alignment",
            "prefix",
            "suffix",
            "sort_order",
            "active",
        ]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for field in self.fields.values():
            field.widget.attrs.setdefault("class", "form-control")
        for name in ("x_mm", "y_mm", "width_mm", "font_size", "sort_order"):
            self.fields[name].widget.attrs["inputmode"] = "decimal"


PositionedPrintFieldFormSet = inlineformset_factory(
    PositionedPrintTemplate,
    PositionedPrintField,
    form=PositionedPrintFieldForm,
    formset=FirstRowWhenEmptyFormSet,
    extra=1,
    can_delete=True,
)


class DiscountRequestForm(forms.Form):
    mode = forms.ChoiceField(label="調整方式", choices=[("amount", "總價減少指定金額"), ("rate", "總價乘上自訂折數")], required=False)
    amount = forms.DecimalField(label="總價減少金額（元）", max_digits=12, decimal_places=0, min_value=1, required=False)
    rate = forms.DecimalField(label="折數（9 為九折、9.5 為九五折）", max_digits=5, decimal_places=2, min_value=Decimal("0.01"), max_value=Decimal("9.99"), required=False)

    def __init__(self, *args, total=None, **kwargs):
        self.total = total
        kwargs.setdefault("auto_id", "discount_request_%s")
        super().__init__(*args, **kwargs)
        for field in self.fields.values():
            field.widget.attrs.setdefault("class", "form-control")
        self.fields["amount"].widget.attrs["inputmode"] = "numeric"

    def clean(self):
        from sales.services.order_discount import discount_from_rate, discount_error
        data = super().clean()
        if data.get("mode") == "rate":
            if data.get("rate") is None or self.total is None:
                self.add_error("rate", "請輸入折數，並重新確認訂單總價。")
            else:
                data["amount"] = discount_from_rate(self.total, data["rate"])
        elif not data.get("amount"):
            self.add_error("amount", "請輸入要減少的金額。")
        message = discount_error(data.get("amount"), self.total)
        if message:
            self.add_error("amount", message)
        return data


class DiscountNoteForm(forms.Form):
    """T-257：訂單頁內部折扣卡的優惠備註；只存 discount_internal_note，不印訂購單。"""
    discount_internal_note = forms.CharField(label="優惠備註（內部）", max_length=250, required=False)

    def __init__(self, *args, **kwargs):
        kwargs.setdefault("auto_id", "discount_note_%s")
        super().__init__(*args, **kwargs)
        self.fields["discount_internal_note"].widget.attrs.update(
            {"class": "form-control", "placeholder": "例如 老客戶介紹、店長同意", "aria-describedby": "discount_note_help"}
        )


class DiscountDecisionForm(forms.Form):
    decision = forms.ChoiceField(
        label="處理結果",
        choices=(("approve", "核准並套用"), ("reject", "不採用")),
        widget=forms.RadioSelect,
    )
    note = forms.CharField(label="確認備註", required=False, max_length=250)


class RegistrationDocumentUploadForm(forms.ModelForm):
    class Meta:
        model = RegistrationDocument
        fields = ["document_type", "name", "file"]
        widgets = {
            "document_type": forms.HiddenInput(),
            "file": forms.ClearableFileInput(
                attrs={
                    "accept": "image/jpeg,image/png,image/webp,application/pdf",
                    "capture": "environment",
                }
            ),
        }

    def clean(self):
        data = super().clean()
        if (
            data.get("document_type")
            in RegistrationDocument.retired_document_types()
        ):
            self.add_error("document_type", "此文件項目已取消，不需再上傳。")
        document_type = data.get("document_type")
        if document_type in RegistrationDocument.multi_document_types() and not (data.get("name") or "").strip():
            # 可多份的領牌文件（其他保險單 T-100、其他領牌相關資料 T-101）名稱不必填：自動帶原始檔名（去掉副檔名），
            # 之後可在清單上改名；取不到檔名時用類型名稱。
            upload = data.get("file")
            data["name"] = (Path(getattr(upload, "name", "") or "").stem.strip()[:160]
                            or RegistrationDocument.DocumentType(document_type).label)
            self.instance.name = data["name"]
        return data

    def clean_file(self):
        # 其他領牌相關資料和其他補助文件收同樣的格式（圖片、PDF、Office、文字檔）。
        if self.cleaned_data.get("document_type") == RegistrationDocument.DocumentType.OTHER:
            return validate_subsidy_upload(self.cleaned_data.get("file"))
        return validate_document_upload(self.cleaned_data.get("file"))


class SubsidyDocumentUploadForm(forms.ModelForm):
    class Meta:
        model = SubsidyDocument
        fields = ["document_type", "name", "note", "file"]
        widgets = {
            "document_type": forms.HiddenInput(),
            "file": forms.ClearableFileInput(
                attrs={
                    "accept": (
                        "image/jpeg,image/png,image/webp,image/heic,image/heif,"
                        "application/pdf,.doc,.docx,.odt,.xls,.xlsx,.ods,.txt,.csv"
                    ),
                    "capture": "environment",
                }
            ),
        }

    def clean(self):
        data = super().clean()
        if (
            data.get("document_type") == SubsidyDocument.DocumentType.OTHER
            and not (data.get("name") or "").strip()
        ):
            # 名稱與備註不再輸入（使用者 2026-10-22 T-94）：名稱自動帶原始檔名（去掉副檔名），讀不到才記「其他補助文件」。
            upload = data.get("file")
            data["name"] = Path(getattr(upload, "name", "") or "").stem.strip()[:160] or "其他補助文件"
            self.instance.name = data["name"]
        return data

    def clean_file(self):
        return validate_subsidy_upload(self.cleaned_data.get("file"))


class SubsidyDataForm(forms.ModelForm):
    # 汰舊與補助精簡（使用者 2026-10-22 T-81 方案 A）：「申請汰舊／政府補助」改由補助項目推導（sync_trade_in_from_subsidies），
    # 舊車主戶籍、舊車估價、舊車未繳稅金不再輸入；欄位與既有值保留，公式不變。

    old_owner_different = old_owner_different_field()

    class Meta:
        model = SalesOrder
        fields = [
            "trade_in_plate",
            "old_owner_name",
            "old_owner_id_number",
            "old_owner_phone",
        ]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if not self.is_bound and self.instance.old_owner_same_as_owner:
            self.initial["old_owner_name"] = self.instance.owner_name
            self.initial["old_owner_id_number"] = self.instance.owner_id_number
        # 只有汰舊時才問新舊車主（畫面也只在汰舊時顯示）；沒有汰舊時存檔不改動這個值。
        if self.instance.is_trade_in_subsidy:
            self.initial["old_owner_different"] = not self.instance.old_owner_same_as_owner
        else:
            del self.fields["old_owner_different"]
        for field in self.fields.values():
            field.widget.attrs.setdefault("class", "form-control")
        if "old_owner_different" in self.fields:
            self.fields["old_owner_different"].widget.attrs["class"] = "form-check"
        self.fields["trade_in_plate"].widget.attrs.update(
            {
                "lang": "en",
                "autocapitalize": "characters",
                "spellcheck": "false",
                "placeholder": "例如 ABC-1234",
            }
        )
        apply_mobile_keyboard_attrs(self)

    def clean_trade_in_plate(self):
        return self.cleaned_data["trade_in_plate"].strip().upper()

    def clean_old_owner_id_number(self):
        return self.cleaned_data["old_owner_id_number"].strip().upper()

    def clean(self):
        data = super().clean()
        if "old_owner_different" in self.fields and not data.get("old_owner_different"):
            data["old_owner_name"] = self.instance.owner_name
            data["old_owner_id_number"] = self.instance.owner_id_number
        return data

    def _post_clean(self):
        apply_old_owner_different(self)
        super()._post_clean()


class SubsidyItemForm(forms.ModelForm):
    class Meta:
        model = SubsidyItem
        fields = ["item_name", "expected_amount", "category", "applied_on", "status", "note"]
        labels = {"item_name": "補助名稱", "expected_amount": "補助金額", "category": "類別（選填）"}
        widgets = {"applied_on": DateInput()}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["category"].required = False
        self.fields["item_name"].required = False  # 補助文字欄位一律選填
        self.fields["expected_amount"].required = False  # 金額未定可先存，空白視為 0
        self.fields["item_name"].widget.attrs.update(
            {"list": "subsidy-name-suggestions", "autocomplete": "off", "placeholder": "例如：工業局購車補助"}
        )
        # T-216：狀態是「未申請」時下拉紅底標示；切換時由 subsidy-items.js 即時換 class。
        unsubmitted = (self["status"].value() or SubsidyItem.Status.NOT_SUBMITTED) == SubsidyItem.Status.NOT_SUBMITTED
        self.fields["status"].widget.attrs.update(
            {"class": "subsidy-status" + (" is-unsubmitted" if unsubmitted else ""), "data-subsidy-status": ""}
        )

    def clean_category(self):
        # 只填名稱與金額就能儲存；沒選類別視為「其他」。
        return self.cleaned_data.get("category") or SubsidyItem.Category.OTHER

    def clean_item_name(self):
        return (self.cleaned_data.get("item_name") or "").strip() or "補助"

    def clean_expected_amount(self):
        amount = self.cleaned_data.get("expected_amount")
        return Decimal("0") if amount is None else amount


class SubsidyProgramForm(forms.ModelForm):
    class Meta:
        model = SubsidyProgram
        fields = ["name", "vehicle_kind", "category", "default_amount", "requires_old_vehicle", "exclusive_group", "active", "sort_order"]
        labels = {"category": "補助單位"}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["name"].widget.attrs["placeholder"] = "例如：新購貨物稅補助、各縣市環保局 新購"
        self.fields["default_amount"].widget.attrs["placeholder"] = "可留空"
        for name in ("requires_old_vehicle", "active"):
            self.fields[name].widget.attrs["class"] = "form-check"


# 不預設多一列空白（使用者 2026-10-22 T-85，比照 T-43）：要新增時按「＋ 新增」才出現。
SubsidyItemFormSet = inlineformset_factory(
    SalesOrder,
    SubsidyItem,
    form=SubsidyItemForm,
    extra=0,
    can_delete=True,
)


class _UsernameValidationMixin:
    def clean_username(self):
        username = self.cleaned_data["username"].strip()
        queryset = get_user_model().objects.filter(username__iexact=username)
        instance = getattr(self, "instance", None)
        if instance and instance.pk:
            queryset = queryset.exclude(pk=instance.pk)
        if queryset.exists():
            raise ValidationError("這個登入帳號已有人使用，請換一個帳號。")
        return username


class AdminUserCreateForm(_UsernameValidationMixin, forms.Form):
    display_name = forms.CharField(label="顯示名稱", max_length=150)
    username = forms.CharField(
        label="登入帳號",
        max_length=150,
        validators=[UnicodeUsernameValidator()],
        error_messages={"invalid": "登入帳號只能使用英文字母、數字及 @、.、+、-、_。"},
    )
    password1 = forms.CharField(
        label="臨時密碼",
        strip=False,
        widget=forms.PasswordInput(attrs={"autocomplete": "new-password"}),
    )
    password2 = forms.CharField(
        label="再次輸入臨時密碼",
        strip=False,
        widget=forms.PasswordInput(attrs={"autocomplete": "new-password"}),
    )
    is_superuser = forms.BooleanField(label="系統管理者", required=False)
    is_active = forms.BooleanField(label="建立後立即啟用", required=False, initial=True)
    must_change_password = forms.BooleanField(
        label="首次登入必須變更密碼",
        required=False,
        initial=True,
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for field in self.fields.values():
            field.widget.attrs.setdefault("class", "form-control")
        for field_name in ("is_superuser", "is_active", "must_change_password"):
            self.fields[field_name].widget.attrs["class"] = "form-check"

    def clean(self):
        cleaned = super().clean()
        password1 = cleaned.get("password1")
        password2 = cleaned.get("password2")
        if password1 and password2 and password1 != password2:
            self.add_error("password2", "兩次輸入的密碼不一致。")
        if password1:
            candidate = get_user_model()(
                username=cleaned.get("username", ""),
                first_name=cleaned.get("display_name", ""),
            )
            try:
                password_validation.validate_password(password1, candidate)
            except ValidationError as exc:
                self.add_error("password1", exc)
        return cleaned


class AdminUserEditForm(_UsernameValidationMixin, forms.Form):
    display_name = forms.CharField(label="顯示名稱", max_length=150)
    username = forms.CharField(
        label="登入帳號",
        max_length=150,
        validators=[UnicodeUsernameValidator()],
        error_messages={"invalid": "登入帳號只能使用英文字母、數字及 @、.、+、-、_。"},
    )
    is_superuser = forms.BooleanField(label="系統管理者", required=False)
    is_active = forms.BooleanField(label="帳號啟用中", required=False)

    def __init__(self, *args, instance, **kwargs):
        self.instance = instance
        initial = kwargs.setdefault("initial", {})
        initial.update(
            {
                "display_name": instance.get_full_name() or instance.first_name,
                "username": instance.get_username(),
                "is_superuser": instance.is_superuser,
                "is_active": instance.is_active,
            }
        )
        super().__init__(*args, **kwargs)
        for field in self.fields.values():
            field.widget.attrs.setdefault("class", "form-control")
        for field_name in ("is_superuser", "is_active"):
            self.fields[field_name].widget.attrs["class"] = "form-check"


class AdminPasswordResetForm(forms.Form):
    password1 = forms.CharField(
        label="新臨時密碼",
        strip=False,
        widget=forms.PasswordInput(attrs={"class": "form-control", "autocomplete": "new-password"}),
    )
    password2 = forms.CharField(
        label="再次輸入新臨時密碼",
        strip=False,
        widget=forms.PasswordInput(attrs={"class": "form-control", "autocomplete": "new-password"}),
    )
    must_change_password = forms.BooleanField(
        label="下次登入必須變更密碼",
        required=False,
        initial=True,
        widget=forms.CheckboxInput(attrs={"class": "form-check"}),
    )

    def __init__(self, *args, user, **kwargs):
        self.user = user
        super().__init__(*args, **kwargs)

    def clean(self):
        cleaned = super().clean()
        password1 = cleaned.get("password1")
        password2 = cleaned.get("password2")
        if password1 and password2 and password1 != password2:
            self.add_error("password2", "兩次輸入的密碼不一致。")
        if password1:
            try:
                password_validation.validate_password(password1, self.user)
            except ValidationError as exc:
                self.add_error("password1", exc)
        return cleaned


class RequiredPasswordChangeForm(PasswordChangeForm):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["old_password"].label = "目前密碼"
        self.fields["new_password1"].label = "新密碼"
        self.fields["new_password2"].label = "再次輸入新密碼"
        for field in self.fields.values():
            field.widget.attrs.update(
                {"class": "form-control", "autocomplete": "new-password"}
            )
        self.fields["old_password"].widget.attrs["autocomplete"] = "current-password"
