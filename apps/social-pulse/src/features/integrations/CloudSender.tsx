import { useEffect, useState } from "react";
import { chatApi, problem } from "@/features/chats/api";

export function CloudSender() {
  const [phone, setPhone] = useState("");
  const [error, setError] = useState("");
  useEffect(() => {
    const request = new AbortController();
    chatApi.cloudSender(request.signal)
      .then((sender) => { if (!request.signal.aborted) setPhone(sender.phone); })
      .catch((e) => {
        if (!request.signal.aborted) setError(problem(e, "No se pudo consultar el remitente."));
      });
    return () => request.abort();
  }, []);
  return (
    <p className="mt-2 text-sm" role="status">
      {error || (phone ? `Número remitente de WhatsApp Cloud: ${phone}` : "Consultando remitente en Meta…")}
    </p>
  );
}
