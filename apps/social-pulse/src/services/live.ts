import {
  liveEmit,
  liveListeners,
  setLiveConnected,
  setLiveConnection,
  type LiveEvent,
} from "@/features/chats/polling";
import { API_BASE, currentToken } from "./api";

/** The network side of real time: one Server-Sent Events stream per tab (read with fetch, because
 *  EventSource cannot send the sign-in token). Imported once by AuthContext. */
let controller: AbortController | null = null;
let retryTimer: ReturnType<typeof setTimeout> | undefined;
let failures = 0;

async function run() {
  retryTimer = undefined;
  const mine = new AbortController();
  controller = mine;
  try {
    const token = await currentToken();
    if (!token) throw new Error("sin sesión");
    const response = await fetch(`${API_BASE}/live/stream`, {
      headers: { Authorization: `Bearer ${token}`, Accept: "text/event-stream" },
      signal: mine.signal,
      cache: "no-store",
    });
    if (!response.ok || !response.body) throw new Error(`HTTP ${response.status}`);
    const reader = response.body.pipeThrough(new TextDecoderStream()).getReader();
    let buffer = "";
    for (;;) {
      const { value, done } = await reader.read();
      if (done) break;
      buffer += value;
      let end: number;
      while ((end = buffer.indexOf("\n\n")) >= 0) {
        const block = buffer.slice(0, end);
        buffer = buffer.slice(end + 2);
        for (const line of block.split("\n")) {
          if (!line.startsWith("data: ")) continue;
          const event = JSON.parse(line.slice(6)) as LiveEvent & { live?: boolean };
          if (event.k === "hello") {
            failures = 0;
            setLiveConnected(!!event.live);
          } else if (event.k === "down") {
            setLiveConnected(false);
          } else {
            setLiveConnected(true);
            liveEmit(event);
          }
        }
      }
    }
  } catch {
    failures++;
  } finally {
    if (controller === mine) {
      controller = null;
      setLiveConnected(false);
      // The server ends each stream after a few minutes on purpose (fresh token): reconnect.
      if (liveListeners()) {
        const wait = failures ? Math.min(30000, 1000 * 2 ** Math.min(failures, 5)) : 0;
        retryTimer = setTimeout(() => void run(), wait);
      }
    }
  }
}

setLiveConnection(() => {
  if (!controller && retryTimer === undefined) void run();
  return () => {
    clearTimeout(retryTimer);
    retryTimer = undefined;
    const open = controller;
    controller = null;
    open?.abort();
  };
});
