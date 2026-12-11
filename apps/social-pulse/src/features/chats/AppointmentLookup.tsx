import { useState } from "react";
import apiClient from "@/services/api";

type Appointment = { site: string; date: string | null; status: string };

export function AppointmentLookup({ id }: { id: number }) {
  const [dni, setDni] = useState("");
  const [rows, setRows] = useState<Appointment[] | null>(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  async function search(event: React.FormEvent) {
    event.preventDefault();
    if (busy || !/^[0-9]{8}$/.test(dni)) return;
    setBusy(true);
    setError("");
    setRows(null);
    try {
      const { data } = await apiClient.post<{ appointments: Appointment[] }>(
        `/crm/conversations/${id}/citas`, { dni },
      );
      setRows(data.appointments);
    } catch {
      setError("No se pudo consultar LOLCLI. Vuelve a intentarlo.");
    } finally {
      setBusy(false);
    }
  }

  return <details>
    <summary className="cursor-pointer text-sm font-semibold text-primary">Verificar cita por DNI</summary>
    <form onSubmit={search} className="mt-3 flex gap-2">
      <input aria-label="DNI del paciente" placeholder="DNI de 8 dígitos" inputMode="numeric"
        pattern="[0-9]{8}" maxLength={8} required disabled={busy} value={dni}
        onChange={e => { setDni(e.target.value); setRows(null); setError(""); }}
        className="min-w-0 flex-1 rounded border border-line px-2 py-1" />
      <button disabled={busy} className="text-sm text-primary">{busy ? "Consultando…" : "Consultar"}</button>
    </form>
    <div aria-live="polite" className="mt-2 text-sm">
      {error}
      {rows?.length === 0 && "Sin citas registradas en las sedes que puedes consultar."}
      {rows && rows.length > 0 && <ul className="divide-y divide-line">
        {rows.map((row, index) => <li key={index} className="py-2">
          <strong>{row.site || "Sede sin registrar"}</strong> · {row.status}
          <div>{row.date ? row.date.slice(0, 10).split("-").reverse().join("/") : "Fecha sin registrar"}</div>
        </li>)}
      </ul>}
    </div>
  </details>;
}
