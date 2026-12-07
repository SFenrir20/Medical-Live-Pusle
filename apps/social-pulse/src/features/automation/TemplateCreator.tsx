import { useState, type FormEvent } from "react";
import { chatApi } from "@/features/chats/api";
import { problemText } from "./api";
import { buttonClass, Field, inputClass } from "./ui";

export function TemplateCreator() {
  const [name, setName] = useState("");
  const [category, setCategory] = useState("MARKETING");
  const [language, setLanguage] = useState("es");
  const [body, setBody] = useState("");
  const [examples, setExamples] = useState<Record<string, string>>({});
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState("");
  const slots = Array.from(new Set(Array.from(body.matchAll(/\{\{([1-9][0-9]*)\}\}/g), (m) => m[1])));

  async function submit(event: FormEvent) {
    event.preventDefault();
    if (busy) return;
    setBusy(true);
    setMessage("");
    try {
      const result = await chatApi.createTemplate({
        name, category, language, body, examples: slots.map((slot) => examples[slot].trim()),
      });
      setMessage(`Meta recibió la plantilla ${name}. Estado: ${result.status}.`);
      setName("");
      setBody("");
      setExamples({});
    } catch (e) {
      setMessage(problemText(e));
    } finally {
      setBusy(false);
    }
  }

  return (
    <details className="mb-4 rounded-xl border border-line bg-white p-4">
      <summary className="cursor-pointer font-semibold text-primary">Crear plantilla de WhatsApp</summary>
      <form onSubmit={submit} className="mt-4">
        <fieldset disabled={busy} className="grid gap-4">
          <Field label="Nombre de la plantilla">
            <input required pattern="[a-z0-9_]+" maxLength={512} placeholder="seguimiento_cotizacion"
              className={inputClass} value={name} onChange={(e) => setName(e.target.value)} />
          </Field>
          <Field label="Categoría">
            <select className={inputClass} value={category} onChange={(e) => setCategory(e.target.value)}>
              <option value="MARKETING">Marketing</option><option value="UTILITY">Servicio</option>
            </select>
          </Field>
          <Field label="Idioma">
            <select className={inputClass} value={language} onChange={(e) => setLanguage(e.target.value)}>
              <option value="es">Español</option><option value="en_US">Inglés (EE. UU.)</option>
            </select>
          </Field>
          <Field label="Texto del mensaje">
            <textarea required rows={4} maxLength={1024} className={inputClass} value={body}
              placeholder="Usa {{1}}, {{2}} y {{3}} para los datos que cambian."
              onChange={(e) => setBody(e.target.value)} />
          </Field>
          {slots.map((slot) => (
            <Field key={slot} label={`Ejemplo ficticio para {{${slot}}}`}>
              <input required maxLength={200} className={inputClass} value={examples[slot] ?? ""}
                onChange={(e) => setExamples({ ...examples, [slot]: e.target.value })} />
            </Field>
          ))}
          <button type="submit" className={buttonClass}>{busy ? "Enviando..." : "Enviar a revisión de Meta"}</button>
        </fieldset>
        {message && <p role="status" className="mt-3 text-sm">{message}</p>}
      </form>
    </details>
  );
}
