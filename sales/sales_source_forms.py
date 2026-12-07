"""車行與通路表單：車行／通路主檔、業務人員、合作條件、平台聯絡人、品牌政策（T-405 9-10 從 sales/forms.py 原樣搬出，只有 sales/sales_source_views.py 使用）。

共用的 apply_mobile_keyboard_attrs、DateInput 留在 sales/forms.py，這裡單向 import；sales/forms.py 不 import 本檔，沒有循環。
"""
from django import forms
from django.forms import inlineformset_factory

from .forms import apply_mobile_keyboard_attrs, DateInput
from .models import (
    SalesSource,
    SalesSourceBrandPolicy,
    SalesSourceCooperationProfile,
    SalesSourcePlatformContact,
)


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
