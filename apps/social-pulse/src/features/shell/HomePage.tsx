import { useEffect, useState } from "react";
import {
  ArrowRight,
  CalendarClock,
  Flame,
  Inbox,
  MessageCircle,
  Snowflake,
  Sun,
  Users,
} from "lucide-react";
import { useAuth } from "@/context/AuthContext";
import { chatApi, type ConversationItem, type HomeSummary, problem } from "@/features/chats/api";
import { ConversationDialog } from "@/features/chats/ConversationDialog";
import { Avatar } from "@/features/chats/ConversationList";
import { CHANNEL_LABEL, displayName } from "@/features/chats/format";
import { pollVisible } from "@/features/chats/polling";
import { AppNav } from "./AppNav";

const ROLE: Record<string, string> = {
  agente_ventas: "Agente",
  asesor: "Asesor",
  supervisor: "Supervisor",
  gerente: "Gerente",
  jefe_marketing: "Jefe de marketing",
  admin: "Administrador",
};

const number = (n: number | undefined) => (n === undefined ? "—" : n.toLocaleString("es-PE"));

function Stat({
  label,
  value,
  icon: Icon,
  hint,
  tone = "text-primary",
}: {
  label: string;
  value: number | undefined;
  icon: typeof Inbox;
  hint?: string;
  tone?: string;
}) {
  return (
    <div className="rounded-2xl border border-line bg-white p-5">
      <Icon size={19} className={tone} />
      <strong className="mt-3 block text-3xl tabular-nums">{number(value)}</strong>
      <p className="mt-1 text-sm text-muted">{label}</p>
      {hint && <p className="mt-0.5 text-[11px] text-muted">{hint}</p>}
    </div>
  );
}

/** Hot / warm / cold bar: how recently the contacts wrote to us. */
function Temperature({ data }: { data: HomeSummary }) {
  const { hot, warm, cold } = data.temperature;
  const total = Math.max(hot + warm + cold, 1);
  const rows = [
    { key: "hot", label: "Calientes", n: hot, icon: Flame, bar: "bg-rose-500", text: "text-rose-600",
      help: `Escribieron en los últimos ${data.thresholds.hot_days} días` },
    { key: "warm", label: "Tibios", n: warm, icon: Sun, bar: "bg-amber-400", text: "text-amber-600",
      help: `Entre ${data.thresholds.hot_days} y ${data.thresholds.cold_days} días sin escribir` },
    { key: "cold", label: "Fríos", n: cold, icon: Snowflake, bar: "bg-sky-500", text: "text-sky-600",
      help: `${data.thresholds.cold_days} días o más sin escribir` },
  ];
  return (
    <div className="rounded-2xl border border-line bg-white p-5">
      <h3 className="text-sm font-bold">Temperatura de tus contactos</h3>
      <div className="mt-4 flex h-3 overflow-hidden rounded-full bg-slate-100" aria-hidden>
        {rows.map((r) => (
          <span key={r.key} className={r.bar} style={{ width: `${(r.n / total) * 100}%` }} />
        ))}
      </div>
      <ul className="mt-4 grid gap-3 sm:grid-cols-3">
        {rows.map(({ key, label, n, icon: Icon, text, help }) => (
          <li key={key}>
            <span className={`flex items-center gap-1.5 text-sm font-semibold ${text}`}>
              <Icon size={15} /> {label}
            </span>
            <strong className="block text-2xl tabular-nums">{number(n)}</strong>
            <span className="text-[11px] text-muted">{help}</span>
          </li>
        ))}
      </ul>
    </div>
  );
}

