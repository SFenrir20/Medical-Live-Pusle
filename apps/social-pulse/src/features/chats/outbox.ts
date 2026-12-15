// One queue per mounted conversation. Never retry an ambiguous request automatically.
type Reply = { text: string; file?: File };
export function createOutbox() {
  const pending: Reply[] = [];
  return {
    get active() { return pending.length > 0; },
    async submit(
      reply: Reply,
      send: (text: string, file?: File) => Promise<boolean>,
      update: (items: Reply[]) => void,
      failed: (first: Reply, unsent: Reply[]) => void,
    ) {
      pending.push(reply);
      update([...pending]);
      if (pending.length > 1) return;
      while (pending.length) {
        const { text, file } = pending[0];
        let ok = false;
        try {
          ok = await send(text, file);
        } catch {
          // Treat a transport failure just like an unconfirmed response.
        }
        const first = pending.shift()!;
        if (!ok) failed(first, pending.splice(0));
        update([...pending]);
      }
    },
  };
}
