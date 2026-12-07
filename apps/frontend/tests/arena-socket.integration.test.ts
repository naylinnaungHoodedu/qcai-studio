import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { dirname, resolve } from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";

const TEST_DIR = dirname(fileURLToPath(import.meta.url));
const ARENA_PANEL_SOURCE = readFileSync(resolve(TEST_DIR, "../src/components/arena-panel.tsx"), "utf8");
const API_SOURCE = readFileSync(resolve(TEST_DIR, "../src/lib/api.ts"), "utf8");

// Plan task 1.4: the API takes the player from a session ticket, so the browser never asserts an identity.
test("the arena socket offers the session ticket as a subprotocol, never in the URL", () => {
  assert.match(ARENA_PANEL_SOURCE, /ticket = await requestArenaTicket\(\)/);
  assert.match(ARENA_PANEL_SOURCE, /new WebSocket\(url, \[ticket\.protocol, ticket\.ticket\]\)/);
  assert.doesNotMatch(ARENA_PANEL_SOURCE, /searchParams\.set\("(?:player_id|ticket)"/);
  assert.match(API_SOURCE, /apiFetch<ArenaTicket>\("\/arena\/ticket", \{ method: "POST" \}\)/);
});

test("the arena panel deletes the old browser-chosen player id and reads its own profile", () => {
  assert.match(ARENA_PANEL_SOURCE, /localStorage\.removeItem\(LEGACY_PLAYER_ID_STORAGE_KEY\)/);
  assert.doesNotMatch(ARENA_PANEL_SOURCE, /localStorage\.setItem\(LEGACY_PLAYER_ID_STORAGE_KEY/);
  assert.match(ARENA_PANEL_SOURCE, /queryFn: fetchOwnArenaProfile/);
  assert.doesNotMatch(ARENA_PANEL_SOURCE, /player_id/);
});

// PR #76: the server voids a ranked match that ended before it reached both players and queues the learner again,
// so a queue status can follow a challenge. The panel then drops the abandoned match, its round and band included.
test("a queue status clears the abandoned match's challenge and clock", () => {
  const handler = ARENA_PANEL_SOURCE.match(/if \(message\.type === "queue_status"\) \{([\s\S]*?)\r?\n {6}\}/)?.[1] ?? "";
  // The round and the band go back to the values the panel starts with.
  const initialRound = ARENA_PANEL_SOURCE.match(/const \[roundNumber, setRoundNumber\] = useState\((\d+)\);/)?.[1];
  const initialBand = ARENA_PANEL_SOURCE.match(/const \[difficultyBand, setDifficultyBand\] = useState\((\d+)\);/)?.[1];
  assert.ok(initialRound !== undefined && initialBand !== undefined, "the round and band start values");
  for (const reset of [
    "setChallenge(null);",
    "setRoundResult(null);",
    "setPlayers([]);",
    "setRoundStartedAt(null);",
    "setRoundDurationSeconds(0);",
    'setPendingAnswer("");',
    `setRoundNumber(${initialRound});`,
    `setDifficultyBand(${initialBand});`,
  ]) {
    assert.ok(handler.includes(reset), reset);
  }
});
