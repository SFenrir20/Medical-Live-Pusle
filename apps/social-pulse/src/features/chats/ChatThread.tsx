import { createOutbox } from "./outbox";
import { AttachmentPreview } from "./ChatImage";
import { cloudFiles, images, kindOf, validateAttachment } from "./attachments";
import { TemplateDialog } from "./TemplateDialog";
import { MessageMedia } from "./ChatMedia";
import { HistoryRecovery } from "./HistoryRecovery";
import {
  FormEvent,
  Fragment,
  KeyboardEvent,
  memo,
  useEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import {
  AlertTriangle,
  Archive,
  ArchiveRestore,
  ArrowLeft,
  Check,
  CheckCheck,
  Clock,
  FileQuestion,
  MailOpen,
  MoreVertical,
  Paperclip,
  MessageCircle,
  Search,
  Send,
  Smile,
  Zap,
  X,
} from "lucide-react";
import type {
  Channel,
  ConversationItem,
  CrmDetail,
  Message,
  QuickReply,
  Stage,
  Thread,
  WaStatus,
} from "./api";
import { Avatar } from "./ConversationList";
import {
  clock,
  dayLabel,
  dayOf,
  fullDate,
  nice,
  placeholderOf,
  RESULTS,
  stageOf,
  STAGES,
  STATUS_LABEL,
  CHANNEL_LABEL,
  displayName,
} from "./format";

const EMOJIS = [
  "😊",
  "🙂",
  "😉",
  "🙏",
  "👍",
  "👋",
  "😀",
  "😅",
  "❤️",
  "💙",
  "✨",
  "📅",
  "📍",
  "🕘",
  "✅",
  "📞",
  "🩺",
  "👩‍⚕️",
  "👨‍⚕️",
  "🙌",
  "😍",
  "🤝",
  "💬",
  "⭐",
];

function Ticks({ message }: { message: Message }) {
  if (message.direction !== "out") return null;
  const s = message.status;
  if (s === "read") return <CheckCheck size={14} className="text-[#53bdeb]" aria-label="Leído" />;
  if (s === "delivered")
    return <CheckCheck size={14} className="text-slate-400" aria-label="Entregado" />;
  if (s === "sent") return <Check size={14} className="text-slate-400" aria-label="Enviado" />;
  if (s === "unknown")
    return <AlertTriangle size={13} className="text-amber-600" aria-label="Sin confirmar" />;
  if (s === "blocked") return <X size={13} className="text-red-600" aria-label="No enviado" />;
  return <Clock size={12} className="text-slate-400" aria-label="En cola" />;
}

function timesTitle(m: Message): string {
  const lines = [`Estado: ${STATUS_LABEL[m.status] ?? m.status}`];
  if (m.sent_at) lines.push(`Enviado: ${fullDate(m.sent_at)}`);
  if (m.delivered_at) lines.push(`Entregado: ${fullDate(m.delivered_at)}`);
  if (m.read_at) lines.push(`Leído: ${fullDate(m.read_at)}`);
  if (m.sent_at || m.delivered_at || m.read_at)
    lines.push("Sin hora de origen se usa la hora en que se observó.");
  return lines.join("\n");
}

const PLACEHOLDER_AFTER_DAYS = 45;
const AUTHOR_COLORS = ["#00805f", "#7c3aed", "#c2410c", "#0369a1", "#be185d", "#4d7c0f"];
/** Each person who writes in the conversation keeps their own colour. */
function authorColor(m: Message): string {
  const key = m.author_id ?? m.author_kind;
  let hash = 0;
  for (const ch of key) hash = (hash * 31 + ch.charCodeAt(0)) >>> 0;
  return AUTHOR_COLORS[hash % AUTHOR_COLORS.length];
}

/** One bubble. Memoised: the thread refreshes every few seconds and only new messages redraw. */
const MessageRow = memo(function MessageRow({
  m,
  tail,
  label,
  day,
  unreadDivider,
  messengerName,
  messengerPhoto,
  channel = "whatsapp",
}: {
  m: Message;
  tail: boolean;
  /** Show who wrote it: first of a run, or a different person than the message before. */
  label: boolean;
  day: string | null;
  unreadDivider: boolean;
  messengerName?: string | null;
  messengerPhoto?: string | null;
  /** Network of the conversation: attachments of Messenger / Instagram are never downloaded. */
  channel?: Channel;
}) {
  const out = m.direction === "out";
  const holder = !m.media ? placeholderOf(m.body) : null;
  const caption = (
    m.media ? (/^\[(Imagen|Audio|Video|Documento|Sticker)\]$/.test(m.body) ? "" : m.body) : holder ? holder.caption : m.body
  ).trim();
  const old = Date.now() - new Date(m.at).getTime() > PLACEHOLDER_AFTER_DAYS * 86400000;
  const social = channel !== "whatsapp";
  const gone = !!holder && (social || m.media_unavailable || old);
  const bare = m.media?.kind === "sticker" && !caption;
  const time = (
    <span
      title={timesTitle(m)}
      className="float-right ml-3 mt-1.5 flex items-center gap-1 text-[11px] leading-none text-[#667781]"
    >
      {clock(m.at)} <Ticks message={m} />
    </span>
  );
  return (
    <Fragment>
      {day && (
        <span className="my-2 self-center rounded-lg bg-white/95 px-3 py-1 text-[11.5px] font-medium uppercase tracking-wide text-[#54656f] shadow-[0_1px_0.5px_rgba(11,20,26,.13)]">
          {day}
        </span>
      )}
      {unreadDivider && (
        <span className="my-2 self-stretch bg-white/70 py-1 text-center text-xs font-medium text-[#54656f]">
          Mensajes no leídos
        </span>
      )}
      <div className={messengerName !== undefined && !out ? "flex max-w-full items-end gap-2 self-start" : "contents"}>
        {messengerName !== undefined && !out && (
          <Avatar name={messengerName} phone={null} src={messengerPhoto} size="size-7" badge={false} channel="messenger" />
        )}
        <article
          className={`max-w-[85%] sm:max-w-[75%] ${tail ? "mt-2" : "mt-0.5"} ${out ? "self-end" : "self-start"} ${
            bare
              ? ""
              : `rounded-lg px-2.5 pb-1.5 pt-1.5 shadow-[0_1px_0.5px_rgba(11,20,26,.13)] ${
                  out ? "bg-[#d9fdd3]" : "bg-white"
                } ${tail ? (out ? "wa-tail-out rounded-tr-none" : "wa-tail-in rounded-tl-none") : ""}`
          }`}
        >
          {out && label && !bare && (
            <p className="mb-0.5 text-xs font-semibold" style={{ color: authorColor(m) }}>
              {m.author_kind === "agent"
                ? m.author_name || m.author_id
                : m.is_broadcast
                  ? "Difusión de Social Pulse"
                  : social
                    ? `Desde ${CHANNEL_LABEL[channel]} (fuera del CRM)`
                    : "Desde el teléfono"}
            </p>
          )}
          {m.quoted_body && (
            <blockquote className="mb-1 line-clamp-2 rounded border-l-2 border-primary bg-black/5 px-2 py-1 text-xs">
              {m.quoted_body}
            </blockquote>
          )}
          {m.template_preview?.reconstructed && (
            <p className="mb-1 text-xs text-muted">Vista de la plantilla guardada</p>
          )}
          {m.template_preview?.image_url && (
            <img src={m.template_preview.image_url} alt="Imagen de la plantilla" loading="lazy"
              className="mb-2 max-h-72 max-w-full rounded-md object-contain" />
          )}
          {m.media && (
            <div className={bare ? "" : "mb-1"}>
              <MessageMedia message={m} />
            </div>
          )}
          {holder && (
            <p className="flex items-center gap-2 py-1 text-[13px] italic text-[#667781]">
              <FileQuestion size={16} className="shrink-0" />
              {gone
                ? social
                  ? `${holder.label}: no se pudo copiar al CRM. Míralo en ${channel === "tiktok" ? "TikTok" : "Meta Business Suite"}.`
                  : `${holder.label} no disponible en el CRM. Pide que lo reenvíen.`
                : `Recuperando ${holder.label.toLowerCase()} de WhatsApp…`}
            </p>
          )}
          {caption ? (
            <p className="whitespace-pre-wrap break-words text-[14.2px] leading-[19px] text-[#111b21]">
              {caption}
              {time}
            </p>
          ) : (
            <div className={bare ? "mt-0.5 flex justify-end" : "flow-root"}>{time}</div>
          )}
          {!!m.template_preview?.buttons.length && (
            <ul aria-label="Opciones enviadas" className="clear-both mt-2 divide-y divide-line border-t border-line">
              {m.template_preview.buttons.map((button, i) => (
                <li key={i} className="py-1.5 text-center text-sm font-medium text-primary">{button}</li>
              ))}
            </ul>
          )}
          {m.status !== "sent" &&
            m.status !== "delivered" &&
            m.status !== "read" &&
            m.status !== "received" && (
              <p className="clear-both text-[11px] text-[#667781]">
                {STATUS_LABEL[m.status] ?? m.status}
              </p>
            )}
          {m.error && <p className="clear-both mt-1 text-xs text-amber-800">{m.error}</p>}
        </article>
      </div>
    </Fragment>
  );
});

function lima(value: string): string {
  return `${value}:00-05:00`; // a datetime-local value is read as Lima time
}

export function ChatThread({
  item,
  detail,
  thread,
  status,
  canSend,
  quickReplies,
  busy,
  before,
  onOlder,
  onNewest,
  onBack,
  onFicha,
  scheduleSignal,
  onClaim,
  onStage,
  onResult,
  onArchive,
  onUnread,
  onSend,
  onTemplate,
  onSchedule,
}: {
  /** The row of the list: names the conversation while its file is still loading. */
  item: ConversationItem | null;
  detail: CrmDetail | null;
  thread: Thread | null;
  status: WaStatus;
  canSend: boolean;
  quickReplies: QuickReply[];
  busy: boolean;
  before: number | null;
  onOlder: (id: number) => void;
  onNewest: () => void;
  onBack: () => void;
  onFicha: () => void;
  scheduleSignal: number;
  onClaim: () => void;
  onStage: (stage: Stage) => void;
  onResult: (value: string) => void;
  onArchive: () => void;
  onUnread: () => void;
  onSend: (text: string, file?: File) => Promise<boolean>;
  onTemplate?: (templateId: string, variables: string[]) => Promise<boolean>;
  onSchedule: (text: string, sendAt: string) => Promise<boolean>;
}) {
  const [actionsOpen, setActionsOpen] = useState(false);
  const [templateOpen, setTemplateOpen] = useState(false);
  const [draft, setDraft] = useState("");
  const [outbox] = useState(createOutbox);
  const [pending, setPending] = useState<{ text: string; file?: File }[]>([]);
  const [unsent, setUnsent] = useState<string[]>([]);
  const sending = pending.length > 0;
  useEffect(() => {
    if (!sending && !unsent.length) return;
    const warn = (event: BeforeUnloadEvent) => {
      event.preventDefault();
      event.returnValue = true;
    };
    window.addEventListener("beforeunload", warn);
    return () => window.removeEventListener("beforeunload", warn);
  }, [sending, unsent.length]);
  const [unconfirmed, setUnconfirmed] = useState("");
  const [attachment, setAttachment] = useState<File | undefined>();
  const [fileError, setFileError] = useState("");
  const fileInput = useRef<HTMLInputElement>(null);
  const [popover, setPopover] = useState<"replies" | "emoji" | "schedule" | null>(null);
  const [searching, setSearching] = useState(false);
  const [needle, setNeedle] = useState("");
  const [when, setWhen] = useState("");
  const list = useRef<HTMLDivElement>(null);
  const follow = useRef(true);

  const head: ConversationItem | null = detail ?? item;
  const conversationId = head?.id;
  const [unreadAtOpen, setUnreadAtOpen] = useState<number | null>(null);
  useEffect(() => {
    if (detail && unreadAtOpen === null) setUnreadAtOpen(detail.unread);
  }, [detail, unreadAtOpen]);
  useEffect(() => {
    if (scheduleSignal > 0) setPopover("schedule");
  }, [scheduleSignal]);
  useEffect(() => {
    setDraft("");
    setAttachment(undefined);
    setFileError("");
    setUnconfirmed("");
    setPopover(null);
    setSearching(false);
    setNeedle("");
    follow.current = true;
  }, [conversationId]);
  useEffect(() => {
    if (!before && follow.current && list.current)
      list.current.scrollTop = list.current.scrollHeight;
  }, [thread?.messages.length, conversationId, before, pending.length]);

  const messages = useMemo(() => {
    const all = thread?.messages ?? [];
    return needle.trim()
      ? all.filter((m) => m.body.toLowerCase().includes(needle.trim().toLowerCase()))
      : all;
  }, [thread?.messages, needle]);

  const shortcutMatches = useMemo(() => {
    if (!draft.startsWith("/") || draft.includes(" ")) return [];
    const typed = draft.slice(1).toLowerCase();
    return quickReplies.filter((r) => r.shortcut.startsWith(typed)).slice(0, 5);
  }, [draft, quickReplies]);

  // Where the "unread" line goes: before the oldest inbound message that was unread on opening.
  const dividerAt = useMemo(() => {
    if (!unreadAtOpen) return -1;
    let seen = 0;
    for (let i = messages.length - 1; i >= 0; i--)
      if (messages[i].direction === "in" && ++seen === unreadAtOpen) return i;
    return -1;
  }, [messages, unreadAtOpen]);

  if (!head)
    return (
      <section className="grid min-h-0 place-items-center bg-[#f0f2f5] p-8 text-center text-muted">
        <div>
          <MessageCircle className="mx-auto mb-3" />
          Selecciona una conversación o abre el número de un contacto.
        </div>
      </section>
    );

  const own = head.is_mine;
  const isWhatsapp = !head.channel || head.channel === "whatsapp";
  // With the official API as the sender, the linked device (and its state) no longer matters.
  const cloud = status.cloud ?? thread?.cloud;
  const cloudMode = isWhatsapp && cloud?.send_via === "cloud";
  const connected = cloudMode
    ? !!cloud?.configured
    : status.state === "connected" && status.sync_ok !== false;
  const platformReady = isWhatsapp || !!status.dm?.[head.channel as "messenger" | "instagram"];
  // Meta only lets a page answer within 24 hours of the person's last message.
  const lastIn = [...(thread?.messages ?? [])].reverse().find((m) => m.direction === "in");
  const windowClosed =
    !!thread && (!isWhatsapp || cloudMode) &&
    (!lastIn || Date.now() - new Date(lastIn.at).getTime() > 24 * 3600 * 1000);
  const answerable = !!thread && platformReady && !windowClosed;
  const canWrite = canSend && own && answerable && (!isWhatsapp || connected);
  const attachedAudio = attachment && kindOf(attachment) === "audio";
  const captionError = cloudMode && attachment && draft.trim()
    ? attachedAudio ? "Envía el audio y el texto por separado."
      : draft.trim().length > 1024 ? "Acorta el texto del archivo a 1024 caracteres." : ""
    : "";
  const canTemplate = canSend && own && !!thread && cloudMode && connected && !!onTemplate;
  const stage = stageOf(head.stage);
  const fill = (text: string) =>
    text.replace(
      /\{\{\s*nombre\s*(?:\|([^}]*))?\}\}/g,
      (_, fallback) => head.name || (fallback ?? "").trim(),
    );

  const submit = async (event?: FormEvent) => {
    event?.preventDefault();
    const text = draft.trim();
    if (captionError || (!text && !attachment) || !canWrite || (busy && !outbox.active) ||
        (outbox.active && attachment)) return;
    setDraft("");
    follow.current = true;
    await outbox.submit({ text, file: attachment }, async (body, file) => {
      const ok = await onSend(body, file);
      if (ok) {
        if (file) setAttachment(undefined);
        setUnconfirmed((old) => old === body ? "" : old);
      }
      return ok;
    }, setPending, (first, rest) => {
      setDraft((current) => current || first.text);
      setUnconfirmed(first.text);
      setUnsent((old) => [...old, ...rest.map((item) => item.text)]);
    });
  };
  const key = (event: KeyboardEvent<HTMLTextAreaElement>) => {
    if (event.key === "Enter" && !event.shiftKey) {
      event.preventDefault();
      void submit();
    }
  };
  const insert = (text: string) => {
    setDraft(
      (current) =>
        (current.startsWith("/") && !current.includes(" ") ? "" : current ? current + " " : "") +
        text,
    );
    setPopover(null);
  };
  const plan = async () => {
    if (attachment) {
      setFileError("Envía el archivo desde el chat. Solo se puede programar texto.");
      return;
    }
    const text = draft.trim();
    if (!text || !when) return;
    if (await onSchedule(text, lima(when))) {
      setDraft("");
      setWhen("");
      setPopover(null);
    }
  };
  const defaultWhen = () => {
    const d = new Date(Date.now() + 3600_000);
    const local = new Date(d.getTime() - 5 * 3600_000).toISOString().slice(0, 16);
    return local;
  };

  return (
    <section className="flex min-h-0 min-w-0 flex-col bg-white">
      <header className="flex flex-wrap items-center gap-3 border-b border-line bg-[#f0f2f5] px-4 py-2.5">
        <button
          type="button"
          onClick={onBack}
          className="rounded-lg p-1 text-muted hover:bg-slate-200 md:hidden"
          aria-label="Volver a la lista"
        >
          <ArrowLeft size={18} />
        </button>
        <Avatar name={head.name} phone={head.phone} size="size-10" channel={head.channel} src={head.avatar} />
        <div className="min-w-0 flex-1">
          <h2 className="truncate text-[15px] font-semibold text-[#111b21]">{displayName(head)}</h2>
          <p className="flex items-center gap-1.5 truncate text-xs text-[#667781]">
            <span className="truncate">
              {nice(head.phone) || CHANNEL_LABEL[head.channel ?? "whatsapp"]} ·{" "}
              {head.is_mine
                ? "Es tuyo"
                : head.advisor_name
                  ? `Lo atiende ${head.advisor_name}`
                  : "Sin asignar"}
            </span>
            <span
              className={`hidden shrink-0 rounded-full px-2 py-0.5 text-[10px] font-semibold sm:inline ${stage.chip}`}
            >
              {stage.label}
            </span>
          </p>
        </div>
        <button
          type="button"
          onClick={onFicha}
          className="rounded-xl border border-line bg-white px-3 py-2 text-xs font-bold text-muted hover:bg-slate-50 min-[68.75rem]:hidden"
        >
          Ficha
        </button>
        {canSend && !head.advisor_id && (
          <button
            type="button"
            onClick={onClaim}
            disabled={busy}
            className="rounded-xl bg-primary px-4 py-2 text-sm font-bold text-white disabled:opacity-50"
          >
            Tomar contacto
          </button>
        )}
        {head.archived && (
          <span className="ml-auto rounded-full bg-slate-200 px-2 py-1 text-[10px] font-semibold text-slate-600">
            Archivada
          </span>
        )}
        <button
          type="button"
          aria-label="Opciones de conversación"
          aria-expanded={actionsOpen}
          onClick={() => setActionsOpen(!actionsOpen)}
          className={`rounded-xl border border-line bg-white p-2 text-muted ${head.archived ? "" : "ml-auto"}`}
        >
          <MoreVertical size={15} />
        </button>
      </header>

      {actionsOpen && (
        <div className="flex flex-wrap items-center gap-2 border-b border-line px-4 py-2.5">
          <HistoryRecovery key={head.id} id={head.id} connected={status.state === "connected"} />
          <select
            aria-label="Etapa del contacto"
            value={head.stage}
            disabled={!detail?.can_edit || busy}
            onChange={(e) => onStage(e.target.value as Stage)}
            className="rounded-lg border border-line bg-white px-3 py-1.5 text-sm font-semibold disabled:opacity-60"
          >
            {STAGES.map((s) => (
              <option key={s.value} value={s.value}>
                {s.label}
              </option>
            ))}
          </select>
          <select
            aria-label="Resultado"
            value={head.result ?? ""}
            disabled={!detail?.can_edit || busy}
            onChange={(e) => onResult(e.target.value)}
            className="rounded-lg border border-line bg-white px-3 py-1.5 text-sm text-muted disabled:opacity-60"
          >
            <option value="">Marcar resultado</option>
            {RESULTS.map((r) => (
              <option key={r.value} value={r.value}>
                {r.label}
              </option>
            ))}
          </select>
          <span className="ml-auto flex items-center gap-1.5">
            <button
              type="button"
              title="Marcar como no leído"
              aria-label="Marcar como no leído"
              disabled={!detail?.can_edit || busy}
              onClick={onUnread}
              className="grid size-9 place-items-center rounded-lg border border-line hover:bg-slate-50 disabled:opacity-40"
            >
              <MailOpen size={16} />
            </button>
            <button
              type="button"
              title={head.archived ? "Desarchivar" : "Archivar"}
              aria-label={head.archived ? "Desarchivar" : "Archivar"}
              disabled={!detail?.can_edit || busy}
              onClick={onArchive}
              className="grid size-9 place-items-center rounded-lg border border-line hover:bg-slate-50 disabled:opacity-40"
            >
              {head.archived ? <ArchiveRestore size={16} /> : <Archive size={16} />}
            </button>
            <button
              type="button"
              title="Buscar en la conversación"
              aria-label="Buscar en la conversación"
              onClick={() => {
                setSearching((v) => !v);
                setNeedle("");
              }}
              className={`grid size-9 place-items-center rounded-lg border border-line hover:bg-slate-50 ${searching ? "bg-primary-soft text-primary" : ""}`}
            >
              <Search size={16} />
            </button>
          </span>
          {searching && (
            <input
              autoFocus
              value={needle}
              onChange={(e) => setNeedle(e.target.value)}
              placeholder="Buscar en esta conversación"
              className="w-full rounded-lg border border-line px-3 py-1.5 text-sm outline-none focus:border-primary"
            />
          )}
        </div>
      )}

      <div
        ref={list}
        onScroll={(e) => {
          const el = e.currentTarget;
          follow.current = el.scrollHeight - el.scrollTop - el.clientHeight < 80;
        }}
        className="wa-wallpaper flex min-h-0 flex-1 flex-col overflow-y-auto px-4 py-3 sm:px-[7%]"
      >
        <div className="flex justify-between text-xs font-semibold text-primary">
          {thread?.has_more && thread.messages[0] && (
            <button type="button" onClick={() => onOlder(thread.messages[0].id)}>
              Mensajes anteriores
            </button>
          )}
          {before && (
            <button type="button" onClick={onNewest}>
              Volver a recientes
            </button>
          )}
        </div>
        {thread && !messages.length && (
          <p className="m-auto max-w-sm rounded-xl bg-white/80 p-4 text-center text-sm text-muted">
            {needle
              ? "Ningún mensaje coincide."
              : "Sin mensajes registrados. La sincronización comienza al vincular; no importa todo el historial anterior."}
          </p>
        )}
        {!thread && (
          <p className="m-auto rounded-lg bg-white/90 px-4 py-2 text-sm text-[#54656f] shadow-sm">
            Cargando mensajes…
          </p>
        )}
        {messages.map((m, i) => {
          const prev = messages[i - 1];
          const newDay = !prev || dayOf(prev.at) !== dayOf(m.at);
          return (
            <MessageRow
              key={m.id}
              m={m}
              day={newDay ? dayLabel(m.at) : null}
              tail={newDay || prev.direction !== m.direction}
              label={
                newDay ||
                prev.direction !== m.direction ||
                prev.author_id !== m.author_id ||
                prev.author_kind !== m.author_kind
              }
              unreadDivider={i === dividerAt}
              messengerName={head.channel === "messenger" ? head.name ?? null : undefined}
              channel={head.channel ?? "whatsapp"}
              messengerPhoto={head.avatar}
            />
          );
        })}
        {pending.map((reply, index) => (
          <div key={index} className="mt-1 max-w-[85%] shrink-0 self-end rounded-xl bg-[#dcf8c6] px-3 py-2 text-sm shadow-sm">
            <div className="whitespace-pre-wrap break-words [overflow-wrap:anywhere]">{reply.file?.name ?? reply.text}</div>
            <div role="status" className="mt-1 flex items-center justify-end gap-1 text-xs text-muted">
              <Clock size={12} /> {index === 0 ? "Enviando…" : "En espera"}
            </div>
          </div>
        ))}
      </div>

      <div className="relative border-t border-line bg-[#f0f2f5] p-2.5">
        {!canSend && (
          <p className="px-2 pb-2 text-xs text-muted">Tu rol solo revisa las conversaciones.</p>
        )}
        {canSend && !own && (
          <p className="px-2 pb-2 text-xs text-muted">
            {head.advisor_id
              ? `Lo atiende ${head.advisor_name ?? "otra persona"}: un supervisor puede reasignarlo.`
              : "Toma el contacto para responder."}
          </p>
        )}
        {canSend && own && !isWhatsapp && !platformReady && (
          <p className="px-2 pb-2 text-xs text-amber-800">
            Responder por {CHANNEL_LABEL[head.channel ?? "whatsapp"]} no está configurado en el
            servidor: por ahora se lee aquí. Respóndele desde la app de la plataforma.
          </p>
        )}
        {canSend && own && !isWhatsapp && platformReady && windowClosed && (
          <p className="px-2 pb-2 text-xs text-amber-800">
            Pasaron más de 24 horas desde el último mensaje de la persona: Meta ya no permite
            responderle desde aquí.
          </p>
        )}
        {canSend && own && cloudMode && connected && windowClosed && (
          <div className="flex flex-wrap items-center gap-3 px-2 pb-2 text-xs text-amber-800">
            <span>
              Pasaron más de 24 horas desde el último mensaje de la persona: solo se puede enviar
              una plantilla aprobada.
            </span>
            <button
              type="button"
              onClick={() => setTemplateOpen(true)}
              className="rounded-lg bg-[#00a884] px-3 py-1.5 font-bold text-white"
            >
              Enviar plantilla
            </button>
          </div>
        )}
        {canSend && own && isWhatsapp && !connected && (
          <p className="px-2 pb-2 text-xs text-amber-800">
            {status.state === "connecting"
              ? "Verificando la conexión de WhatsApp…"
              : status.state === "check_failed"
                ? "No se pudo verificar WhatsApp. Reintentando…"
                : cloudMode
                  ? "La API oficial de WhatsApp no está configurada en el servidor: no se puede enviar ahora."
                  : "WhatsApp no está conectado o la sincronización no está al día: no se puede enviar ahora."}
          </p>
        )}

        {popover === "replies" && (
          <div className="absolute bottom-full left-3 z-10 mb-2 max-h-72 w-[min(22rem,90%)] overflow-y-auto rounded-2xl border border-line bg-white p-2 shadow-xl">
            <p className="px-2 py-1 text-[11px] font-bold uppercase tracking-wide text-muted">
              Mensajes pregrabados
            </p>
            {quickReplies.map((r) => (
              <button
                key={r.id}
                type="button"
                onClick={() => insert(fill(r.body))}
                className="block w-full rounded-xl p-2 text-left hover:bg-slate-50"
              >
                <span className="flex items-center gap-2 text-sm font-semibold">
                  {r.title}
                  <code className="rounded bg-slate-100 px-1.5 text-[11px] font-normal text-muted">
                    /{r.shortcut}
                  </code>
                </span>
                <span className="line-clamp-2 text-xs text-muted">{r.body}</span>
              </button>
            ))}
            {!quickReplies.length && (
              <p className="p-3 text-sm text-muted">
                Todavía no hay mensajes pregrabados. Un supervisor los crea en el CRM.
              </p>
            )}
          </div>
        )}
        {popover === "emoji" && (
          <div className="absolute bottom-full left-3 z-10 mb-2 grid w-64 grid-cols-6 gap-1 rounded-2xl border border-line bg-white p-2 shadow-xl">
            {EMOJIS.map((e) => (
              <button
                key={e}
                type="button"
                onClick={() => {
                  setDraft((d) => d + e);
                  setPopover(null);
                }}
                className="rounded-lg p-1.5 text-xl hover:bg-slate-100"
              >
                {e}
              </button>
            ))}
          </div>
        )}
        {popover === "schedule" && (
          <div className="absolute bottom-full right-3 z-10 mb-2 w-72 space-y-2 rounded-2xl border border-line bg-white p-3 shadow-xl">
            <p className="text-sm font-bold">Programar este mensaje</p>
            <p className="text-xs text-muted">
              Sale solo a la hora indicada (hora de Lima), si el contacto sigue siendo tuyo. Puedes
              cancelarlo desde la ficha.
            </p>
            <input
              type="datetime-local"
              className="w-full rounded-lg border border-line px-3 py-2 text-sm"
              min={defaultWhen().slice(0, 16)}
              value={when || defaultWhen()}
              onChange={(e) => setWhen(e.target.value)}
            />
            <button
              type="button"
              disabled={!draft.trim() || busy || !canWrite}
              onClick={() => void plan()}
              className="w-full rounded-xl bg-primary px-3 py-2 text-sm font-bold text-white disabled:opacity-50"
            >
              Programar
            </button>
            {!draft.trim() && <p className="text-[11px] text-muted">Escribe primero el mensaje.</p>}
          </div>
        )}
        {shortcutMatches.length > 0 && (
          <div className="absolute bottom-full left-3 z-10 mb-2 w-[min(22rem,90%)] rounded-2xl border border-line bg-white p-1 shadow-xl">
            {shortcutMatches.map((r) => (
              <button
                key={r.id}
                type="button"
                onClick={() => insert(fill(r.body))}
                className="block w-full rounded-xl p-2 text-left hover:bg-slate-50"
              >
                <span className="text-sm font-semibold">/{r.shortcut}</span>{" "}
                <span className="text-xs text-muted">{r.title}</span>
              </button>
            ))}
          </div>
        )}

        {unsent.map((body, index) => (
          <div key={index} className="mb-2 rounded-lg bg-amber-50 p-2 text-xs text-amber-900">
            <button type="button" className="float-right underline" disabled={!!draft || busy}
              onClick={() => {
                setDraft(body);
                setUnsent((old) => old.filter((_, i) => i !== index));
              }}>Recuperar borrador</button>
            No enviado
            <p className="max-h-20 overflow-auto whitespace-pre-wrap break-words">{body}</p>
          </div>
        ))}
        {unconfirmed && unconfirmed !== draft.trim() && (
          <div className="mb-2 rounded-lg bg-amber-50 p-2 text-xs text-amber-900">
            <button type="button" className="float-right" onClick={() => setUnconfirmed("")} aria-label="Cerrar aviso de envío"><X size={14} /></button>
            Verifica el chat antes de reenviar este mensaje.
            <p className="max-h-20 select-text overflow-auto whitespace-pre-wrap break-words">{unconfirmed}</p>
          </div>
        )}
        {attachment && (
          <div className="mb-2 flex flex-wrap items-center gap-3">
            <AttachmentPreview file={attachment} />
            <span className="min-w-0 max-w-full truncate text-xs text-muted">{attachment.name}</span>
            <button
              type="button"
              disabled={busy}
              onClick={() => { setAttachment(undefined); setFileError(""); }}
              className="text-xs text-primary"
            >
              Quitar archivo
            </button>
          </div>
        )}
        {(fileError || captionError) && (
          <p role="alert" className="mb-2 text-xs text-red-700">
            {fileError || captionError}
          </p>
        )}
        <input
          ref={fileInput}
          type="file"
          accept={cloudMode ? cloudFiles : images}
          className="hidden"
          onChange={(e) => {
            const file = e.target.files?.[0];
            e.target.value = "";
            setFileError("");
            if (!file) return;
            const error = validateAttachment(file, cloudMode);
            if (error) {
              setFileError(error);
              return;
            }
            setAttachment(file);
            setPopover(null);
          }}
        />
        <form onSubmit={submit} className="flex items-end gap-1">
          <button
            type="button"
            title="Emojis"
            aria-label="Emojis"
            onClick={() => setPopover(popover === "emoji" ? null : "emoji")}
            className="grid size-10 shrink-0 place-items-center rounded-full text-[#54656f] hover:bg-slate-200"
          >
            <Smile size={20} />
          </button>
          <button
            type="button"
            title={cloudMode ? "Adjuntar imagen, video, audio o PDF" : "Adjuntar imagen"}
            aria-label={cloudMode ? "Adjuntar archivo" : "Adjuntar imagen"}
            disabled={!canWrite || busy || !isWhatsapp || sending || !!attachment}
            onClick={() => fileInput.current?.click()}
            className="grid size-10 shrink-0 place-items-center rounded-full text-[#54656f] hover:bg-slate-200 disabled:opacity-40"
          >
            <Paperclip size={20} />
          </button>
          <textarea
            aria-label="Mensaje de WhatsApp"
            rows={1}
            value={draft}
            maxLength={4000}
            disabled={!canWrite || (busy && (!sending || !!attachment))}
            onChange={(e) => setDraft(e.target.value)}
            onKeyDown={key}
            placeholder={
              canWrite
                ? "Escribe un mensaje (/ para respuestas rápidas)"
                : "No puedes escribir en esta conversación"
            }
            className="max-h-32 min-h-10 min-w-0 flex-1 resize-none rounded-lg border-0 bg-white px-4 py-2.5 text-[15px] outline-none disabled:opacity-60"
          />
          <button
            type="button"
            title="Mensajes pregrabados"
            aria-label="Mensajes pregrabados"
            onClick={() => setPopover(popover === "replies" ? null : "replies")}
            className="grid size-10 shrink-0 place-items-center rounded-full text-[#54656f] hover:bg-slate-200"
          >
            <Zap size={19} />
          </button>
          <button
            type="button"
            title="Programar envío"
            aria-label="Programar envío"
            disabled={!canWrite || !!attachment || !isWhatsapp}
            onClick={() => setPopover(popover === "schedule" ? null : "schedule")}
            className="grid size-10 shrink-0 place-items-center rounded-full text-[#54656f] hover:bg-slate-200 disabled:opacity-40"
          >
            <Clock size={19} />
          </button>
          <button
            disabled={!!captionError || (busy && !sending) || !canWrite || (!draft.trim() && !attachment) || (sending && !!attachment)}
            title="Enviar"
            aria-label="Enviar"
            className="grid size-10 shrink-0 place-items-center rounded-full bg-[#00a884] text-white disabled:opacity-40"
          >
            <Send size={18} />
          </button>
        </form>
        <p className="px-2 pt-1.5 text-[11px] text-[#667781]">
          {cloudMode
            ? "Durante 24 h puedes adjuntar JPG, PNG o WebP (5 MB), video MP4 H.264, audio o PDF (16 MB). Envía el audio sin texto."
            : isWhatsapp
              ? "Con el espejo puedes enviar texto e imágenes de hasta 8 MB."
              : `Por ${CHANNEL_LABEL[head.channel ?? "whatsapp"]} envías solo texto, hasta 24 horas después del último mensaje de la persona.`}
        </p>
      </div>
      {templateOpen && onTemplate && (
        <TemplateDialog
          name={head.name}
          onClose={() => setTemplateOpen(false)}
          onSend={onTemplate}
        />
      )}
    </section>
  );
}
