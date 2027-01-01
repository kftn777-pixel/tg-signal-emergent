import test from "node:test";
import assert from "node:assert/strict";
import { resultNote } from "./resultNote.mjs";

test("01.01 BHDCNY row: own win by prices, the REAL deal's loss shown beside it", () => {
  const t = { result: "win", open_price: 18.29448, close_price: 18.29583, broker_result: { account: "real", result: "loss" } };
  assert.equal(resultNote(t), "брокер PO·РЕАЛ: минус (своя цена сделки)");
});

test("repaired and broker-settled rows are marked, consistent rows get no note", () => {
  assert.equal(resultNote({ result: "win", result_repair: { was: "loss" } }), "итог пересчитан по ценам (было: минус)");
  assert.equal(resultNote({ result: "loss", result_source: "broker" }), "итог: сделка PO (брокер), своей цены закрытия нет");
  assert.equal(resultNote({ result: "win", broker_result: { account: "demo", result: "win" } }), "");
  assert.equal(resultNote({ result: "loss" }), "");
});
