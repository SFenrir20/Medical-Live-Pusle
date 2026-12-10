import { useEffect, useState } from "react";
import { ArrowRight, Funnel, Inbox, MessageCircle, Settings, Users, Wrench } from "lucide-react";
import { useAuth } from "@/context/AuthContext";
import { chatApi, type ConversationItem, type Counts, problem } from "@/features/chats/api";
import { ConversationDialog } from "@/features/chats/ConversationDialog";
import { displayName, previewOf, ago } from "@/features/chats/format";
import { pollVisible } from "@/features/chats/polling";
import { AppNav } from "./AppNav";

/** Operational home of the CRM, independent of the separate TikTok LIVE visor. */
export function HomePage() {
  const { user } = useAuth();
  const mayRead = !!user?.permissions.includes("wa:read");
  const mayTools =
    !!user?.screens.includes("marketing") && !!user?.permissions.includes("automation:read");
  const [counts, setCounts] = useState<Counts | null>(null);
  const [waiting, setWaiting] = useState<ConversationItem[]>([]);
  const [error, setError] = useState("");
  const [revision, setRevision] = useState(0);
  const [selected, setSelected] = useState<ConversationItem | null>(null);

  useEffect(() => {
    if (!mayRead) return;
    return pollVisible(
      async (signal) => {
        const data = await chatApi.conversations("waiting", "", 0, signal);
        if (signal.aborted) return;
        setCounts(data.counts);
        setWaiting(data.items.slice(0, 5));
        setError("");
      },
      15000,
      (e) => {
        setError(
          problem(e, "No se pudo actualizar el resumen. Puedes seguir entrando a los módulos."),
        );
        setCounts(null);
        setWaiting([]);
      },
    );
  }, [mayRead, user?.id, revision]);

  const modules = [
    ...(mayRead
      ? [
          {
            href: "/embudos",
            title: "Embudos",
            text: "Atiende conversaciones y sigue cada contacto hasta su próxima etapa.",
            icon: Funnel,
          },
          {
            href: "/contactos",
            title: "Contactos",
            text: "Consulta tu base de contactos, sus responsables y su seguimiento.",
            icon: Users,
          },
        ]
      : []),
    ...(mayTools
      ? [
          {
            href: "/tools",
            title: "Tools",
            text: "Configura respuestas, campañas y automatizaciones para tu equipo.",
            icon: Wrench,
          },
        ]
      : []),
    {
      href: "/ajustes",
      title: "Ajustes",
      text: "Revisa tu cuenta y las opciones disponibles para tu rol.",
      icon: Settings,
    },
  ];

  return (
    <div className="min-h-screen bg-canvas text-ink">
      <AppNav />
      <main className="mx-auto max-w-7xl space-y-8 px-4 py-8 sm:px-6 sm:py-10">
        <section className="rounded-3xl bg-[#0e2935] p-6 text-white sm:p-9">
          <p className="text-xs font-bold uppercase tracking-[0.2em] text-cyan-300">
            Medical Social Pulse
          </p>
          <h1 className="mt-3 text-3xl font-bold sm:text-4xl">
            Hola, {user?.name || "bienvenido"}
          </h1>
          <p className="mt-3 max-w-xl text-sm leading-6 text-slate-200">
            Tu espacio de atención y seguimiento. Encuentra tus conversaciones, organiza tus
            contactos y continúa el trabajo de tu equipo.
          </p>
          {mayRead && (
            <a
              href="/embudos"
              className="mt-6 inline-flex items-center gap-2 rounded-xl bg-primary px-5 py-3 text-sm font-bold text-white hover:bg-primary-dark"
            >
              Abrir embudos <ArrowRight size={17} />
            </a>
          )}
        </section>

        <section aria-labelledby="modules-title">
          <h2 id="modules-title" className="mb-4 text-lg font-bold">
            ¿Dónde quieres trabajar?
          </h2>
          <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
            {modules.map(({ href, title, text, icon: Icon }) => (
              <a
                key={href}
                href={href}
                className="group rounded-2xl border border-line bg-white p-5 transition hover:border-primary hover:shadow-sm"
              >
                <span className="grid size-10 place-items-center rounded-xl bg-primary-soft text-primary">
                  <Icon size={21} />
                </span>
                <span className="mt-4 flex items-center justify-between font-bold">
                  {title}
                  <ArrowRight size={16} className="text-primary" />
                </span>
                <p className="mt-2 text-sm leading-6 text-muted">{text}</p>
              </a>
            ))}
          </div>
        </section>

        {mayRead && (
          <section aria-labelledby="attention-title" className="space-y-4">
            <div>
              <h2 id="attention-title" className="text-lg font-bold">
                Atención pendiente
              </h2>
              <p className="mt-1 text-sm text-muted">
                Resumen de las conversaciones que puedes consultar según tus permisos.
              </p>
            </div>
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
            <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
              {(
                [
                  ["waiting", "Sin responder", MessageCircle],
                  ["unread", "Chats no leídos", Inbox],
                  ["unassigned", "Sin asignar", Users],
                  ["mine", "Asignados a mí", Funnel],
                ] as const
              ).map(([key, label, Icon]) => (
                <div key={key} className="rounded-2xl border border-line bg-white p-5">
                  <Icon size={19} className="text-primary" />
                  <strong className="mt-3 block text-3xl tabular-nums">
                    {counts ? counts[key].toLocaleString("es-PE") : "—"}
                  </strong>
                  <p className="mt-1 text-sm text-muted">{label}</p>
                </div>
              ))}
            </div>
            <div className="overflow-hidden rounded-2xl border border-line bg-white">
              <h3 className="border-b border-line px-5 py-4 text-sm font-bold">
                Conversaciones esperando respuesta
              </h3>
              {!counts ? (
                <p className="p-5 text-sm text-muted">
                  {error ? "Resumen no disponible." : "Cargando conversaciones…"}
                </p>
              ) : !waiting.length ? (
                <p className="p-5 text-sm text-muted">
                  No tienes conversaciones pendientes de respuesta en esta vista.
                </p>
              ) : (
                <ul className="divide-y divide-slate-100">
                  {waiting.map((item) => (
                    <li key={item.id}>
                      <button
                        type="button"
                        onClick={() => setSelected(item)}
                        className="flex w-full items-center gap-4 p-5 text-left hover:bg-slate-50"
                      >
                        <span className="min-w-0 flex-1">
                          <span className="block truncate text-sm font-semibold">
                            {displayName(item)}
                          </span>
                          <span className="mt-1 block truncate text-xs text-muted">
                            {item.last ? previewOf(item.last).text : "Sin vista previa"}
                          </span>
                        </span>
                        <span className="shrink-0 text-xs text-muted">{ago(item.last?.at)}</span>
                        <ArrowRight size={16} className="shrink-0 text-primary" />
                      </button>
                    </li>
                  ))}
                </ul>
              )}
            </div>
          </section>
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
