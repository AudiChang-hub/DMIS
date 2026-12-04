"""T-436：清空配件主檔裡系統寫的備註（使用者 2026-12-04 選 A：清掉並停寫）。

只動完全符合下列兩種格式的備註，手打的備註一律不動；只改資料、不動 schema，回退不還原。
- T-179 依 bikecity 訂購表重建時寫的固定句。
- 訂單「其他」配件自動加入主檔時寫的「由訂單 … 的「其他」配件自動加入（…）」。
"""
import re

from django.db import migrations

T179_NOTE = "T-179 依 bikecity 訂購表建立（2026-11-14）"
AUTO_ADDED = re.compile(r"由訂單 \S+ 的「其他」配件自動加入（.*）")


def is_system_note(note):
    return note == T179_NOTE or AUTO_ADDED.fullmatch(note or "") is not None


def clear_system_notes(apps, schema_editor):
    AccessoryProduct = apps.get_model("sales", "AccessoryProduct")
    candidates = AccessoryProduct.objects.filter(note__in=[T179_NOTE]) | AccessoryProduct.objects.filter(note__startswith="由訂單 ")
    ids = [pk for pk, note in candidates.values_list("pk", "note") if is_system_note(note)]
    AccessoryProduct.objects.filter(pk__in=ids).update(note="")


class Migration(migrations.Migration):

    dependencies = [
        ("sales", "0234_t428_old_owner_bank"),
    ]

    operations = [
        migrations.RunPython(clear_system_notes, migrations.RunPython.noop),
    ]
