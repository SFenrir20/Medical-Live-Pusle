import type { Broadcast, DeliveryFilter, DeliveryState } from "./api";
import { ghostButtonClass, inputClass } from "./ui";

const states: Record<DeliveryState, [string, string]> = {
  pending: ["Pendiente", "bg-slate-100 text-slate-600"],
  accepted: ["Aceptado sin confirmación", "bg-indigo-50 text-indigo-700"],
  sent: ["Enviado sin entrega confirmada", "bg-sky-50 text-sky-700"],
  delivered: ["Entregado sin lectura confirmada", "bg-emerald-50 text-emerald-700"],
  read: ["Leído", "bg-blue-50 text-blue-700"],
  failed: ["Fallido", "bg-red-50 text-red-700"],
  skipped: ["Omitido", "bg-slate-100 text-slate-600"],
  unknown: ["Resultado incierto", "bg-amber-50 text-amber-800"],
};

const dateTime = new Intl.DateTimeFormat("es-PE", {
  timeZone: "America/Lima", day: "2-digit", month: "2-digit", year: "numeric",
  hour: "2-digit", minute: "2-digit", second: "2-digit", hourCycle: "h23",
});

export function DeliverySummary({ broadcast }: { broadcast: Broadcast }) {
  const counts = broadcast.delivery_counts;
  if (!counts) return null;
  const read = counts.read ?? 0;
  const delivered = (counts.delivered ?? 0) + read;
  const metrics = [
    ["Envío confirmado", (counts.sent ?? 0) + delivered, "text-sky-700"],
    ["Entregados", delivered, "text-emerald-700"],
    ["Leídos", read, "text-blue-700"],
    ["Fallidos en total", counts.failed ?? 0, "text-red-700"],
  ] as const;
  return (
    <section className="space-y-3 rounded-2xl border border-line bg-white p-5">
      <h4 className="text-sm font-bold">Seguimiento de la difusión</h4>
      {broadcast.channel_id === "simulador" && <p className="text-xs text-amber-800">Datos de simulación</p>}
      <dl className="grid grid-cols-2 gap-3 md:grid-cols-4">
        {metrics.map(([label, count, color]) => (
          <div key={label} className="rounded-xl bg-slate-50 p-3">
            <dt className="text-xs font-medium text-muted">{label}</dt>
            <dd className={`mt-1 text-xl font-bold tabular-nums ${color}`}>{count}</dd>
          </div>
        ))}
      </dl>
      <p className="text-xs leading-5 text-muted">
        El canal puede aceptar un mensaje y reportar un fallo después. Los envíos confirmados incluyen
        los entregados y los entregados incluyen los leídos. La lectura solo aparece si el canal la confirma.
      </p>
      <p className="text-xs font-medium text-muted">
        {counts.pending ?? 0} pendientes · {counts.accepted ?? 0} aceptados sin confirmación · {counts.unknown ?? 0} con resultado incierto
      </p>
    </section>
  );
}

export function DeliveryLog({ broadcast, onChange }: {
  broadcast: Broadcast;
  onChange: (query: { state: DeliveryFilter; offset: number }) => void;
}) {
  const { recipients, recipient_page: page, delivery_counts: counts } = broadcast;
  if (!recipients || !page || !counts) return null;
  const { offset, limit, state, total } = page;
  return (
    <section className="overflow-hidden rounded-2xl border border-line bg-white">
      <div className="flex flex-wrap items-center justify-between gap-3 p-5">
        <div>
          <h4 className="text-sm font-bold">Registro por destinatario</h4>
          <p className="mt-1 text-xs text-muted">Hora de Lima · Un guion indica que falta la hora de ese evento.</p>
        </div>
        <div>
          <select className={inputClass} aria-label="Filtrar por último estado" value={state}
            onChange={(e) => onChange({ state: e.target.value as DeliveryFilter, offset: 0 })}>
            <option value="all">Todos los estados ({broadcast.total})</option>
            {(Object.keys(states) as DeliveryState[]).map((key) => (
              <option key={key} value={key}>{states[key][0]} ({counts[key] ?? 0})</option>
            ))}
          </select>
        </div>
      </div>
      <div className="overflow-x-auto">
        <table className="w-full text-left text-xs">
          <thead className="bg-slate-50 text-[11px] uppercase tracking-wide text-muted">
            <tr>{["Destinatario", "Último estado", "Procesado", "Enviado", "Entregado", "Leído"].map((title) => (
              <th scope="col" className="px-4 py-3" key={title}>{title}</th>
            ))}</tr>
          </thead>
          <tbody>
            {recipients.map((r) => {
              const [label, color] = states[r.delivery_status];
              return (
                <tr key={r.id} className="border-t border-line">
                  <td className="px-4 py-3">
                    {r.name && <p className="font-semibold">{r.name}</p>}
                    <span className="font-mono">{r.phone}</span>
                  </td>
                  <td className="px-4 py-3">
                    <span className={`inline-block rounded-lg px-2 py-1 font-medium ${color}`}>{label}</span>
                    {r.error && <p className="mt-1 max-w-xs break-words text-muted">{r.error}</p>}
                  </td>
                  {(["processed_at", "sent_at", "delivered_at", "read_at"] as const).map((event) => (
                    <td key={event} className="px-4 py-3 tabular-nums">
                      {r[event] ? <time dateTime={r[event]}>{dateTime.format(new Date(r[event]))}</time> : "—"}
                    </td>
                  ))}
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
      <div className="flex flex-wrap items-center justify-between gap-2 border-t border-line px-4 py-3">
        <span className="text-xs text-muted" aria-live="polite">
          {total ? `${offset + 1}–${offset + recipients.length} de ${total}` : "Sin destinatarios para este filtro."}
        </span>
        <div className="flex gap-2">
          <button type="button" className={ghostButtonClass} disabled={!offset}
            onClick={() => onChange({ state, offset: offset - limit })}>Anterior</button>
          <button type="button" className={ghostButtonClass} disabled={offset + limit >= total}
            onClick={() => onChange({ state, offset: offset + limit })}>Siguiente</button>
        </div>
      </div>
    </section>
  );
}
