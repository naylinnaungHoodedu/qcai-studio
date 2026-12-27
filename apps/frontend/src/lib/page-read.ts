// One visit of a page, and the server's read of its public data.
//
// The query cache outlives a visit, and initial data never replaces an answer that it holds. So a query that starts from
// the page's own read has its own entry, [name, pageRead.id], and gives firstShownAt(pageRead) as the time of that data
// (initialDataUpdatedAt). A new visit then shows what the server has just read, not an older answer. A mutation
// invalidates by the name alone, which covers the entry of every visit. What belongs to the learner is read only in the open
// page. Its entries have the id too, so a new visit never starts with an older answer.
export type PageRead = { id: string; readAt: number };

// Called once by a page on the server.
export function newPageRead(): PageRead {
  return { id: crypto.randomUUID(), readAt: Date.now() };
}

// The last reads that this browser has shown, the oldest first. A tab can stay open for weeks, so the list has a limit.
const KEPT_READS = 100;
const firstShown = new Map<string, { time: number; readAt: number }>();
// When the server made the newest read that the list has dropped. Compared only with the readAt of other reads.
let droppedUpTo = 0;

// When this browser first showed the read, by its own clock. The query cache counts an answer's age on that clock, so the
// server's time would make every read old, or new for too long, where the two clocks differ. A page that the browser
// shows again from its history keeps the first time, so an old one is read again at once. So is one that the list has
// dropped: it is no newer than droppedUpTo, and its time is 0, the oldest there is.
export function firstShownAt({ id, readAt }: PageRead): number {
  // The server shows each read once, so it keeps no list.
  if (typeof window === "undefined") {
    return Date.now();
  }
  const known = firstShown.get(id);
  if (known) {
    return known.time;
  }
  if (readAt <= droppedUpTo) {
    return 0;
  }
  const time = Date.now();
  firstShown.set(id, { time, readAt });
  for (const [oldest, dropped] of firstShown) {
    if (firstShown.size <= KEPT_READS) {
      break;
    }
    firstShown.delete(oldest);
    droppedUpTo = Math.max(droppedUpTo, dropped.readAt);
  }
  return time;
}
