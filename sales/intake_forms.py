"""店內人員下單表單；僅依帳號能力限制進階欄位。"""
from decimal import Decimal

from django import forms
from django.core.exceptions import ValidationError
from django.utils import timezone

from sales.forms import SalesOrderForm
from sales.models import SalesOrder
from sales.services.installment_plan import resolve_installment_plan_version
from sales.services.order_intake import account_profile, can_edit_finance
from sales.services.subsidy_programs import programs_include_trade_in
from sales.services.upload_validation import validate_document_upload


# 訂金是客人當場付的款項，所有可建立訂單的帳號（含接待模式）都要能填寫，
# 因此不列入財務欄位；其他財務欄位仍依原權限。
DEPOSIT_FIELDS = ("deposit_amount", "deposit_date", "deposit_method")

FINANCE_FIELDS = (
    "commission_recipient", "assign_commission_to_other", "vehicle_price",
    "registration_date", "compulsory_insurance_period",
    "registration_plate_fee", "registration_license_fee", "registration_inspection_fee", "road_maintenance_fee",
    "license_tax_fee", "compulsory_insurance_fee", "plate_selection_fee", "lien_registration_fee",
    "registration_calculated_total", "plate_insurance_fee", "installment_opening_fee", "installment_monthly",
    "is_trade_in_subsidy",
)

PRICING_FIELDS = {
    "vehicle_price", "installment_opening_fee", "installment_monthly",
    "plate_insurance_fee", "plate_selection_fee", "lien_registration_fee",
}


