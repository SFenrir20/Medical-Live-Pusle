import { quoteLabels, readQuotes, type QuoteRow, type QuoteField } from "./quoteFields";
import { CloudSender } from "@/features/integrations/CloudSender";
import { useAuth } from "@/context/AuthContext";
import { TemplateCreator } from "./TemplateCreator";
import { useCallback, useEffect, useRef, useState } from "react";
import { chatApi, type WaTemplate } from "@/features/chats/api";
import { DeliveryLog, DeliverySummary } from "./DeliveryLog";
import { api, Broadcast, Channel, type DeliveryFilter, problemText } from "./api";
import { Banner, buttonClass, Field, ghostButtonClass, inputClass, Section, when } from "./ui";

const STATUS: Record<Broadcast["status"], { label: string; style: string }> = {
  draft: { label: "Borrador", style: "bg-slate-100 text-slate-600" },
  scheduled: { label: "Programada", style: "bg-sky-50 text-sky-700" },
  sending: { label: "Enviando", style: "bg-emerald-50 text-emerald-700" },
  paused: { label: "En pausa", style: "bg-amber-50 text-amber-700" },
  done: { label: "Terminada", style: "bg-emerald-50 text-emerald-700" },
  cancelled: { label: "Cancelada", style: "bg-red-50 text-red-700" },
};
const AUDIENCE_STATUSES = [
  ["new", "Nuevos"],
  ["contacted", "Contactados"],
  ["qualified", "Calificados"],
];