/** Contacts that stopped answering: the agent opens the chat and can write or schedule a message. */
function FollowUp({
  data,
  onOpen,
}: {
  data: HomeSummary;
  onOpen: (item: ConversationItem) => void;
}) {
  const { items, total } = data.follow_up;
  return (
    <div className="overflow-hidden rounded-2xl border border-line bg-white">
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-line px-5 py-4">
        <div>
          <h3 className="text-sm font-bold">Contactos que dejaron de responder</h3>
          <p className="mt-0.5 text-xs text-muted">
            Ábrelos para escribirles o programarles un mensaje de seguimiento.
          </p>
        </div>
        {total > 0 && (
          <span className="rounded-full bg-sky-50 px-3 py-1 text-xs font-bold text-sky-700">
            {number(total)} en frío
          </span>
        )}
      </div>
      {!items.length ? (
        <p className="p-5 text-sm text-muted">
          Nadie se ha enfriado. Cuando un contacto pase {data.thresholds.cold_days} días sin
          escribir, aparecerá aquí.
        </p>
      ) : (
        <ul className="divide-y divide-slate-100">
          {items.map((item) => (
            <li key={item.id}>
              <button
                type="button"
                onClick={() => onOpen(item)}
                className="flex w-full items-center gap-4 px-5 py-4 text-left hover:bg-slate-50"
              >
                <Avatar
                  name={item.name}
                  phone={item.phone}
                  channel={item.channel}
                  src={item.avatar}
                  size="size-10"
                />
                <span className="min-w-0 flex-1">
                  <span className="block truncate text-sm font-semibold">{displayName(item)}</span>
                  <span className="mt-0.5 block truncate text-xs text-muted">
                    {item.never_answered
                      ? `Nunca respondió · ${item.silent_days} días desde que se creó`
                      : `No responde hace ${item.silent_days} días`}
                    {data.view === "team" && ` · ${item.advisor_name ?? "Sin asesor"}`}
                  </span>
                </span>
                <span className="shrink-0 rounded-lg bg-primary-soft px-3 py-1.5 text-xs font-bold text-primary">
                  Retomar
                </span>
              </button>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

function Team({ data }: { data: HomeSummary }) {
  return (
    <div className="overflow-hidden rounded-2xl border border-line bg-white">
      <div className="flex items-center justify-between border-b border-line px-5 py-4">
        <h3 className="text-sm font-bold">Carga del equipo</h3>
        <a href="/contactos" className="flex items-center gap-1 text-xs font-bold text-primary">
          Ver contactos <ArrowRight size={14} />
        </a>
      </div>
      {!data.people.length ? (
        <p className="p-5 text-sm text-muted">Todavía no hay conversaciones asignadas.</p>
      ) : (
        <table className="w-full text-left text-sm">
          <thead className="text-[11px] uppercase tracking-wide text-muted">
            <tr>
              <th className="px-5 py-2.5">Asesor</th>
              <th className="px-2 py-2.5 text-right">Chats</th>
              <th className="px-2 py-2.5 text-right">Sin responder</th>
              <th className="px-5 py-2.5 text-right">En frío</th>
            </tr>
          </thead>
          <tbody>
            {data.people.map((p) => (
              <tr key={p.advisor_id} className="border-t border-line">
                <td className="px-5 py-3 font-semibold">{p.name}</td>
                <td className="px-2 py-3 text-right tabular-nums">{number(p.conversations)}</td>
                <td
                  className={`px-2 py-3 text-right tabular-nums ${p.waiting ? "font-bold text-rose-600" : ""}`}
                >
                  {number(p.waiting)}
                </td>
                <td className="px-5 py-3 text-right tabular-nums text-sky-700">{number(p.cold)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </div>
  );
}

/** Operational home of the CRM, independent of the separate TikTok LIVE visor. */
export function HomePage() {
  const { user } = useAuth();
  const mayRead = !!user?.permissions.includes("wa:read");
  const [data, setData] = useState<HomeSummary | null>(null);
  const [error, setError] = useState("");
  const [revision, setRevision] = useState(0);
  const [selected, setSelected] = useState<ConversationItem | null>(null);

  useEffect(() => {
    if (!mayRead) return;
    return pollVisible(
      async (signal) => {
        const next = await chatApi.home(signal);
        if (signal.aborted) return;
        setData(next);
        setError("");
      },
      30000,
      (e) => setError(problem(e, "No se pudo actualizar el resumen.")),
      0,
      { wants: (event) => event.k === "m" || event.k === "r", gap: 30000 },
    );
  }, [mayRead, user?.id, revision]);

  const team = data?.view === "team";
  const channels = Object.entries(data?.channels ?? {}).filter(([, n]) => n > 0);

  return (
    <div className="min-h-screen bg-canvas text-ink">
      <AppNav />
      <main className="mx-auto max-w-6xl space-y-6 px-4 py-8 sm:px-6">
        <header className="flex flex-wrap items-end justify-between gap-4">
          <div>
            <p className="text-xs font-bold uppercase tracking-[0.2em] text-primary">
              {team ? "Vista del equipo" : "Tu día"}
              {user?.role && ROLE[user.role] ? ` · ${ROLE[user.role]}` : ""}
            </p>
            <h1 className="mt-1 text-3xl font-bold">Hola, {user?.name || "bienvenido"}</h1>
            <p className="mt-1 text-sm text-muted">
              {team
                ? "Cómo va la atención de todo el equipo y a quién hay que seguir."
                : "Tus conversaciones, a quién responder y a quién retomar hoy."}
            </p>
          </div>
          {mayRead && (
            <div className="flex flex-wrap gap-2">
              <a
                href="/embudos"
                className="inline-flex items-center gap-2 rounded-xl bg-primary px-5 py-3 text-sm font-bold text-white hover:bg-primary-dark"
              >
                Abrir embudos <ArrowRight size={17} />
              </a>
              {data?.can_broadcast && (
                <a
                  href="/tools"
                  className="inline-flex items-center gap-2 rounded-xl border border-line bg-white px-5 py-3 text-sm font-bold hover:border-primary"
                >
                  Difusiones y campañas
                </a>
              )}
            </div>
          )}
        </header>

        {!mayRead ? (
          <p className="rounded-2xl border border-line bg-white p-6 text-sm text-muted">
            Tu rol no tiene conversaciones asignadas. Usa el menú para entrar a tus módulos.
          </p>
        ) : (
          <>
            {error && (
              <div
                role="alert"
                className="flex flex-wrap items-center justify-between gap-3 rounded-xl bg-amber-50 p-4 text-sm text-amber-900"
              >
                <span>{error}</span>
                <button
                  type="button"
                  onClick={() => setRevision((v) => v + 1)}
                  className="font-bold underline"
                >
                  Reintentar
                </button>
              </div>
            )}

            <section
              aria-label="Resumen"
              className={`grid grid-cols-2 gap-3 ${team ? "lg:grid-cols-5" : "lg:grid-cols-4"}`}
            >
              <Stat
                label={team ? "Conversaciones activas" : "Mis conversaciones"}
                value={data?.totals.conversations}
                icon={MessageCircle}
              />
              <Stat
                label="Sin responder"
                value={data?.totals.waiting}
                icon={Inbox}
                tone="text-rose-500"
                hint="El último mensaje es del cliente"
              />
              <Stat label="No leídos" value={data?.totals.unread} icon={Inbox} />
              {team && (
                <Stat
                  label="Sin asignar"
                  value={data?.totals.unassigned}
                  icon={Users}
                  hint={data?.can_assign ? "Asígnalos desde Embudos" : undefined}
                />
              )}
              <Stat
                label="Citas hoy"
                value={data?.totals.appointments_today}
                icon={CalendarClock}
                hint={data ? `${number(data.totals.appointments_week)} en 7 días` : undefined}
              />
            </section>

            {data && <Temperature data={data} />}

            <section className={`grid gap-6 ${team ? "lg:grid-cols-5" : ""}`}>
              <div className={team ? "lg:col-span-3" : ""}>
                {data ? (
                  <FollowUp data={data} onOpen={setSelected} />
                ) : (
                  <p className="rounded-2xl border border-line bg-white p-5 text-sm text-muted">
                    {error ? "Resumen no disponible." : "Cargando…"}
                  </p>
                )}
              </div>
              {team && data && (
                <div className="lg:col-span-2">
                  <Team data={data} />
                </div>
              )}
            </section>

            {channels.length > 0 && (
              <p className="flex flex-wrap items-center gap-2 text-xs text-muted">
                Por canal:
                {channels.map(([key, n]) => (
                  <span key={key} className="rounded-full bg-white px-3 py-1 font-semibold ring-1 ring-line">
                    {(CHANNEL_LABEL as Record<string, string>)[key] ?? key} · {number(n)}
                  </span>
                ))}
              </p>
            )}
          </>
        )}
      </main>
      {mayRead && selected && (
        <ConversationDialog
          key={selected.id}
          conversationId={selected.id}
          item={selected}
          onClose={() => setSelected(null)}
          onChanged={() => setRevision((v) => v + 1)}
        />
      )}
    </div>
  );
}
