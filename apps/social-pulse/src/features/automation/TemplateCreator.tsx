import { useEffect, useRef, useState, type FormEvent } from "react";
import { quoteLabels } from "./quoteFields";
import { chatApi } from "@/features/chats/api";
import { problemText } from "./api";
import { buttonClass, Field, inputClass } from "./ui";

export function TemplateCreator() {
  const [name, setName] = useState("");
  const [category, setCategory] = useState("MARKETING");
  const [language, setLanguage] = useState("es");
  const [body, setBody] = useState("");
  const [buttons, setButtons] = useState<string[]>([]);
  const [examples, setExamples] = useState<Record<string, string>>({});
  const [image, setImage] = useState<File | null>(null);
  const [preview, setPreview] = useState("");
  const fileInput = useRef<HTMLInputElement>(null);
  useEffect(() => {
    const url = image ? URL.createObjectURL(image) : "";
    setPreview(url);
    return () => { if (url) URL.revokeObjectURL(url); };
  }, [image]);
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState("");
  const slots = Array.from(new Set(Array.from(body.matchAll(/\{\{([1-9][0-9]*|nombre|codigo_cotizacion|asesor|sede|monto_cotizacion)\}\}/g), (m) => m[1])));

  async function submit(event: FormEvent) {
    event.preventDefault();
    if (busy) return;
    setBusy(true);
    setMessage("");
    try {
      let image_base64: string | undefined;
      if (image) {
        image_base64 = await new Promise<string>((resolve, reject) => {
          const reader = new FileReader();
          reader.onload = () => resolve(String(reader.result).split(",")[1]);
          reader.onerror = () => reject(new Error("No se pudo leer la imagen."));
          reader.readAsDataURL(image);
        });
      }
      const named = slots.some((slot) => !/^\d+$/.test(slot));
      const numberedBody = named ? body.replace(/\{\{(\w+)\}\}/g, (marker, slot) =>
        slots.includes(slot) ? `{{${slots.indexOf(slot) + 1}}}` : marker) : body;
      const result = await chatApi.createTemplate({
        name, category, language, body: numberedBody, slot_fields: named ? slots.map((slot) => /^\d+$/.test(slot) ? "" : slot) : [], image_base64, quick_replies: buttons, examples: slots.map((slot) => examples[slot].trim()),
      });
      setMessage(`Meta recibió la plantilla ${name}. Estado: ${result.status}.`);
      setName("");
      setBody("");
      setExamples({});
      setImage(null);
      setButtons([]);
      if (fileInput.current) fileInput.current.value = "";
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
          <Field label="Imagen de encabezado (opcional)">
            <input ref={fileInput} type="file" accept="image/jpeg,image/png" className={inputClass}
              onChange={(e) => {
                const file = e.target.files?.[0] ?? null;
                const invalid = file && (file.size > 5_000_000 || !["image/jpeg", "image/png"].includes(file.type));
                e.target.setCustomValidity(invalid ? "Selecciona un JPG o PNG de hasta 5 MB." : "");
                e.target.reportValidity();
                setImage(invalid ? null : file);
              }} />
            <span className="text-xs text-muted">JPG o PNG de hasta 5 MB. Se enviará encima del mensaje.</span>
          </Field>
          {preview && (
            <div>
              <img src={preview} alt="Vista previa del encabezado" className="mb-2 max-h-48 rounded-lg" />
              <button type="button" onClick={() => {
                setImage(null);
                if (fileInput.current) fileInput.current.value = "";
              }}>Quitar imagen</button>
            </div>
          )}
          <Field label="Texto del mensaje">
            <textarea required rows={4} maxLength={1024} className={inputClass} value={body}
              placeholder="Usa {{1}}, {{2}} y {{3}} para los datos que cambian."
              onChange={(e) => setBody(e.target.value)} />
          </Field>
          <div className="flex flex-wrap items-center gap-2">
            <span className="text-sm">Insertar variable</span>
            {Object.entries({ nombre: "Nombre", ...quoteLabels }).map(([key, label]) => (
              <button key={key} type="button" className="rounded-lg border border-line px-2 py-1 text-sm"
                onClick={() => setBody((text) => `${text}${text && !text.endsWith(" ") ? " " : ""}{{${key}}}`)}>
                {label}
              </button>
            ))}
          </div>
          {slots.map((slot) => (
            <Field key={slot} label={`Ejemplo ficticio para {{${slot}}}`}>
              <input required maxLength={200} className={inputClass} value={examples[slot] ?? ""}
                onChange={(e) => setExamples({ ...examples, [slot]: e.target.value })} />
            </Field>
          ))}
          <fieldset className="grid gap-2">
            <legend className="text-sm font-semibold">Botones de respuesta rápida (opcional)</legend>
            <p className="text-xs text-muted">Al tocar un botón, la persona responde con ese texto en el chat.</p>
            {buttons.map((label, index) => (
              <div className="flex items-center gap-2" key={index}>
                <input required maxLength={25} aria-label={`Texto del botón ${index + 1}`}
                  placeholder="Por ejemplo, San Isidro" className={inputClass} value={label}
                  onChange={(event) => setButtons(buttons.map((value, i) => i === index ? event.target.value : value))} />
                <button type="button" aria-label={`Quitar botón ${index + 1}`}
                  onClick={() => setButtons(buttons.filter((_, i) => i !== index))}>Quitar</button>
              </div>
            ))}
            {buttons.length < 10 && (
              <button type="button" className="w-fit text-sm font-semibold text-primary"
                onClick={() => setButtons([...buttons, ""])}>+ Añadir botón</button>
            )}
          </fieldset>
          <button type="submit" className={buttonClass}>{busy ? "Enviando..." : "Enviar a revisión de Meta"}</button>
        </fieldset>
        {message && <p role="status" className="mt-3 text-sm">{message}</p>}
      </form>
    </details>
  );
}
