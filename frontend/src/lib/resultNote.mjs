const RES_RU = { win: "плюс", loss: "минус", draw: "ничья" };

// Why a trade row's result reads the way it does, when it is not simply its own prices.
export function resultNote(t) {
  const notes = [];
  if (t.result_source === "broker") notes.push("итог: сделка PO (брокер), своей цены закрытия нет");
  const fixed = t.result_guard || t.result_repair;
  if (fixed) notes.push(`итог пересчитан по ценам (было: ${RES_RU[fixed.was] || fixed.was})`);
  const b = t.broker_result;
  if (b && b.result && b.result !== t.result) notes.push(`брокер PO·${b.account === "real" ? "РЕАЛ" : "ДЕМО"}: ${RES_RU[b.result] || b.result} (своя цена сделки)`);
  return notes.join(" · ");
}
