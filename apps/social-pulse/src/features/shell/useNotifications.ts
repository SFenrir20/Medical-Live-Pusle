import { useCallback, useEffect, useRef, useState } from "react";
import { LIVE_SAFETY_NET, isLive, onLive } from "@/features/chats/polling";
import { chatApi, type Notice } from "@/features/chats/api";
import { CHANNEL_LABEL, displayName, previewOf } from "@/features/chats/format";

const EVERY = 12000;
const KEEP = 20;
const MAX_AGE_DAYS = 3;          // older notices leave the bell on their own

const fresh_ = (n: Notice) =>
  !n.at || Date.now() - new Date(n.at).getTime() < MAX_AGE_DAYS * 86400000;

type Stored = { cursor: number | null; items: Notice[]; seen: number };
export type Prefs = { sound: boolean; desktop: boolean };

const read = <T,>(key: string, fallback: T): T => {
  try {
    return { ...fallback, ...JSON.parse(localStorage.getItem(key) ?? "{}") };
  } catch {
    return fallback;
  }
};
const write = (key: string, value: unknown) => {
  try {
    localStorage.setItem(key, JSON.stringify(value));
  } catch {
    /* private mode: the bell still works for this visit */
  }
};

let audio: AudioContext | null = null;
/** A short two-note ringtone made with the browser itself, so there is no file to host. */
export function ring(kind: Notice["kind"] = "message") {
  try {
    audio ??= new AudioContext();
    if (audio.state === "suspended") void audio.resume();
    const notes = kind === "lead" ? [659, 880, 1175] : [880, 1175];
    notes.forEach((freq, i) => {
      const osc = audio!.createOscillator();
      const gain = audio!.createGain();
      const start = audio!.currentTime + i * 0.16;
      osc.type = "sine";
      osc.frequency.value = freq;
      gain.gain.setValueAtTime(0.0001, start);
      gain.gain.exponentialRampToValueAtTime(0.25, start + 0.02);
      gain.gain.exponentialRampToValueAtTime(0.0001, start + 0.3);
      osc.connect(gain).connect(audio!.destination);
      osc.start(start);
      osc.stop(start + 0.32);
    });
  } catch {
    /* the browser refused to play until the person interacts with the page */
  }
}

/** Polls what is new, rings for it and keeps the last ones for the bell (shared across pages). */
export function useNotifications(userId: string | undefined, enabled: boolean) {
  const storeKey = `lp.notices.${userId}`;
  const prefKey = `lp.notice-prefs.${userId}`;
  const [state, setState] = useState<Stored>(() => {
    const stored = read<Stored>(storeKey, { cursor: null, items: [], seen: 0 });
    return { ...stored, items: stored.items.filter(fresh_) };
  });
  const [prefs, setPrefsState] = useState<Prefs>(() => read(prefKey, { sound: true, desktop: false }));
  const live = useRef({ state, prefs });
  live.current = { state, prefs };

  const setPrefs = useCallback(
    (next: Prefs) => {
      setPrefsState(next);
      write(prefKey, next);
    },
    [prefKey],
  );

  useEffect(() => {
    if (!enabled || !userId) return;
    const controller = new AbortController();
    let busy = false;
    let lastRun = 0;
    let nudge: ReturnType<typeof setTimeout> | undefined;
    const check = async () => {
      if (busy || controller.signal.aborted || navigator.onLine === false) return;
      busy = true;
      lastRun = Date.now();
      try {
        const { state: before, prefs: wanted } = live.current;
        const data = await chatApi.notifications(before.cursor, controller.signal);
        if (controller.signal.aborted) return;
        const fresh = before.cursor === null ? [] : data.items;
        const items = [...data.items.slice().reverse(), ...before.items]
          .filter((n, i, all) => all.findIndex((m) => m.id === n.id) === i)
          .filter(fresh_)
          .slice(0, KEEP);
        const next: Stored = {
          cursor: data.last_id,
          items,
          // The first look only fills the list: it is history, not news.
          seen: before.cursor === null ? Math.max(0, ...items.map((n) => n.id)) : before.seen,
        };
        setState(next);
        write(storeKey, next);
        if (fresh.length) {
          const top = fresh.some((n) => n.kind === "lead") ? "lead" : "message";
          if (wanted.sound) ring(top);
          if (wanted.desktop && document.hidden && "Notification" in window && Notification.permission === "granted") {
            const n = fresh[fresh.length - 1];
            const who = displayName({ name: n.name, phone: n.phone, channel: n.channel });
            new Notification(n.kind === "lead" ? `Nuevo lead · ${who}` : `Mensaje de ${who}`, {
              body: n.last ? previewOf(n.last).text : CHANNEL_LABEL[n.channel],
              tag: `lp-${n.conversation_id}`,
            });
          }
        }
      } catch {
        /* a failed check is retried on the next tick */
      } finally {
        busy = false;
      }
    };
    void check();
    // With the real-time stream up the bell asks right after each new message (even with the tab
    // hidden, so it still rings) and the timer only checks now and then as a safety net.
    const timer = setInterval(() => {
      if (!isLive() || Date.now() - lastRun >= LIVE_SAFETY_NET) void check();
    }, EVERY);
    const stopLive = onLive((event) => {
      if (event.k !== "m" && event.k !== "resync") return;
      if (nudge !== undefined) return;
      nudge = setTimeout(() => {
        nudge = undefined;
        void check();
      }, 3000);
    });
    const wake = () => !document.hidden && void check();
    document.addEventListener("visibilitychange", wake);
    return () => {
      controller.abort();
      clearInterval(timer);
      clearTimeout(nudge);
      stopLive();
      document.removeEventListener("visibilitychange", wake);
    };
  }, [enabled, userId, storeKey]);

  const unseen = state.items.filter((n) => n.id > state.seen).length;

  // The tab title shows the count, so it is seen even from another window.
  useEffect(() => {
    const base = document.title.replace(/^\(\d+\)\s*/, "");
    document.title = unseen ? `(${unseen}) ${base}` : base;
    return () => {
      document.title = base;
    };
  }, [unseen]);

  const markSeen = useCallback(() => {
    const next = { ...live.current.state, seen: Math.max(0, ...live.current.state.items.map((n) => n.id)) };
    setState(next);
    write(storeKey, next);
  }, [storeKey]);

  const save = useCallback(
    (items: Notice[]) => {
      const next = { ...live.current.state, items };
      setState(next);
      write(storeKey, next);
    },
    [storeKey],
  );
  /** Opening a notice takes it out of the bell; "Borrar todo" empties it. New ones keep arriving. */
  const dismiss = useCallback(
    (id: number) => save(live.current.state.items.filter((n) => n.id !== id)),
    [save],
  );
  const clear = useCallback(() => save([]), [save]);

  return { items: state.items, seen: state.seen, unseen, prefs, setPrefs, markSeen, dismiss, clear };
}