function Detail({ id, canManage, onBack, onDuplicate }: {
  id: number;
  canManage: boolean;
  onBack: () => void;
  onDuplicate: (b: Broadcast) => void;
}) {
  const [b, setB] = useState<Broadcast | null>(null);
  const [notice, setNotice] = useState<{ tone: "ok" | "error"; text: string } | null>(null);
  const [testPhone, setTestPhone] = useState("");
  const [testing, setTesting] = useState(false);
  const [starting, setStarting] = useState(false);
  const [confirm, setConfirm] = useState("");

  const [query, setQuery] = useState<{ state: DeliveryFilter; offset: number }>({ state: "all", offset: 0 });
  const [loadError, setLoadError] = useState("");
  const request = useRef(0);
  const loading = useRef(false);
  const load = useCallback(async () => {
    const current = ++request.current;
    loading.current = true;
    try {
      const next = await api.broadcast(id, query.state, query.offset);
      if (request.current === current) {
        setB(next);
        setLoadError("");
      }
    } catch (e) {
      if (request.current === current) setLoadError(problemText(e));
    } finally {
      if (request.current === current) loading.current = false;
    }
  }, [id, query]);
  useEffect(() => {
    void load();
    const refresh = () => {
      if (!document.hidden && !loading.current) void load();
    };
    const timer = window.setInterval(refresh, 5000);
    document.addEventListener("visibilitychange", refresh);
    return () => {
      request.current++;
      window.clearInterval(timer);
      document.removeEventListener("visibilitychange", refresh);
    };
  }, [load]);

  if (!b) return loadError ? (
    <div className="mt-6 space-y-3">
      <Banner tone="error">{loadError}</Banner>
      <button type="button" className={ghostButtonClass} onClick={onBack}>← Difusiones</button>
    </div>
  ) : <p className="mt-6 text-sm text-muted">Cargando…</p>;
  const act = async (fn: () => Promise<unknown>, ok: string) => {
    setNotice(null);
    try {
      await fn();
      setNotice({ tone: "ok", text: ok });
      await load();
    } catch (e) {
      setNotice({ tone: "error", text: problemText(e) });
    }
  };
  const pending = b.recipients_by_status?.pending ?? 0;
  const startHint = b.missing_image_for ? "Adjunta la imagen de la plantilla para continuar."
    : pending === 0 ? "La campaña tiene 0 destinatarios pendientes."
    : confirm.trim() !== String(pending) ? `Escribe ${pending} para habilitar el envío.` : "";
  const percent = b.total ? Math.round(((b.sent + b.skipped + b.failed) / b.total) * 100) : 0;
  return (
    <Section
      title={b.name}
      help={`Canal ${b.channel_id} · creada ${when(b.created_at)}`}
      action={
        <div className="flex gap-2">
          {canManage && (
            <button type="button" className={ghostButtonClass} onClick={() => onDuplicate(b)}>
              Duplicar
            </button>
          )}
          <button type="button" className={ghostButtonClass} onClick={onBack}>
            ← Difusiones
          </button>
        </div>
      }
    >
      <div className="space-y-4">
        <div className="rounded-2xl border border-line bg-white p-5">
          <div className="flex items-center gap-3">
            <span className={`rounded-full px-3 py-1 text-xs font-bold ${STATUS[b.status].style}`}>
              {STATUS[b.status].label}
            </span>
            <span className="text-sm text-muted">
              {b.sent} aceptados · {b.skipped} omitidos · {b.failed} fallidos al enviar · {b.total} en total
            </span>
          </div>
          <div className="mt-3 h-2.5 overflow-hidden rounded-full bg-slate-100">
            <div className="h-full rounded-full bg-primary" style={{ width: `${percent}%` }} />
          </div>
          {b.pause_reason && (
            <div className="mt-3">
              <Banner tone="warn">{b.pause_reason}</Banner>
            </div>
          )}
          {b.template_name && (
            <p className="mt-4 text-xs font-semibold text-muted">
              Plantilla {b.template_name} · {b.template_language}
            </p>
          )}
          {b.image_url && <img src={b.image_url} alt="Imagen de la plantilla" className="mt-4 max-h-48 rounded-lg" />}
          {b.missing_image_for && canManage && (
            <Field label="Adjuntar imagen de la plantilla" hint="Selecciona el JPG o PNG de la promoción (hasta 5 MB). Se usará en las difusiones de esta plantilla.">
              <input type="file" accept="image/jpeg,image/png" onChange={(event) => {
                const file = event.target.files?.[0];
                const templateId = b.missing_image_for;
                if (file && templateId) void act(() => chatApi.attachTemplateImage(templateId, file), "Imagen adjuntada.");
                event.target.value = "";
              }} />
            </Field>
          )}
          <p className="mt-4 whitespace-pre-line rounded-xl bg-emerald-50 p-3 text-sm text-emerald-900">
            {b.body}
          </p>
        </div>
        {loadError && <Banner tone="error">No se pudo actualizar el registro. {loadError}</Banner>}
        <DeliverySummary broadcast={b} />
        {notice && <Banner tone={notice.tone}>{notice.text}</Banner>}
        {canManage && (
          <div className="grid gap-4 md:grid-cols-2">
            <div className="rounded-2xl border border-line bg-white p-5">
              <h4 className="text-sm font-bold">Enviar una prueba</h4>
              <p className="mt-1 text-xs text-muted">
                Un solo mensaje, tal como lo recibiría una persona. En el espejo, el número debe
                estar en la lista de prueba del canal.
              </p>
              <div className="mt-3 flex gap-2">
                <input
                  className={inputClass}
                  placeholder="+51987654321"
                  value={testPhone}
                  onChange={(e) => setTestPhone(e.target.value)}
                />
                <button
                  type="button"
                  className={ghostButtonClass}
                  disabled={testing || !testPhone.trim() || !!b.missing_image_for}
                  aria-busy={testing}
                  onClick={async () => {
                    setTesting(true);
                    try { await act(() => api.testBroadcast(b.id, testPhone), "Prueba enviada."); }
                    finally { setTesting(false); }
                  }}
                >
                  {testing ? "Enviando prueba…" : "Enviar"}
                </button>
              </div>
            </div>
            <div className="rounded-2xl border border-line bg-white p-5">
              <h4 className="text-sm font-bold">Control del envío</h4>
              {(b.status === "draft" || b.status === "paused") && (
                <div className="mt-3">
                  <Field
                    label={`Para iniciar, escribe el número exacto de destinatarios (${b.recipients_by_status?.pending ?? 0})`}
                  >
                    <input
                      className={inputClass}
                      inputMode="numeric"
                      value={confirm}
                      onChange={(e) => setConfirm(e.target.value)}
                    />
                  </Field>
                  <button
                    type="button"
                    className={`${buttonClass} mt-2`}
                    disabled={starting || !!startHint}
                    aria-busy={starting}
                    onClick={async () => {
                      setStarting(true);
                      try { await act(() => api.startBroadcast(b.id, Number(confirm)), "Solicitud registrada."); }
                      finally { setStarting(false); }
                    }}
                  >
                    {starting ? "Registrando solicitud…" : b.status === "paused" ? "Reanudar con confirmación" : "Iniciar envío"}
                  </button>
                  {startHint && <p className="mt-2 text-xs text-muted">{startHint}</p>}
                </div>
              )}
              <div className="mt-3 flex flex-wrap gap-2">
                {(b.status === "sending" || b.status === "scheduled") && (
                  <button
                    type="button"
                    className={ghostButtonClass}
                    onClick={() => void act(() => api.broadcastAction(b.id, "pause"), "En pausa.")}
                  >
                    Pausar
                  </button>
                )}
                {b.status === "paused" && (
                  <button
                    type="button"
                    className={ghostButtonClass}
                    onClick={() =>
                      void act(() => api.broadcastAction(b.id, "resume"), "Reanudada.")
                    }
                  >
                    Reanudar
                  </button>
                )}
                {["draft", "scheduled", "sending", "paused"].includes(b.status) && (
                  <button
                    type="button"
                    className={`${ghostButtonClass} text-red-600`}
                    onClick={() => {
                      if (window.confirm("¿Cancelar la difusión?"))
                        void act(() => api.broadcastAction(b.id, "cancel"), "Cancelada.");
                    }}
                  >
                    Cancelar
                  </button>
                )}
              </div>
            </div>
          </div>
        )}
        <DeliveryLog broadcast={b} onChange={setQuery} />
      </div>
    </Section>
  );
}

