import { randomUUID } from "node:crypto";

import type { Metadata } from "next";

import { ArenaPanel } from "@/components/arena-panel";
import { fetchArenaLeaderboard, fetchArenaStatus, getApiBaseUrl } from "@/lib/api";
import { buildPageMetadata } from "@/lib/metadata";
import { ArenaLeaderboardEntry, ArenaStatus } from "@/lib/types";

export const dynamic = "force-dynamic";
export const metadata: Metadata = buildPageMetadata({
  title: "AI & Quantum Arena",
  description:
    "The leaderboard of the QC+AI arena. A match can start only while the arena is switched on.",
  path: "/arena",
  index: false,
});

// The page's two reads for one visit, with an id and the time, so that the panel can tell them from an earlier visit's.
async function readArena() {
  const [leaderboardResult, statusResult] = await Promise.allSettled([
    fetchArenaLeaderboard(),
    fetchArenaStatus(),
  ]);
  // null, not an empty list: a failed read does not show that the leaderboard is empty.
  const initialLeaderboard: ArenaLeaderboardEntry[] | null =
    leaderboardResult.status === "fulfilled" ? leaderboardResult.value : null;
  const initialStatus: ArenaStatus | null =
    statusResult.status === "fulfilled" ? statusResult.value : null;
  return { initialLeaderboard, initialStatus, pageRead: { id: randomUUID(), at: Date.now() } };
}

export default async function ArenaPage() {
  const browserApiBaseUrl = process.env.NEXT_PUBLIC_API_BASE_URL || getApiBaseUrl();
  return <ArenaPanel apiBaseUrl={browserApiBaseUrl} {...await readArena()} />;
}
