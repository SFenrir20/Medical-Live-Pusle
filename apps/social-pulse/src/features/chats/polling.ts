// ---- real time -------------------------------------------------------------------------------
// The registry lives here (no imports, so it runs in the Node tests); the network part, which opens
// the stream while someone listens, is services/live.ts and plugs itself in with `setLiveConnection`.

/** What the server announces: only a kind and a conversation id, never content.
 *  m = new message, s = message status (sent/delivered/read), c = conversation, p = funnel card,
 *  r = assignment, resync = reload everything,
 *  down = the stream stopped (poll normally again). */
export type LiveEvent = { k: string; c?: number | null };
type Listener = (event: LiveEvent) => void;

const hub = {
  listeners: new Set<Listener>(),
  connected: false,
  open: null as null | (() => () => void),
  close: undefined as undefined | (() => void),
};

/** True while the server is pushing changes: polling can then slow down to a safety net. */
export const isLive = () => hub.connected;

export function liveEmit(event: LiveEvent) {
  for (const listener of [...hub.listeners]) listener(event);
}

export function setLiveConnected(next: boolean) {
  if (hub.connected === next) return;
  hub.connected = next;
  liveEmit({ k: next ? "resync" : "down" });
}

export const liveListeners = () => hub.listeners.size;

/** services/live.ts registers how to open the stream; it returns how to close it. */
export function setLiveConnection(open: () => () => void) {
  hub.open = open;
  if (hub.listeners.size && !hub.close) hub.close = open();
}

/** One stream per tab, opened while something listens and closed when nothing does. */
export function onLive(listener: Listener): () => void {
  hub.listeners.add(listener);
  if (!hub.close && hub.open) hub.close = hub.open();
  return () => {
    hub.listeners.delete(listener);
    if (hub.listeners.size) return;
    hub.close?.();
    hub.close = undefined;
    hub.connected = false;
  };
}

/** With the real-time stream up, polling is only a safety net. */
export const LIVE_SAFETY_NET = 60000;

// A receipt notification can precede the POST response or be missed on reconnect.
// Recheck recent sends only, never replay a POST or poll old clock icons indefinitely.
export function awaitingReceipt(
  messages: readonly { status: string; direction: string; at: string }[] = [],
  now = Date.now(),
) {
  return messages.some((m) => m.direction === "out" &&
    (m.status === "queued" || m.status === "sending") &&
    Math.abs(now - Date.parse(m.at)) < 60000);
}

export type LiveOptions = {
  confirming?: boolean;
  /** Which announcements concern this view ("resync" always does). */
  wants: (event: LiveEvent) => boolean;
  /** Wait this long after an announcement, so a burst (a broadcast) becomes one reload. */
  gap?: number;
};

/** One request at a time; catch up on resume without accumulating background polls.
 *  With `live`, the view reloads when the server announces a change and otherwise polls rarely. */
export function pollVisible(
  work: (signal: AbortSignal) => Promise<void>,
  interval: number,
  onError: (error: unknown) => void,
  initialDelay = 0,
  live?: LiveOptions,
) {
  const page = document;
  const browser = window;
  const controller = new AbortController();
  let timer: ReturnType<typeof setTimeout>;
  let running = false;
  let catchUp = false;
  let nudge: ReturnType<typeof setTimeout> | undefined;
  const every = () => (live && !live.confirming && isLive() ? Math.max(interval, LIVE_SAFETY_NET) : interval);

  const poll = async () => {
    if (controller.signal.aborted) return;
    if (running) {
      catchUp = true;
      return;
    }
    running = true;
    let failed = false;
    try {
      if (!page.hidden && navigator.onLine !== false) await work(controller.signal);
    } catch (error) {
      failed = true;
      if (!controller.signal.aborted) onError(error);
    } finally {
      running = false;
      if (!controller.signal.aborted) {
        timer = setTimeout(poll, failed ? interval : catchUp ? 0 : every());
        catchUp = false;
      }
    }
  };
  const resume = () => {
    if (page.hidden || navigator.onLine === false) return;
    clearTimeout(timer);
    void poll();
  };
  page.addEventListener("visibilitychange", resume);
  browser.addEventListener("online", resume);
  browser.addEventListener("focus", resume);
  const stopLive = live
    ? onLive((event) => {
        if (event.k === "down") return resume(); // back to normal polling right away
        if (event.k !== "resync" && !live.wants(event)) return;
        if (nudge !== undefined) return;
        nudge = setTimeout(() => {
          nudge = undefined;
          resume();
        }, live.gap ?? 500);
      })
    : () => undefined;
  timer = setTimeout(poll, initialDelay);
  return () => {
    controller.abort();
    clearTimeout(timer);
    clearTimeout(nudge);
    stopLive();
    page.removeEventListener("visibilitychange", resume);
    browser.removeEventListener("online", resume);
    browser.removeEventListener("focus", resume);
  };
}