export function BroadcastsTab({
  channels,
  canManage,
}: {
  channels: Channel[];
  canManage: boolean;
}) {
  const { user } = useAuth();
  const [items, setItems] = useState<Broadcast[]>([]);
  const [open, setOpen] = useState<number | null>(null);
  const [creating, setCreating] = useState(false);
  const [form, setForm] = useState({
    name: "",
    body: "",
    channel_id: channels.find((c) => c.kind === "whatsapp_cloud")?.id ?? channels[0]?.id ?? "simulador",
  });
  const [statuses, setStatuses] = useState<string[]>(["new"]);
  const [excludeDays, setExcludeDays] = useState(0);
  const [requireConsent, setRequireConsent] = useState(true);
  const [skipSent, setSkipSent] = useState(true);
  const [preview, setPreview] = useState<{
    count: number;
    sample: { phone: string; name: string | null }[];
    already_sent?: number;
    opted_out?: number;
  } | null>(null);
  // Variables to keep when a duplicate changes the template (the template's own defaults would replace them).
  const carryVariables = useRef<string[] | null>(null);
  const [error, setError] = useState("");
  // Official API: what is sent is an approved template, with one text per {{n}}.
  const [templates, setTemplates] = useState<WaTemplate[]>([]);
  const [templateId, setTemplateId] = useState("");
  const [variables, setVariables] = useState<string[]>([]);
  const [syncing, setSyncing] = useState(false);

  const load = useCallback(async () => {
    try {
      setItems(await api.broadcasts());
    } catch (e) {
      setError(problemText(e));
    }
  }, []);
  useEffect(() => {
    void load();
  }, [load]);

  const [quotes, setQuotes] = useState<QuoteRow[]>([]);
  const [readingQuotes, setReadingQuotes] = useState(false);
  const quoteKeys = (Object.keys(quoteLabels) as QuoteField[]).filter((key) =>
    variables.some((value) => value.includes(`{{${key}}}`)));
  const needsQuotes = quoteKeys.length > 0 && channels.find((c) => c.id === form.channel_id)?.kind === "whatsapp_cloud";
  const [direct, setDirect] = useState(false);
  const [numbers, setNumbers] = useState("");
  const [confirmed, setConfirmed] = useState(false);
  const directMode = direct && channels.find((c) => c.id === form.channel_id)?.kind === "whatsapp_cloud";
  const phones = needsQuotes ? quotes.map((r) => r.telefono) : numbers.split(/[\n,;]+/).map((p) => p.trim()).filter(Boolean);
  const directReady = !directMode || (phones.length > 0 && confirmed);
  const audience = directMode ? { direct_phones: phones, consent_confirmed: confirmed, skip_already_sent: skipSent } : {
    ...(needsQuotes ? { phones: quotes.map((row) => row.telefono) } : {}),
    statuses,
    exclude_contacted_days: excludeDays,
    require_consent: requireConsent,
  };
  const channel = channels.find((c) => c.id === form.channel_id);
  const channelOff = channel && !channel.policy.broadcasts_enabled;
  const official = channel?.kind === "whatsapp_cloud";
  const template = templates.find((t) => t.id === templateId) ?? null;
  const templateReady = !official || (!!template && variables.every((v) => v.trim()) && (!needsQuotes || quotes.length > 0 && !readingQuotes));

  const loadTemplates = useCallback(async () => {
    try {
      const r = await chatApi.templates();
      const approved = r.items.filter((t) => t.status === "APPROVED");
      setTemplates(approved);
      setTemplateId((old) => (approved.some((t) => t.id === old) ? old : (approved[0]?.id ?? "")));
    } catch (e) {
      setError(problemText(e));
    }
  }, []);
  useEffect(() => {
    if (official) void loadTemplates();
  }, [official, loadTemplates]);
  useEffect(() => {
    if (carryVariables.current && template) {
      setVariables(carryVariables.current);
      carryVariables.current = null;
      return;
    }
    setVariables(
      Array.from({ length: template?.variables ?? 0 }, (_, i) =>
        template?.slot_fields?.[i] ? `{{${template.slot_fields[i]}}}` : i === 0 ? "{{nombre|paciente}}" : "",
      ),
    );
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [templateId]);
  const syncTemplates = async () => {
    setSyncing(true);
    setError("");
    try {
      await chatApi.syncTemplates();
      await loadTemplates();
    } catch (e) {
      setError(problemText(e));
    } finally {
      setSyncing(false);
    }
  };

  const runPreview = async () => {
    setError("");
    try {
      setPreview(await api.previewAudience(audience, official && template && !needsQuotes ? template : null));
    } catch (e) {
      setError(problemText(e));
    }
  };

  const create = async () => {
    setError("");
    try {
      const created = await api.createBroadcast({
        ...form,
        audience,
        ...(official && template
          ? {
              body: "",
              template_name: template.name,
              template_language: template.language,
              quotes: needsQuotes ? quotes : undefined,
              template_variables: variables.map((v) => v.trim()),
            }
          : {}),
      });
      setCreating(false);
      setNumbers("");
      setConfirmed(false);
      setDirect(false);
      setQuotes([]);
      setPreview(null);
      setForm({ ...form, name: "", body: "" });
      await load();
      setOpen(created.id);
    } catch (e) {
      setError(problemText(e));
    }
  };

  // A new draft with the same channel, template and texts; only the people are chosen again.
  const duplicate = (b: Broadcast) => {
    const copy = templates.find((t) => t.name === b.template_name && t.language === b.template_language);
    const cloud = channels.find((c) => c.id === b.channel_id)?.kind === "whatsapp_cloud";
    setForm({ name: `${b.name} (copia)`, channel_id: b.channel_id, body: b.body });
    if (copy && copy.id !== templateId) {
      carryVariables.current = b.template_variables ?? [];
      setTemplateId(copy.id);
    } else if (copy) {
      setVariables(b.template_variables ?? []);
    }
    setDirect(cloud);
    setNumbers("");
    setConfirmed(false);
    setSkipSent(true);
    setQuotes([]);
    setPreview(null);
    setError("");
    setOpen(null);
    setCreating(true);
    void load();
  };

  if (open !== null)
    return (
      <Detail
        id={open}
        canManage={canManage}
        onDuplicate={duplicate}
        onBack={() => {
          setOpen(null);
          void load();
        }}
      />
    );

  return (
    <Section
      title="Difusiones (mensajes masivos)"
      help="Pensadas como muestra de lo que se puede hacer, no para uso frecuente: en el espejo de WhatsApp están apagadas por defecto y, si se encienden, solo llegan a la lista de prueba. En el canal oficial son la herramienta normal."
      action={
        canManage && (
          <button type="button" className={buttonClass} onClick={() => setCreating((v) => !v)}>
            Nueva difusión
          </button>
        )
      }
    >
      {error && (
        <div className="mb-4">
          <Banner tone="error">{error}</Banner>
        </div>
      )}
      {user?.permissions.includes("wa:templates_manage") && <TemplateCreator />}
      {creating && (
        <div className="mb-5 space-y-4 rounded-2xl border border-line bg-white p-5">
          <div className="grid gap-4 md:grid-cols-2">
            <Field label="1 · Nombre">
              <input
                className={inputClass}
                value={form.name}
                onChange={(e) => setForm({ ...form, name: e.target.value })}
                placeholder="Recordatorio de valoración"
              />
            </Field>
            <Field label="Canal">
              <select
                className={inputClass}
                value={form.channel_id}
                onChange={(e) => setForm({ ...form, channel_id: e.target.value })}
              >
                {channels.map((c) => (
                  <option key={c.id} value={c.id}>
                    {c.name}
                  </option>
                ))}
              </select>
            </Field>
          </div>
          {channelOff && (
            <Banner tone="warn">
              Las difusiones están apagadas en este canal: la difusión se creará, pero se pausará al
              iniciar hasta que se enciendan en «Canales y seguridad».
            </Banner>
          )}
          {official ? (
            <div className="space-y-3">
              <CloudSender />
              <Banner tone="warn">
                En la API oficial, un mensaje masivo debe ser una{" "}
                <strong>plantilla aprobada por Meta</strong> y se cobra por mensaje. Solo se envía a
                quien autorizó recibir mensajes.
              </Banner>
              <div className="flex flex-wrap items-end gap-3">
                <Field label="2 · Plantilla aprobada">
                  <select
                    className={inputClass}
                    value={templateId}
                    onChange={(e) => setTemplateId(e.target.value)}
                  >
                    {!templates.length && <option value="">No hay plantillas aprobadas</option>}
                    {templates.map((t) => (
                      <option key={t.id} value={t.id}>
                        {t.name} · {t.language} · {t.category.toLowerCase()}
                      </option>
                    ))}
                  </select>
                </Field>
                <button
                  type="button"
                  className={ghostButtonClass}
                  disabled={syncing}
                  onClick={() => void syncTemplates()}
                >
                  {syncing ? "Sincronizando…" : "Sincronizar plantillas"}
                </button>
              </div>
              {template &&
                variables.map((v, i) => (
                  <Field
                    key={i}
                    label={`Variable {{${i + 1}}}`}
                    hint="Elige un dato por destinatario o escribe un texto fijo."
                  >
                    <select aria-label={`Dato para variable ${i + 1}`} className={inputClass}
                      value={Object.keys({ nombre: 1, ...quoteLabels }).find((key) => v === `{{${key}}}`) ?? ""}
                      onChange={(e) => setVariables((all) => all.map((x, j) => j === i ? (e.target.value ? `{{${e.target.value}}}` : "") : x))}>
                      <option value="">Texto personalizado</option>
                      {Object.entries({ nombre: "Nombre", ...quoteLabels }).map(([key, label]) => <option key={key} value={key}>{label}</option>)}
                    </select>
                    <input
                      className={inputClass}
                      maxLength={200}
                      value={v}
                      onChange={(e) =>
                        setVariables((all) => all.map((x, j) => (j === i ? e.target.value : x)))
                      }
                    />
                  </Field>
                ))}
              {needsQuotes && (
                <Field label="Excel de cotizaciones" hint={`Primera hoja: telefono, ${quoteKeys.join(", ")}. Una fila por teléfono. Incluye la moneda en el monto.`}>
                  <input type="file" accept=".xlsx,.xls" disabled={readingQuotes} onChange={async (e) => {
                    const file = e.target.files?.[0];
                    setQuotes([]); setConfirmed(false); setPreview(null); setError("");
                    if (!file) return;
                    setReadingQuotes(true);
                    try {
                      setQuotes(await readQuotes(file));
                    } catch (error) {
                      setError(error instanceof Error ? error.message : "No se pudo leer el Excel.");
                    } finally {
                      setReadingQuotes(false);
                    }
                  }} />
                  {quotes.length > 0 && <span className="text-xs">{quotes.length} cotizaciones cargadas</span>}
                </Field>
              )}
              {template && (
                <p className="whitespace-pre-line rounded-xl bg-emerald-50 p-3 text-sm text-emerald-900">
                  {template.body}
                </p>
              )}
            </div>
          ) : (
            <Field
              label="2 · Mensaje"
              hint="{{nombre}} · {{nombre|paciente}} con valor por defecto"
            >
              <textarea
                className={`${inputClass} h-24`}
                maxLength={1000}
                value={form.body}
                onChange={(e) => setForm({ ...form, body: e.target.value })}
              />
            </Field>
          )}
          <div>
            <span className="text-xs font-bold">3 · Audiencia</span>
            {official && <select className={inputClass} aria-label="Origen de destinatarios"
              value={direct ? "direct" : "crm"} onChange={(e) => {
                setDirect(e.target.value === "direct"); setConfirmed(false); setPreview(null);
              }}>
              <option value="crm">Contactos del CRM</option>
              <option value="direct">Números nuevos</option>
            </select>}
            {directMode && (
              <div className="mt-3 grid gap-2">
                {needsQuotes ? <p>Se usarán los números del Excel de cotizaciones.</p> :
                  <Field label="Números de WhatsApp" hint="Uno por línea o separados por comas. Para otros países incluye el código internacional.">
                    <textarea className={inputClass} rows={4} value={numbers}
                      onChange={(e) => { setNumbers(e.target.value); setPreview(null); setConfirmed(false); }} />
                  </Field>}
                <label><input type="checkbox" checked={confirmed} onChange={(e) => { setConfirmed(e.target.checked); setPreview(null); }} /> Confirmo que estas personas autorizaron recibir mensajes de Medical por WhatsApp.</label>
                {!needsQuotes && (
                  <label>
                    <input type="checkbox" checked={skipSent} onChange={(e) => { setSkipSent(e.target.checked); setPreview(null); }} />{" "}
                    Omitir a quienes ya recibieron esta misma plantilla en otra difusión.
                  </label>
                )}
              </div>
            )}
            <div className="mt-2 flex flex-wrap items-center gap-2">
              {!directMode && AUDIENCE_STATUSES.map(([value, label]) => {
                const on = statuses.includes(value);
                return (
                  <button
                    key={value}
                    type="button"
                    onClick={() =>
                      setStatuses(on ? statuses.filter((s) => s !== value) : [...statuses, value])
                    }
                    className={`rounded-full border px-3 py-1 text-xs font-semibold ${on ? "border-primary bg-primary-soft text-primary" : "border-line text-muted"}`}
                  >
                    {label}
                  </button>
                );
              })}
              {!directMode && <label className="ml-2 flex items-center gap-2 text-xs text-muted">
                Excluir contactados en los últimos
                <input
                  type="number"
                  min={0}
                  max={365}
                  className="w-16 rounded-lg border border-line px-2 py-1"
                  value={excludeDays}
                  onChange={(e) => setExcludeDays(Number(e.target.value))}
                />{" "}
                días
              </label>}
              <button type="button" className={ghostButtonClass} disabled={!directReady || (needsQuotes && (!quotes.length || readingQuotes))} onClick={() => void runPreview()}>
                Ver a cuántas personas llega
              </button>
            </div>
            {!directMode && <label className="mt-3 flex items-center gap-2 text-xs text-ink">
              <input
                type="checkbox"
                checked={requireConsent}
                onChange={(e) => setRequireConsent(e.target.checked)}
              />
              Solo contactos que autorizaron WhatsApp (se marca en la ficha del contacto)
            </label>}
            <p className="mt-2 text-[11px] text-muted">
              Siempre se excluye a quien pidió no recibir mensajes.
            </p>
            {preview && (
              <p className="mt-2 rounded-xl bg-slate-50 p-3 text-sm">
                Llegaría a <strong>{preview.count}</strong> personas
                {preview.sample.length
                  ? ` (por ejemplo ${preview.sample.map((s) => s.name || s.phone).join(", ")})`
                  : ""}
                .
                {!!preview.already_sent && ` ${preview.already_sent} ya recibieron esta plantilla y se omiten.`}
                {!!preview.opted_out && ` ${preview.opted_out} pidieron no recibir mensajes y se omiten.`}
              </p>
            )}
          </div>
          <button
            type="button"
            className={buttonClass}
            disabled={
              !form.name.trim() ||
              (official ? !templateReady : !form.body.trim()) ||
              !directReady || (!directMode && !statuses.length)
            }
            onClick={() => void create()}
          >
            4 · Crear borrador
          </button>
          <p className="text-[11px] text-muted">
            Crear el borrador no envía nada. Para enviar tendrás que confirmar el número exacto de
            destinatarios.
          </p>
        </div>
      )}
      <div className="overflow-x-auto rounded-2xl border border-line bg-white">
        <table className="w-full min-w-[620px] text-left text-sm">
          <thead className="text-[11px] uppercase tracking-wide text-muted">
            <tr>
              <th className="px-4 py-3">Difusión</th>
              <th className="px-2 py-3">Canal</th>
              <th className="px-2 py-3">Estado</th>
              <th className="px-2 py-3">Aceptados / total</th>
              <th className="px-2 py-3">Creada</th>
              <th />
            </tr>
          </thead>
          <tbody>
            {items.map((b) => (
              <tr key={b.id} className="border-t border-line">
                <td className="px-4 py-3 font-semibold">{b.name}</td>
                <td className="px-2 py-3 text-xs text-muted">
                  {channels.find((c) => c.id === b.channel_id)?.name ?? b.channel_id}
                </td>
                <td className="px-2 py-3">
                  <span
                    className={`rounded-full px-2.5 py-1 text-[11px] font-bold ${STATUS[b.status].style}`}
                  >
                    {STATUS[b.status].label}
                  </span>
                </td>
                <td className="px-2 py-3 text-xs">
                  {b.sent} / {b.total}
                </td>
                <td className="px-2 py-3 text-xs text-muted">{when(b.created_at)}</td>
                <td className="px-2 py-3 text-right">
                  <button type="button" className={ghostButtonClass} onClick={() => setOpen(b.id)}>
                    Abrir
                  </button>
                </td>
              </tr>
            ))}
            {!items.length && (
              <tr>
                <td colSpan={6} className="px-4 py-8 text-center text-sm text-muted">
                  Todavía no hay difusiones.
                </td>
              </tr>
            )}
          </tbody>
        </table>
      </div>
    </Section>
  );
}
