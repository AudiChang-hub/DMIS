"""首頁「你有 N 張訂單還沒送出」卡片（T-386）。

範圍沿用全部訂單「未完成草稿」的 scoped_drafts，再只取自己帳號（owner_account）的草稿；
admin 另外看到其他人的草稿數（自己沒有草稿時改顯示只有這一行的精簡卡片），非 admin 不計算別人的草稿。沒有建單權限（order_create）時不查詢。
"""
from django.urls import reverse

from sales.models import VehicleModel

PREVIEW_LIMIT = 3


def _vehicle_labels(drafts):
    """一次取回預覽草稿的車型名稱，文字與 OrderDraft.display_vehicle 相同。"""
    ids = {str(draft.data.get("vehicle_model") or "") for draft in drafts}
    numeric = [value for value in ids if value.isdigit()]
    names = {str(vehicle.pk): str(vehicle) for vehicle in VehicleModel.objects.filter(pk__in=numeric)} if numeric else {}
    labels = {}
    for draft in drafts:
        model_id = str(draft.data.get("vehicle_model") or "")
        labels[draft.pk] = names.get(model_id, "原車型已不存在") if model_id else "尚未選擇車型"
    return labels


def home_draft_context(user, policy):
    if not policy.route("order_create"):
        return {"home_drafts": None}
    from sales.services.order_intake import scoped_drafts

    visible = scoped_drafts(user)
    own = visible.filter(owner_account=user)
    count = own.count()
    if not count:
        # admin 自己沒有草稿、但其他人有時，只顯示精簡卡片「其他人還有 N 張草稿」（使用者 2026-12-02）。
        others = visible.exclude(owner_account=user).count() if policy.root else 0
        if not others:
            return {"home_drafts": None}
        return {"home_drafts": {
            "count": 0, "rows": [], "more": False, "others_count": others,
            "list_url": f"{reverse('order_list')}?drafts=1#drafts",
        }}
    drafts = list(own.order_by("-updated_at", "pk")[:PREVIEW_LIMIT])
    labels = _vehicle_labels(drafts)
    rows = [
        {
            "name": draft.display_name,
            "vehicle": labels[draft.pk],
            "updated_at": draft.updated_at,
            # 與全部訂單草稿列表的「接續填單」同一個網址：接待草稿回 order_start，其餘回 order_create。
            "url": f"{reverse('order_start' if draft.is_reception_draft else 'order_create')}?draft={draft.pk}",
        }
        for draft in drafts
    ]
    others = visible.exclude(owner_account=user).count() if policy.root else 0
    return {"home_drafts": {
        "count": count, "rows": rows, "more": count > PREVIEW_LIMIT, "others_count": others,
        "list_url": f"{reverse('order_list')}?drafts=1#drafts",
    }}
