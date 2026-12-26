"use client";

import { useSyncExternalStore } from "react";

const subscribe = () => () => undefined;

// A time in the reader's own time zone and format. The server knows neither, and React needs the same text from the server
// and from the browser's first render, else it draws the whole page again (error 418). So both start with the time in UTC.
// The API keeps times in UTC, but with SQLite it sends them without a zone. JavaScript would read those as local time.
export function LocalTime({ value }: { value: string }) {
  const time = /T\d\d:\d\d[\d:.]*$/.test(value) ? `${value}Z` : value;
  const text = useSyncExternalStore(
    subscribe,
    () => new Date(time).toLocaleString(),
    () => `${(new Date(time).toJSON() ?? value).slice(0, 16).replace("T", " ")} UTC`,
  );
  return <time dateTime={time}>{text}</time>;
}
