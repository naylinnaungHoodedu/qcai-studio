"use client";

import { useSyncExternalStore } from "react";

import { utcText, withZone } from "@/lib/utc-time";

const subscribe = () => () => undefined;

// A time in the reader's own time zone and format. The server knows neither, and React needs the same text from the server
// and from the browser's first render, else it draws the whole page again (error 418). So both start with the time in UTC.
export function LocalTime({ value }: { value: string }) {
  const time = withZone(value);
  const text = useSyncExternalStore(
    subscribe,
    () => new Date(time).toLocaleString(),
    () => utcText(value),
  );
  return <time dateTime={time}>{text}</time>;
}