class IntakeOrderForm(SalesOrderForm):
    catalog_selection = forms.CharField(required=False, widget=forms.HiddenInput, max_length=4096)
    # 總價優惠：下單時填寫即直接核定（電子簽署的訂購單須為最終內容），規則同金額收支頁的折扣。
    intake_discount_mode = forms.ChoiceField(
        label="優惠方式", choices=[("amount", "減少金額"), ("rate", "折數")], required=False, initial="amount",
        widget=forms.RadioSelect,
    )
    intake_discount_amount = forms.DecimalField(
        label="總價減少金額（元）", max_digits=12, decimal_places=0, min_value=1, required=False,
    )
    intake_discount_rate = forms.DecimalField(
        label="折數（9 為九折、9.5 為九五折）", max_digits=5, decimal_places=2,
        min_value=Decimal("0.01"), max_value=Decimal("9.99"), required=False,
    )
    # T-257：店內自己看的優惠備註，存進 discount_internal_note；不印訂購單（與 discount_reason 分開）。
    discount_internal_note = forms.CharField(label="優惠備註（內部）", max_length=250, required=False)

    class Meta(SalesOrderForm.Meta):
        fields = [*SalesOrderForm.Meta.fields, "trade_in_intent"]

    def __init__(self, *args, user, reception=False, **kwargs):
        supplied_initial = kwargs.get("initial") or {}
        self.intake_user = user
        self.finance_editable = not reception and can_edit_finance(user)
        from sales.access.services import AccessPolicy
        self.pricing_editable = AccessPolicy(user).screen("order_pricing", "operate") or self.finance_editable
        profile = account_profile(user)
        super().__init__(*args, **kwargs)
        self.fields["trade_in_intent"].required = False
        self.fields["installment_custom"].disabled = not self.pricing_editable
        if not self.pricing_editable:
            self.initial["installment_custom"] = False
        if profile and profile.source_id:
            # 帳號的預設店別只在新表單帶入，可改選。
            for key, value in (("source_type", profile.source.source_type), ("source", profile.source_id)):
                if not self.is_bound and key not in supplied_initial:
                    self.initial[key] = value
        if not self.finance_editable:
            self.fields["commission_recipient"].queryset = self.fields["commission_recipient"].queryset.none()
            if not self.pricing_editable:
                for name in ("installment_company", "installment_periods"):
                    self.fields[name].widget.attrs["readonly"] = True
            for name in FINANCE_FIELDS:
                if self.pricing_editable and name in PRICING_FIELDS:
                    continue
                field = self.fields[name]
                field.disabled = True
                field.required = False
                self.initial[name] = None
            self.initial["compulsory_insurance_period"] = 1
            if not self.pricing_editable:
                self._show_plan_installment_amounts()
        # 建單填了訂金就算已收到，送出時直接入帳（使用者 2026-10-20 T-29 方案 A，含接待模式）。
        self.fields["deposit_amount"].required = False
        self.fields["deposit_amount"].help_text = "填了就視為已收到，建立訂單時直接入帳。"
        self.fields["deposit_amount"].widget.attrs.update(min="0", placeholder="沒有收訂金請留空")
        self.fields["intake_discount_mode"].widget.attrs = {"class": "discount-mode__input"}
        self.fields["intake_discount_amount"].widget.attrs.update(inputmode="numeric", min="1", placeholder="例如 2000")
        self.fields["intake_discount_rate"].widget.attrs.update(inputmode="decimal", step="0.01", placeholder="例如 9.5")
        self.fields["discount_internal_note"].help_text = "只有店內看得到，不會印在訂購單上。"
        self.fields["discount_internal_note"].widget.attrs.update(placeholder="例如 老客戶介紹、店長同意")
        self.catalog_summary = None
        token = self.data.get("catalog_selection") if self.is_bound else self.initial.get("catalog_selection")
        if token:
            from sales.services.catalog_selection import read_selection
            try:
                self.catalog_summary = read_selection(token)
                # 選車時的方案只當第一筆付款方式的預設，可再新增或改成其他方式（使用者 2026-10-16）。
                self.fields["payment_splits"].widget.attrs["data-catalog-payment"] = self.catalog_summary["payment_type"]
                if not self.is_bound:
                    self.initial["installment_monthly"] = self.catalog_summary["monthly"]
                    self.initial["installment_opening_fee"] = self.catalog_summary["opening_fee"]
            except ValidationError:
                pass  # 保留草稿內容；送出時明確提示重新確認，不在載入時換價。

    def _show_plan_installment_amounts(self):
        """沒有調價權限時，開辦費、每期金額欄位停用且不存進草稿；改顯示所選方案的金額（T-397 A-02）。

        只影響畫面顯示：第 6 步試算從欄位讀開辦費，空白會被當成 0。送出時 clean() 仍以方案金額為準。
        """
        source = self.data if self.is_bound else self.initial
        if source.get("payment_type") != SalesOrder.PaymentType.INSTALLMENT:
            return
        try:
            model_id, periods = int(source.get("vehicle_model")), int(source.get("installment_periods"))
        except (TypeError, ValueError):
            return
        version = resolve_installment_plan_version(model_id, timezone.localdate())
        option = version.options.filter(
            periods=periods, company__name=source.get("installment_company"), company__active=True,
        ).first() if version else None
        if option:
            self.initial["installment_monthly"] = option.monthly_amount
            self.initial["installment_opening_fee"] = option.opening_fee

    def clean(self):
        data = super().clean()
        if data.get("deposit_amount") is None and "deposit_amount" not in self.errors:
            data["deposit_amount"] = Decimal("0")
        elif data.get("deposit_amount") is not None and data["deposit_amount"] < 0:
            self.add_error("deposit_amount", "訂金不可小於零。")
        if data.get("deposit_amount"):
            # 不再自動帶今天（T-130，使用者 2026-11-07）：有填訂金就必須填訂金日期；建單即入帳的規則不變。
            if not data.get("deposit_date") and "deposit_date" not in self.errors:
                self.add_error("deposit_date", "有填訂金時，請填訂金日期。")
            if not data.get("deposit_method"):
                self.add_error("deposit_method", "有填訂金時，請選擇付款方式。")
        self._clean_intake_discount(data)
        # 鎖住的財務欄位即使被偽造送出也一律不採用：空值交回模型預設，避免寫入 null。
        for name in FINANCE_FIELDS:
            if name in self.fields and self.fields[name].disabled and data.get(name) is None:
                data.pop(name, None)
        # 不再選「是否有汰舊」（使用者 2026-10-22 T-80）：勾到汰舊類補助方案就是有汰舊。
        trade_in = programs_include_trade_in(data.get("subsidy_programs"))
        data["trade_in_intent"] = "yes" if trade_in else "no"
        data["is_trade_in_subsidy"] = trade_in
        if not trade_in:
            data["old_owner_different"] = False  # 沒有汰舊時回到預設「同一人」（T-84）
        elif not data.get("old_owner_different"):
            data["old_owner_name"] = data.get("owner_name", "")
            data["old_owner_id_number"] = data.get("owner_id_number", "")
        model = data.get("vehicle_model")
        if not self.pricing_editable and model and data.get("payment_type") == SalesOrder.PaymentType.INSTALLMENT:
            version = resolve_installment_plan_version(model.pk, timezone.localdate())
            option = version.options.select_related("company").filter(periods=data.get("installment_periods"), company__name=data.get("installment_company"), company__active=True).first() if version else None
            if not option:
                self.add_error("installment_periods", "請選擇此車型目前有效的分期方案；無方案請洽店內人員。")
            else:
                data["installment_monthly"] = option.monthly_amount
                data["installment_opening_fee"] = option.opening_fee
        if data.get("catalog_selection"):
            from sales.services.catalog_selection import (
                validate_selection, CHANGE_MESSAGE)
            try:
                selected = validate_selection(data["catalog_selection"])
                color = data.get("color")
                # 網路平台訂單不選付款方式（一律記現金、車價 0），不比對選車時的付款方案。
                if (not model or not color or model.pk != selected["model"] or color.pk != selected["color"]
                        or (not self.pricing_editable and selected["payment_type"] == "installment"
                            and data.get("payment_type") == "installment" and
                            (data.get("installment_company") != selected["company"] or data.get("installment_periods") != selected["periods"]))):
                    raise ValidationError(CHANGE_MESSAGE)
            except ValidationError as exc:
                self.add_error("catalog_selection", exc)
        return data


    def _clean_intake_discount(self, data):
        mode = data.get("intake_discount_mode") or "amount"
        data["intake_discount_mode"] = mode
        # 只保留所選方式的數值，避免切換方式後殘留的另一欄被當成優惠。
        if mode == "rate":
            data["intake_discount_amount"] = None
        else:
            data["intake_discount_rate"] = None


def validated_intake_uploads(files):
    if sum(upload.size for _, values in files.lists() for upload in values) > 35 * 1024 * 1024:
        raise ValidationError("同次上傳含證件合計最多 35 MB；請分批暫存並重新開啟草稿後續傳。")
    uploads = [("installment", f) for f in files.getlist("installment_document")] + [("supplement", f) for f in files.getlist("supplement_documents")]
    for kind in ("owner_bankbook", "old_id_front", "old_id_back", "old_bankbook"):
        if len(files.getlist(kind)) > 1:
            raise ValidationError("同類證件每次限上傳一份。")
        uploads.extend((kind, f) for f in files.getlist(kind))
    if len(files.getlist("installment_document")) > 1 or len(files.getlist("supplement_documents")) > 10:
        raise ValidationError("分期表限 1 個檔案，補充附件最多 10 個。")
    for _, upload in uploads:
        validate_document_upload(upload)
    return uploads
