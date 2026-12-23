// One read of a page's data by the server, for one visit.
//
// The query cache outlives a visit, and initial data never replaces an answer that it holds. So a query that starts from
// the page's own read has its own entry, [name, pageRead.id], and gives firstShownAt(pageRead) as the time of that data
// (initialDataUpdatedAt). A new visit then shows what the server has just read, not an older answer. A mutation
// invalidates by the name alone, which covers the entry of every visit.
export type PageRead = { id: string };

// Called by a page on the server, once its reads are done.
export function newPageRead(): PageRead {
  return { id: crypto.randomUUID() };
}

const firstShown = new Map<string, number>();

// When this browser first showed the read, by its own clock. The query cache counts an answer's age on that clock, so the
// server's time would make every read old, or new for too long, where the two clocks differ. A page that the browser
// shows again from its history keeps the first time, so an old one is read again at once.
export function firstShownAt({ id }: PageRead): number {
  // The server shows each read once, so it keeps no list.
  if (typeof window === "undefined") {
    return Date.now();
  }
  const time = firstShown.get(id) ?? Date.now();
  firstShown.set(id, time);
  return time;
}
