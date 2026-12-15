import test from "node:test";
import assert from "node:assert/strict";
import { createOutbox } from "../src/features/chats/outbox.ts";

test("a slow reply does not discard the next Enter or post out of sequence", async () => {
  const box = createOutbox();
  const first = Promise.withResolvers();
  const calls = [];
  let visible;
  const submit = (text) => box.submit({ text }, async (body) => {
    calls.push(body);
    return body === "a" ? first.promise : true;
  }, (items) => { visible = items.map((i) => i.text); }, assert.fail);
  const done = submit("a");
  await submit("b");
  await submit("c");
  assert.deepEqual(calls, ["a"]);
  assert.deepEqual(visible, ["a", "b", "c"]);
  first.resolve(true);
  await done;
  assert.deepEqual(calls, ["a", "b", "c"]);
  assert.deepEqual(visible, []);
  assert.equal(box.active, false);
});

test("an ambiguous failure stops the queue and returns all drafts without retry", async () => {
  const box = createOutbox();
  const first = Promise.withResolvers();
  const calls = [];
  let drafts;
  const submit = (text) => box.submit({ text }, (body) => {
    calls.push(body);
    return first.promise;
  }, () => {}, (failed, rest) => { drafts = [failed, ...rest].map((item) => item.text); });
  const done = submit("a");
  await submit("b");
  first.reject(new Error("timeout"));
  await done;
  assert.deepEqual(calls, ["a"]);
  assert.deepEqual(drafts, ["a", "b"]);
  assert.equal(box.active, false);
});
