import { useEffect, useRef, useState } from "react";
import { Bell, BellRing, UserPlus } from "lucide-react";
import { useAuth } from "@/context/AuthContext";
import { ConversationDialog } from "@/features/chats/ConversationDialog";
import { Avatar } from "@/features/chats/ConversationList";
import { CHANNEL_LABEL, ago, displayName, previewOf } from "@/features/chats/format";
import { useNotifications } from "./useNotifications";

function Switch({ on, label, onChange }: { on: boolean; label: string; onChange: (v: boolean) => void }) {
  return (
    <label className="flex cursor-pointer items-center justify-between gap-3 text-sm">
      {label}
      <input
        type="checkbox"
        role="switch"
        checked={on}
        onChange={(e) => onChange(e.target.checked)}
        className="size-4 accent-[var(--color-primary,#0e8fa8)]"
      />
    </label>
  );
}

/** Bell of the top bar: new leads and messages, with a ringtone and optional browser alerts. */
export function NotificationBell() {
  const { user } = useAuth();
  const mayRead = !!user?.permissions.includes("wa:read");
  const { items, seen, unseen, prefs, setPrefs, markSeen, dismiss, clear } = useNotifications(
    user?.id,
    mayRead,
  );
  const [open, setOpen] = useState(false);
  const box = useRef<HTMLDivElement>(null);
  const [blocked, setBlocked] = useState(false);
  // The chat opens right here, over the page you are on: no reload, nothing lost.
  const [chatId, setChatId] = useState<number | null>(null);

  useEffect(() => {
    if (!open) return;
    const away = (e: MouseEvent) => !box.current?.contains(e.target as Node) && setOpen(false);
    const esc = (e: KeyboardEvent) => e.key === "Escape" && setOpen(false);
    document.addEventListener("mousedown", away);
    document.addEventListener("keydown", esc);
    return () => {
      document.removeEventListener("mousedown", away);
      document.removeEventListener("keydown", esc);
    };
  }, [open]);

  if (!mayRead) return null;

  const toggleDesktop = async (on: boolean) => {
    if (!on) return setPrefs({ ...prefs, desktop: false });
    if (!("Notification" in window)) return setBlocked(true);
    const answer = Notification.permission === "default" ? await Notification.requestPermission() : Notification.permission;
    setBlocked(answer !== "granted");
    setPrefs({ ...prefs, desktop: answer === "granted" });
  };

  const Icon = unseen ? BellRing : Bell;
  return (
    <div ref={box} className="relative">
      <button
        type="button"
        onClick={() => setOpen((v) => !v)}
        aria-label={unseen ? `Notificaciones, ${unseen} nuevas` : "Notificaciones"}
        aria-expanded={open}
        className="relative grid size-10 place-items-center rounded-xl hover:bg-slate-100"
      >
        <Icon size={20} className={unseen ? "text-primary" : "text-muted"} />
        {unseen > 0 && (
          <span className="absolute -right-0.5 -top-0.5 grid min-w-5 place-items-center rounded-full bg-rose-500 px-1 text-[11px] font-bold leading-5 text-white">
            {unseen > 9 ? "9+" : unseen}
          </span>
        )}
      </button>
      {open && (
        <div className="absolute right-0 z-40 mt-2 w-[22rem] max-w-[92vw] overflow-hidden rounded-2xl border border-line bg-white shadow-lg">
          <div className="flex items-center justify-between border-b border-line px-4 py-3">
            <h3 className="text-sm font-bold">Notificaciones</h3>
            <span className="flex gap-3">
              {unseen > 0 && (
                <button type="button" onClick={markSeen} className="whitespace-nowrap text-xs font-bold text-primary">
                  Marcar como vistas
                </button>
              )}
              {items.length > 0 && (
                <button type="button" onClick={clear} className="whitespace-nowrap text-xs font-bold text-muted hover:text-ink">
                  Borrar todo
                </button>
              )}
            </span>
          </div>
          <ul className="max-h-80 divide-y divide-slate-100 overflow-y-auto">
            {items.map((n) => (
              <li key={n.id}>
                <button
                  type="button"
                  onClick={() => {
                    dismiss(n.id);
                    setOpen(false);
                    setChatId(n.conversation_id);
                  }}
                  className={`flex w-full items-center gap-3 px-4 py-3 text-left hover:bg-slate-50 ${n.id > seen ? "bg-primary-soft/40" : ""}`}
                >
                  <Avatar name={n.name} phone={n.phone} channel={n.channel} src={n.avatar} size="size-9" />
                  <span className="min-w-0 flex-1">
                    <span className="flex items-center gap-1.5 truncate text-sm font-semibold">
                      {displayName({ name: n.name, phone: n.phone, channel: n.channel })}
                      {n.kind === "lead" && (
                        <span className="inline-flex shrink-0 items-center gap-1 rounded-full bg-emerald-100 px-2 py-0.5 text-[10px] font-bold text-emerald-700">
                          <UserPlus size={11} /> Nuevo lead
                        </span>
                      )}
                      {n.kind === "message" && n.free && (
                        <span className="shrink-0 rounded-full bg-amber-100 px-2 py-0.5 text-[10px] font-bold text-amber-800">
                          Sin asignar
                        </span>
                      )}
                    </span>
                    <span className="block truncate text-xs text-muted">
                      {CHANNEL_LABEL[n.channel]} · {n.last ? previewOf(n.last).text : "Mensaje nuevo"}
                    </span>
                  </span>
                  <span className="shrink-0 text-[11px] text-muted">{ago(n.at)}</span>
                </button>
              </li>
            ))}
            {!items.length && (
              <li className="px-4 py-8 text-center text-sm text-muted">
                Aquí verás a los leads y mensajes nuevos apenas lleguen. Se borran solos a los 3 días.
              </li>
            )}
          </ul>
          <div className="space-y-3 border-t border-line bg-slate-50 px-4 py-3">
            <Switch on={prefs.sound} label="Sonido al llegar un lead o mensaje" onChange={(sound) => setPrefs({ ...prefs, sound })} />
            <Switch on={prefs.desktop} label="Aviso del navegador (con la pestaña oculta)" onChange={(v) => void toggleDesktop(v)} />
            {blocked && (
              <p className="text-[11px] text-amber-700">
                El navegador no dio permiso. Actívalo en el candado de la barra de direcciones.
              </p>
            )}
          </div>
        </div>
      )}
      {chatId !== null && (
        <ConversationDialog
          key={chatId}
          conversationId={chatId}
          item={null}
          onClose={() => setChatId(null)}
          onChanged={() => undefined}
        />
      )}
    </div>
  );
}
