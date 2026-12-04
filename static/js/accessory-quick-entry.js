/* 快速新增配件（T-437，比照快速進車）：新增列、刪除列、類別沿用上一列。
   - 「＋ 新增一列」：新列的類別沿用畫面上最後一列（售價、成本不沿用）；最多 100 列，到上限時按鈕停用。
   - 改了某一列的類別：緊接在後、還沒填任何內容也沒自己選過類別的空白列跟著改，一開始的 5 列也能一次沿用。
   - 「刪除此列」：勾選隱藏的 DELETE 後藏起這一列，送出時後端忽略。 */
(function (root) {
  const ROW = '[data-accessory-quick-row]';

  function visibleRows(container) {
    return Array.from(container.querySelectorAll(ROW)).filter(row => !row.hidden);
  }

  function categoryOf(row) {
    return row.querySelector('select[data-row-category]');
  }

  function valueOf(row, suffix) {
    const field = row.querySelector(`[name$="-${suffix}"]`);
    return field ? String(field.value || '').trim() : '';
  }

  function isBlank(row) {
    const labor = valueOf(row, 'labor_fee');
    return !valueOf(row, 'name') && !valueOf(row, 'sale_price') && !valueOf(row, 'cost') && (labor === '' || labor === '0');
  }

  function inheritedCategory(container) {
    const rows = visibleRows(container);
    const select = rows.length ? categoryOf(rows[rows.length - 1]) : null;
    return select ? select.value : '';
  }

  function spreadCategory(container, fromRow) {
    const source = categoryOf(fromRow);
    if (!source) return;
    const rows = visibleRows(container);
    for (const row of rows.slice(rows.indexOf(fromRow) + 1)) {
      const select = categoryOf(row);
      if (!select || select.dataset.touched || !isBlank(row)) break;
      select.value = source.value;
    }
  }

  function init(doc) {
    const container = doc.getElementById('accessory-quick-rows');
    const template = doc.getElementById('accessory-quick-empty-row');
    const add = doc.getElementById('add-accessory-quick-row');
    const total = doc.querySelector('[name$="-TOTAL_FORMS"]');
    if (!container || !template || !add || !total) return;
    const max = Number(add.dataset.maxRows) || 100;
    const label = add.textContent;

    function refreshAdd() {
      const full = visibleRows(container).length >= max;
      add.disabled = full;
      add.textContent = full ? `已達 ${max} 列上限` : label;
    }

    function bindRow(row) {
      const select = categoryOf(row);
      if (select) {
        select.addEventListener('change', () => {
          select.dataset.touched = '1';
          spreadCategory(container, row);
        });
      }
      const remove = row.querySelector('[data-delete-row]');
      if (remove) {
        remove.addEventListener('click', () => {
          const deleteField = row.querySelector('[name$="-DELETE"]');
          if (deleteField) deleteField.checked = true;
          row.hidden = true;
          refreshAdd();
        });
      }
    }

    Array.from(container.querySelectorAll(ROW)).forEach(bindRow);
    add.addEventListener('click', () => {
      if (visibleRows(container).length >= max) return;
      const index = Number(total.value);
      const category = inheritedCategory(container);
      const wrapper = doc.createElement('div');
      wrapper.innerHTML = template.innerHTML.replaceAll('__prefix__', index).trim();
      const row = wrapper.firstElementChild;
      container.appendChild(row);
      total.value = String(index + 1);
      const select = categoryOf(row);
      if (select) select.value = category;
      bindRow(row);
      refreshAdd();
      const name = row.querySelector('[name$="-name"]');
      if (name) name.focus();
    });
    refreshAdd();
  }

  root.AccessoryQuickEntry = { visibleRows, inheritedCategory, spreadCategory, isBlank, init };
  if (root.document && root.document.getElementById('accessory-quick-rows')) init(root.document);
})(typeof window !== 'undefined' ? window : globalThis);
