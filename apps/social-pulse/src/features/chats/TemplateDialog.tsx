import { quoteLabels, type QuoteField } from "@/features/automation/quoteFields";
import { useEffect, useMemo, useState } from "react";
import { X } from "lucide-react";
import { chatApi, problem, type WaTemplate } from "./api";

const fill = (body: string, values: string[]) =>
  body.replace(/\{\{\s*(\d+)\s*\}\}/g, (all, n) => values[Number(n) - 1]?.trim() || all);

/** Pick an approved WhatsApp template and fill its variables. It is what can be sent when more than
 *  24 hours passed since the person's last message (and what starts a conversation). */
export function TemplateDialog({
  name,
  onClose,
  onSend,
}: {
  name: string | null;
  onClose: () => void;
  onSend: (templateId: string, variables: string[]) => Promise<boolean>;
}) {
  const [items, setItems] = useState<WaTemplate[] | null>(null);
  const [chosen, setChosen] = useState("");
  const [values, setValues] = useState<string[]>([]);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    let stopped = false;
    void chatApi
      .templates()
      .then((r) => {
        if (stopped) return;
        const approved = r.items.filter((t) => t.status === "APPROVED");
        setItems(approved);
        if (approved[0]) pick(approved[0]);
      })
      .catch((e) => !stopped && setError(problem(e)));
    return () => {
      stopped = true;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);
  useEffect(() => {
    const key = (e: KeyboardEvent) => e.key === "Escape" && onClose();
    document.addEventListener("keydown", key);
    return () => document.removeEventListener("keydown", key);
  }, [onClose]);

  const template = useMemo(() => items?.find((t) => t.id === chosen) ?? null, [items, chosen]);
  const pick = (t: WaTemplate) => {
    setChosen(t.id);
    setValues(Array.from({ length: t.variables }, (_, i) => ((t.slot_fields?.length ? t.slot_fields[i] === "nombre" : i === 0) && name ? name : "")));
  };
  const ready = !!template && values.every((v) => v.trim());
  const send = async () => {
    if (!template || !ready) return;
    setBusy(true);
    setError("");
    const ok = await onSend(
      template.id,
      values.map((v) => v.trim()),
    );
    setBusy(false);
    if (ok) onClose();
    else setError("No se pudo enviar. Revisa el aviso de la conversación.");
  };

  return (
    <div
      className="fixed inset-0 z-[60] grid place-items-center bg-black/55 p-4"
      onMouseDown={(e) => e.target === e.currentTarget && onClose()}
    >
      <div
        role="dialog"
        aria-modal="true"
        aria-label="Enviar plantilla"
        className="flex max-h-[92dvh] w-full max-w-lg flex-col rounded-2xl bg-white shadow-2xl"
      >
        <div className="flex items-center justify-between border-b border-line px-5 py-4">
          <h2 className="text-base font-bold">Enviar una plantilla de WhatsApp</h2>
          <button
            type="button"
            onClick={onClose}
            aria-label="Cerrar"
            className="rounded-lg p-1 text-muted hover:bg-slate-100"
          >
            <X size={18} />
          </button>
        </div>
        <div className="min-h-0 flex-1 space-y-4 overflow-y-auto p-5">
          <p className="text-xs text-muted">
            Pasaron más de 24 horas desde el último mensaje de la persona: WhatsApp solo permite
            enviar una plantilla aprobada por Meta. Su costo lo cobra Meta por mensaje.
          </p>
          {items === null && !error && <p className="text-sm text-muted">Cargando plantillas…</p>}
          {items && !items.length && (
            <p className="rounded-xl bg-amber-50 p-3 text-sm text-amber-800">
              No hay plantillas aprobadas. Créalas en el WhatsApp Manager de Meta y pulsa
              «Sincronizar plantillas» (supervisor o admin).
            </p>
          )}
          {items && items.length > 0 && (
            <>
              <label className="block text-sm font-semibold">
                Plantilla
                <select
                  value={chosen}
                  onChange={(e) => {
                    const t = items.find((x) => x.id === e.target.value);
                    if (t) pick(t);
                  }}
                  className="mt-1 w-full rounded-xl border border-line px-3 py-2 text-sm font-normal"
                >
                  {items.map((t) => (
                    <option key={t.id} value={t.id}>
                      {t.name} · {t.language} · {t.category.toLowerCase()}
                    </option>
                  ))}
                </select>
              </label>
              {template &&
                values.map((value, i) => (
                  <label key={i} className="block text-sm font-semibold">
                    {quoteLabels[template.slot_fields?.[i] as QuoteField] ?? (template.slot_fields?.[i] === "nombre" ? "Nombre" : `Variable {{${i + 1}}}`)}
                    <input
                      value={value}
                      maxLength={200}
                      onChange={(e) =>
                        setValues((all) => all.map((v, j) => (j === i ? e.target.value : v)))
                      }
                      className="mt-1 w-full rounded-xl border border-line px-3 py-2 text-sm font-normal outline-none focus:border-primary"
                    />
                  </label>
                ))}
              {template && (
                <div className="rounded-xl bg-[#d9fdd3] p-3 text-sm leading-5 shadow-sm">
                  <p className="whitespace-pre-wrap break-words">{fill(template.body, values)}</p>
                </div>
              )}
            </>
          )}
          {error && (
            <p role="alert" className="rounded-xl bg-red-50 p-3 text-sm text-red-800">
              {error}
            </p>
          )}
        </div>
        <div className="flex justify-end gap-2 border-t border-line px-5 py-3">
          <button
            type="button"
            onClick={onClose}
            className="rounded-xl border border-line px-4 py-2 text-sm font-semibold"
          >
            Cancelar
          </button>
          <button
            type="button"
            disabled={!ready || busy}
            onClick={() => void send()}
            className="rounded-xl bg-[#00a884] px-4 py-2 text-sm font-bold text-white disabled:opacity-50"
          >
            Enviar plantilla
          </button>
        </div>
      </div>
    </div>
  );
}
