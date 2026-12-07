"""庫存表單：單台車輛新增／編輯、快速進貨多列輸入（T-405 9-10 從 sales/forms.py 原樣搬出，只有 sales/inventory_views.py、sales/inventory_location_views.py 使用）。

共用的 apply_mobile_keyboard_attrs、DateInput、YearMonthSelect、YearMonthTextField 留在 sales/forms.py，這裡單向 import；sales/forms.py 不 import 本檔，沒有循環。
"""
from django import forms
from django.core.exceptions import ValidationError
from django.db.models import Q
from django.forms import BaseFormSet, formset_factory
from django.utils import timezone
from django.utils.html import format_html

from .forms import apply_mobile_keyboard_attrs, DateInput, YearMonthSelect, YearMonthTextField
from .models import (
    normalize_vehicle_identifier,
    SalesOrder,
    SalesSource,
    Store,
    VehicleColor,
    VehicleInventory,
    VehicleModel,
)
from .services.inventory_location import (
    current_location_value,
    home_location_map,
    location_choice_list,
    location_dealer_queryset,
)
from .services.upload_validation import validate_image_upload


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
