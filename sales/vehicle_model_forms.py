"""車型主檔表單：車型、車系搬移、版本合併、年份更正、建議售價版本、車色（T-405 9-10 從 sales/forms.py 原樣搬出，只有 sales/vehicle_model_views.py 使用）。

共用的 apply_mobile_keyboard_attrs、_apply_brand_choice、DateInput 留在 sales/forms.py，這裡單向 import；sales/forms.py 不 import 本檔，沒有循環。
"""
import re

from django import forms
from django.core.exceptions import ValidationError
from django.db.models import Q
from django.forms import inlineformset_factory
from django.forms.models import BaseInlineFormSet

from .forms import _apply_brand_choice, apply_mobile_keyboard_attrs, DateInput
from .models import (
    canonical_vehicle_model_name,
    canonical_vehicle_model_number,
    normalize_vehicle_model_master_value,
    VehicleColor,
    VehicleFactoryModelCode,
    VehicleModel,
    VehicleModelFamily,
    VehiclePriceVersion,
)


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
