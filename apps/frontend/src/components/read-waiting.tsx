import type { UseQueryResult } from "@tanstack/react-query";

import { LiveStatus } from "@/components/live-status";

// What a learner reads while a read waits for the network. The read goes on by itself when the connection returns, so
// this has no button. It stands beside ReadFailure, which tells about the read before it.
export function ReadWaiting({ query, what }: { query: Pick<UseQueryResult, "isPaused">; what: string }) {
  return <LiveStatus>{query.isPaused ? `Waiting for a connection to load ${what}.` : null}</LiveStatus>;
}
