import type { Board } from "./api";

const pending = (status: string) => status === "queued" || status === "sending";

export function pendingCards(board: Board | null, now = Date.now()) {
  const ids: number[] = [];
  for (const stage of board?.stages ?? []) {
    for (const { last } of stage.cards) {
      if (last?.id && last.direction === "out" && pending(last.status) &&
          last.at && Math.abs(now - Date.parse(last.at)) < 150000) ids.push(last.id);
    }
  }
  return ids;
}

// A reply, board refresh or late response can all overtake a pending lookup.
export function applyReceipts(board: Board, updates: { id: number; status: string }[]): Board {
  const statuses = new Map(updates.map(({ id, status }) => [id, status]));
  let changed = false;
  const stages = board.stages.map((stage) => {
    let edited = false;
    const cards = stage.cards.map((card) => {
      const last = card.last;
      if (!last?.id || last.direction !== "out" || !pending(last.status)) return card;
      const status = statuses.get(last.id);
      if (!status || pending(status)) return card;
      changed = edited = true;
      return { ...card, last: { ...last, status } };
    });
    return edited ? { ...stage, cards } : stage;
  });
  return changed ? { ...board, stages } : board;
}
