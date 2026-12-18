import { applyReceipts, pendingCards } from "../src/features/pipelines/receipts.ts";
import test from "node:test";
import assert from "node:assert/strict";
import { setImmediate } from "node:timers/promises";
import {
  awaitingReceipt,
  liveEmit,
  onLive,
  pollVisible,
  setLiveConnected,
  setLiveConnection,
} from "../src/features/chats/polling.ts";

function browser(t) {
  const keys = ["document", "window", "navigator"];
  const originals = new Map(keys.map((k) => [k, Object.getOwnPropertyDescriptor(globalThis, k)]));
  const values = {
    document: Object.assign(new EventTarget(), { hidden: false }),
    window: new EventTarget(),
    navigator: { onLine: true },
  };
  for (const [key, value] of Object.entries(values))
    Object.defineProperty(globalThis, key, { value, configurable: true });
  t.after(() => {
    for (const [key, descriptor] of originals) {
      if (descriptor) Object.defineProperty(globalThis, key, descriptor);
      else delete globalThis[key];
    }
  });
  t.mock.timers.enable({ apis: ["setTimeout"] });
}

async function tick(t, ms) {
  t.mock.timers.tick(ms);
  await setImmediate();
  await setImmediate();
}

test("an announcement for this chat reloads it; others and bursts do not pile up", async (t) => {
  browser(t);
  let opened = 0,
    closed = 0;
  setLiveConnection(() => {
    opened++;
    return () => closed++;
  });
  let calls = 0;
  const stop = pollVisible(async () => void calls++, 3000, assert.fail, 0, {
    wants: (e) => e.c === 7,
    gap: 250,
  });
  await tick(t, 0);
  assert.equal(calls, 1);
  assert.equal(opened, 1, "the stream opens when a view listens");
  setLiveConnected(true); // also a "resync": one reload
  await tick(t, 250);
  assert.equal(calls, 2);

  liveEmit({ k: "m", c: 99 });
  await tick(t, 250);
  assert.equal(calls, 2, "another chat's message is ignored");

  liveEmit({ k: "m", c: 7 });
  liveEmit({ k: "m", c: 7 });
  liveEmit({ k: "m", c: 7 });
  await tick(t, 250);
  assert.equal(calls, 3, "a burst is one reload");

  await tick(t, 3000);
  assert.equal(calls, 3, "with the stream up, the 3 s poll is only a safety net");
  await tick(t, 60000);
  assert.equal(calls, 4);

  setLiveConnected(false); // stream lost: poll now and at the normal pace again
  await tick(t, 0);
  assert.equal(calls, 5);
  await tick(t, 3000);
  assert.equal(calls, 6);

  stop();
  assert.equal(closed, 1, "the stream closes when nothing listens");
});

test("listeners share one stream", (t) => {
  let opened = 0;
  setLiveConnection(() => {
    opened++;
    return () => undefined;
  });
  const a = onLive(() => undefined);
  const b = onLive(() => undefined);
  assert.equal(opened, 1);
  a();
  b();
});


test("a failed read retries at the normal interval even on a live stream", async (t) => {
  browser(t);
  setLiveConnected(true);
  let calls = 0;
  const stop = pollVisible(async () => {
    if (++calls === 1) throw new Error("timeout");
  }, 3000, () => undefined, 0, { wants: () => true });
  t.after(stop);
  await tick(t, 0);
  await tick(t, 2999);
  assert.equal(calls, 1);
  await tick(t, 1);
  assert.equal(calls, 2);
  await tick(t, 3000);
  assert.equal(calls, 2);
});

test("pending replies recheck without a live event and old clocks expire", async (t) => {
  browser(t);
  const now = Date.now();
  const message = { at: new Date(now).toISOString(), direction: "out", status: "queued" };
  assert.equal(awaitingReceipt([message], now), true);
  assert.equal(awaitingReceipt([message], now + 60001), false);
  assert.equal(awaitingReceipt([{ ...message, status: "read" }], now), false);
  let calls = 0;
  setLiveConnection(() => () => {});
  setLiveConnected(true);
  const stop = pollVisible(async () => void calls++, 3000, assert.fail, 2000, {
    confirming: true,
    wants: () => false,
  });
  await tick(t, 2000);
  await tick(t, 3000);
  assert.equal(calls, 2);
  stop();
});

test("board receipts only replace the matching clock, never a newer message or a read tick", () => {
  const now = Date.now();
  const card = (id, status, age = 0) => ({
    last: { id, status, direction: "out", at: new Date(now - age).toISOString() },
  });
  const cards = [card(3, "sending"), card(4, "read"), card(5, "queued", 180000)];
  const board = { stages: [{ cards }] };
  assert.deepEqual(pendingCards(board, now), [3]);
  assert.equal(applyReceipts(board, [{ id: 2, status: "sent" }, { id: 4, status: "sent" }]), board);
  const next = applyReceipts(board, [{ id: 3, status: "delivered" }]);
  assert.equal(next.stages[0].cards[0].last.status, "delivered");
  assert.equal(next.stages[0].cards[1], cards[1]);
  assert.deepEqual(pendingCards(next, now), []);
});
