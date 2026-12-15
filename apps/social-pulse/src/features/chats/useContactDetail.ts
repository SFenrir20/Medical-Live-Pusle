import { useEffect, useRef, useState } from "react";
import { chatApi, type ConversationItem, type CrmDetail, problem } from "./api";
import { pollVisible } from "./polling";

// The claim response is authoritative. Loading notes and schedules must not delay replying.
export function useContactDetail(id: number | null, item: ConversationItem | null) {
  const [detail, setDetail] = useState<CrmDetail | null>(null);
  const [detailError, setDetailError] = useState("");
  const [claimed, setClaimed] = useState<{ id: number; advisor_id: string } | null>(null);
  const [revision, refresh] = useState(0);
  const current = useRef(id);
  current.current = id;

  useEffect(() => {
    setClaimed((old) => (old?.id === id ? old : null));
    setDetailError("");
    if (!id) return;
    return pollVisible(
      async (signal) => {
        const crm = await chatApi.detail(id, signal);
        if (signal.aborted) return;
        setClaimed(null);
        setDetailError("");
        setDetail((old) => (old && JSON.stringify(old) === JSON.stringify(crm) ? old : crm));
      },
      6000,
      (e) => setDetailError(problem(e, "No se pudo actualizar la ficha. Reintentando…")),
      0,
      { wants: (event) => event.k === "r" || (event.c === id && event.k !== "s"), gap: 500 },
    );
  }, [id, revision]);

  const take = async () => {
    if (!id) return;
    const result = await chatApi.claim(id).catch((error) => {
      // Even a timeout can follow a committed assignment. Recheck without reposting.
      if (current.current === id) refresh((n) => n + 1);
      throw error;
    });
    if (current.current !== id || result.id !== id || !result.advisor_id) return;
    refresh((n) => n + 1);
    setClaimed(result);
    setDetail((old) =>
      old?.id === id
        ? { ...old, advisor_id: result.advisor_id, advisor_name: null, is_mine: true, can_edit: true }
        : old,
    );
  };

  const contact =
    item && claimed?.id === item.id
      ? { ...item, advisor_id: claimed.advisor_id, advisor_name: null, is_mine: true }
      : item;
  return { detail, setDetail, detailError, setDetailError, contact, take };
}
