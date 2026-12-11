import assert from "node:assert/strict";
import test from "node:test";
import { canReadReceipt, issueReceipt } from "./receipt-access.ts";

test("a receipt grant is scoped to the issuing credential, policy and request", () => {
  const grant = issueReceipt("fixture", "customer_support", "first");
  assert.ok(canReadReceipt("fixture", "customer_support", "first", grant));
  for (const args of [
    ["other", "customer_support", "first", grant],
    ["fixture", "internal_copilot", "first", grant],
    ["fixture", "customer_support", "second", grant],
    ["fixture", "customer_support", "first", grant.slice(1)],
    ["fixture", "customer_support", "first", ""],
  ]) assert.equal(canReadReceipt(...args), false);
});

test("a valid receipt grant expires after one hour", t => {
  t.mock.timers.enable({apis: ["Date"], now: 1800000000000});
  const grant = issueReceipt("fixture", "customer_support", "first");
  t.mock.timers.tick(3600000);
  assert.equal(canReadReceipt("fixture", "customer_support", "first", grant), false);
});
