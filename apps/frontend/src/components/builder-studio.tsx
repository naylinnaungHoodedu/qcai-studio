"use client";

import Link from "next/link";
import { useMutation, useQuery, useQueryClient, type UseQueryResult } from "@tanstack/react-query";
import { CSSProperties, KeyboardEvent, MouseEvent, ReactNode, useMemo, useState } from "react";

import {
  fetchBuilderFeed,
  fetchBuilderProfile,
  fetchBuilderScenarios,
  shareBuilderScenario,
  submitBuilderScenario,
} from "@/lib/api";
import { ignoreHeldKey } from "@/components/live-status";
import { ListPlaceholder } from "@/components/page-state";
import { getBuilderCanvasLayout, placeBuilderNode, removeBuilderNode } from "@/lib/builder";
import { firstShownAt, PageRead } from "@/lib/page-read";
import {
  formatBuilderFeedAuthorLabel,
  isSeededAuditFixtureUserId,
  SEEDED_DEMO_DISCLOSURE,
} from "@/lib/seeded-demo";
import { BuilderFeedItem, BuilderProfile, BuilderScenario, BuilderSubmissionResult } from "@/lib/types";

// null: the server's read failed.
type BuilderStudioProps = {
  initialScenarios: BuilderScenario[] | null;
  initialProfile: BuilderProfile | null;
  initialFeed: BuilderFeedItem[] | null;
  pageRead: PageRead;
};

function toErrorMessage(error: unknown, fallback: string): string {
  return error instanceof Error ? error.message : fallback;
}

function formatDateLabel(value: string): string {
  return new Date(value).toLocaleString();
}

function cx(...tokens: Array<string | false | null | undefined>): string {
  return tokens.filter(Boolean).join(" ");
}

// The parts of a query that say whether its read failed.
type BuilderRead = Pick<UseQueryResult<unknown>, "errorUpdateCount" | "isError" | "isFetching" | "isPending" | "refetch">;

// The last read gave no answer: it failed, or it waits for a network. A second try starts as "pending" again; it counts
// as failed until it has an answer, so the page does not go back to its first state, and the button keeps the focus.
function readFailed(read: BuilderRead): boolean {
  return read.isError || (read.isPending && (read.errorUpdateCount > 0 || !read.isFetching));
}

function TryAgain({ read, what }: { read: BuilderRead; what: string }) {
  async function tryAgain(event: MouseEvent<HTMLButtonElement>) {
    const button = event.currentTarget;
    // A read that is already on its way is waited for, not started twice.
    const { isSuccess } = await read.refetch({ cancelRefetch: false });
    // The button leaves with the failure, so the focus moves to the heading above what it brought.
    if (isSuccess && document.activeElement === button) {
      button.closest("section")?.querySelector("h2")?.focus({ preventScroll: true });
    }
  }
  return (
    <div className="button-row">
      <button className="secondary-button" onClick={tryAgain} onKeyDown={ignoreHeldKey} type="button">
        Try again<span className="sr-only">{` to load ${what}`}</span>
      </button>
    </div>
  );
}

// What a learner is told about a failed read. The live region is there in every state and empty while all is well, so a
// failure is announced and a page that loads is not. `unknown`: nothing is left to show from an earlier read.
function ReadNote({ read, unknown, what }: { read: BuilderRead; unknown: boolean; what: string }) {
  const failed = readFailed(read);
  const subject = what.charAt(0).toUpperCase() + what.slice(1);
  let status = "";
  if (failed && read.isFetching) {
    status = `Loading ${what} again...`;
  } else if (failed) {
    status = unknown
      ? `${subject} could not be loaded.`
      : `${subject} could not be updated. You see the last ones that were loaded.`;
  }
  return (
    // Without a list, the note keeps the space of the list's own placeholder.
    <div className={failed ? cx("stack", unknown && "list-placeholder") : "sr-only"} style={{ alignContent: "start", marginBottom: unknown ? 0 : 12 }}>
      <p className="muted" role="status">{status}</p>
      {failed ? <TryAgain read={read} what={what} /> : null}
    </div>
  );
}

export function BuilderStudio({ initialScenarios, initialProfile, initialFeed, pageRead }: BuilderStudioProps) {
  const queryClient = useQueryClient();
  const [selectedScenarioSlug, setSelectedScenarioSlug] = useState("");
  const [placements, setPlacements] = useState<Record<string, string>>({});
  const [selectedNodeId, setSelectedNodeId] = useState<string | null>(null);
  const [shareCaption, setShareCaption] = useState("Built a clean dependency graph under pressure.");
  const [lastResult, setLastResult] = useState<BuilderSubmissionResult | null>(null);
  const [errorMessage, setErrorMessage] = useState<string | null>(null);
  const [interactionMessage, setInteractionMessage] = useState(
    "Keyboard help: tab to a concept in the tray and press Enter to arm placement, then tab to a step's Place here button and press Enter or Space to place it.",
  );

  // The page's own read has its own entries (lib/page-read.ts), the same ones for the hero's cards (BuilderMetrics).
  const scenariosQuery = useQuery({
    queryKey: ["builder-scenarios", pageRead.id],
    queryFn: fetchBuilderScenarios,
    initialData: initialScenarios ?? undefined,
    initialDataUpdatedAt: firstShownAt(pageRead),
  });
  const profileQuery = useQuery({
    queryKey: ["builder-profile", pageRead.id],
    queryFn: fetchBuilderProfile,
    initialData: initialProfile ?? undefined,
    initialDataUpdatedAt: firstShownAt(pageRead),
  });
  const feedQuery = useQuery({
    queryKey: ["builder-feed", pageRead.id],
    queryFn: () => fetchBuilderFeed(),
    initialData: initialFeed ?? undefined,
    initialDataUpdatedAt: firstShownAt(pageRead),
  });

  const scenariosFailed = readFailed(scenariosQuery);
  const profileFailed = readFailed(profileQuery);
  const feedFailed = readFailed(feedQuery);
  const scenarios = useMemo(() => scenariosQuery.data ?? [], [scenariosQuery.data]);
  // An empty list that could not be read again counts as unknown too: something may have been added since.
  const scenariosUnknown = scenariosFailed && !scenarios.length;
  const scenarioMap = useMemo(() => new Map(scenarios.map((item) => [item.slug, item])), [scenarios]);
  const activeScenarioSlug =
    selectedScenarioSlug && scenarioMap.has(selectedScenarioSlug)
      ? selectedScenarioSlug
      : (scenarios.find((item) => item.unlocked && !item.completed) ?? scenarios[0])?.slug ?? "";
  const selectedScenario = scenarioMap.get(activeScenarioSlug) ?? scenarios[0];
  // Until the scenarios are known, the workbench says that it loads, as the page's own fallback does.
  const workbenchTitle =
    selectedScenario?.title ??
    (scenariosUnknown
      ? "Scenarios not loaded"
      : scenariosQuery.isLoading
        ? "Loading the workbench..."
        : "No scenario available");
  const selectedNode =
    selectedNodeId && selectedScenario
      ? selectedScenario.nodes.find((node) => node.id === selectedNodeId) ?? null
      : null;
  const canvasLayout = getBuilderCanvasLayout(selectedScenario?.slots ?? []);
  const canvasStyle = {
    // Without scenarios the canvas holds only a note, which has to fit a narrow screen.
    width: scenariosUnknown ? undefined : `${canvasLayout.width}px`,
    height: `${canvasLayout.height}px`,
    ["--builder-slot-width" as string]: `${canvasLayout.slotWidth}px`,
    ["--builder-slot-height" as string]: `${canvasLayout.slotHeight}px`,
  } as CSSProperties;

  const submitMutation = useMutation({
    mutationFn: ({ slug, map }: { slug: string; map: Record<string, string> }) => submitBuilderScenario(slug, map),
    onSuccess: (result) => {
      setLastResult(result);
      setErrorMessage(null);
      void queryClient.invalidateQueries({ queryKey: ["builder-scenarios"] });
      void queryClient.invalidateQueries({ queryKey: ["builder-profile"] });
      if (result.completed) {
        setShareCaption(`Completed ${selectedScenario?.title ?? "the dependency graph"} with a clean circuit.`);
      }
    },
    onError: (error) => {
      setErrorMessage(toErrorMessage(error, "Could not score the builder run."));
    },
  });

  const shareMutation = useMutation({
    mutationFn: ({ slug, caption, map }: { slug: string; caption: string; map: Record<string, string> }) =>
      shareBuilderScenario(slug, caption, map),
    onSuccess: () => {
      setErrorMessage(null);
      void queryClient.invalidateQueries({ queryKey: ["builder-feed"] });
      void queryClient.invalidateQueries({ queryKey: ["builder-profile"] });
    },
    onError: (error) => {
      setErrorMessage(toErrorMessage(error, "Could not share this learning map."));
    },
  });

  const placedNodeIds = useMemo(() => new Set(Object.values(placements)), [placements]);
  const availableNodes = selectedScenario
    ? selectedScenario.nodes.filter((node) => !placedNodeIds.has(node.id))
    : [];

  function setScenario(nextScenario: BuilderScenario) {
    if (!nextScenario.unlocked) {
      return;
    }
    setSelectedScenarioSlug(nextScenario.slug);
    setPlacements({});
    setSelectedNodeId(null);
    setLastResult(null);
    setErrorMessage(null);
    setInteractionMessage(`${nextScenario.title} loaded. Choose a concept, then place it into the circuit.`);
  }

  function handlePlacement(slotId: string, nodeId: string) {
    const placedNode = selectedScenario?.nodes.find((node) => node.id === nodeId);
    const slot = selectedScenario?.slots.find((item) => item.id === slotId);
    setPlacements((current) => placeBuilderNode(current, slotId, nodeId));
    setSelectedNodeId(null);
    setLastResult(null);
    setErrorMessage(null);
    setInteractionMessage(
      placedNode && slot
        ? `${placedNode.label} placed in ${slot.label}.`
        : "Concept placed in the selected step.",
    );
  }

  function removePlacement(slotId: string) {
    const slot = selectedScenario?.slots.find((item) => item.id === slotId);
    const nodeId = placements[slotId];
    const placedNode = selectedScenario?.nodes.find((node) => node.id === nodeId);
    setPlacements((current) => removeBuilderNode(current, slotId));
    setLastResult(null);
    setErrorMessage(null);
    setInteractionMessage(
      placedNode && slot
        ? `${placedNode.label} removed from ${slot.label}.`
        : "Placement removed from the circuit.",
    );
  }

  function resetBoard() {
    setPlacements({});
    setSelectedNodeId(null);
    setLastResult(null);
    setErrorMessage(null);
    setInteractionMessage("Workbench reset. All concepts are back in the tray.");
  }

  // Plan C9 (F11): Enter and Space act on the slot's own buttons ("Place here", the placed concept); Delete and
  // Backspace, pressed anywhere in the slot, remove its concept.
  function handleSlotKeyDown(event: KeyboardEvent<HTMLDivElement>, slotId: string) {
    if (event.key === "Delete" || event.key === "Backspace") {
      if (placements[slotId]) {
        event.preventDefault();
        removePlacement(slotId);
      }
    }
  }

  function placeSelectedNode(slotId: string) {
    if (selectedNodeId) {
      handlePlacement(slotId, selectedNodeId);
      return;
    }
    setInteractionMessage("Select a concept from the tray before placing it into a circuit step.");
  }

  function toggleSelectedNode(nodeId: string, label: string) {
    setSelectedNodeId((current) => {
      const next = current === nodeId ? null : nodeId;
      setInteractionMessage(
        next
          ? `${label} selected. Move to a circuit step's Place here button and press Enter or Space to place it.`
          : "Placement selection cleared.",
      );
      return next;
    });
  }

  // The two buttons that send are not disabled while they wait, because a disabled button loses the focus.
  function checkCircuit() {
    if (!selectedScenario || submitMutation.isPending) {
      return;
    }
    submitMutation.mutate({ slug: selectedScenario.slug, map: placements });
  }

  function shareMap() {
    if (!selectedScenario || !shareCaption.trim() || shareMutation.isPending) {
      return;
    }
    shareMutation.mutate({ slug: selectedScenario.slug, caption: shareCaption.trim(), map: placements });
  }

  // L81-2: the page renders the hero (its heading and BuilderMetrics) from its shell; the studio is the rest of the page.
  return (
    <>
      <div className="builder-stage-stack">
        <section className="panel builder-scenario-panel">
          <div className="panel-header">
            <div>
              <p className="eyebrow">Scenario ladder</p>
              <h2 tabIndex={-1}>Unlocked circuits</h2>
            </div>
          </div>
          <ReadNote read={scenariosQuery} unknown={scenariosUnknown} what="the scenarios" />
          <div className="builder-scenario-list">
            {scenariosUnknown ? null : (
              <>{scenariosQuery.isLoading ? <ListPlaceholder label="Loading scenarios..." /> : null}</>
            )}
            {scenarios.map((scenario) => (
              <button
                className={cx(
                  "builder-scenario-card",
                  scenario.slug === activeScenarioSlug && "is-selected",
                  !scenario.unlocked && "is-locked",
                )}
                disabled={!scenario.unlocked}
                key={scenario.slug}
                onClick={() => setScenario(scenario)}
                type="button"
              >
                <span className="eyebrow">{scenario.domain}</span>
                <strong>{scenario.title}</strong>
                <p>{scenario.summary}</p>
                <p className="muted">
                  {scenario.completed ? "Completed" : scenario.unlocked ? "Unlocked" : "Locked"} | best{" "}
                  {scenario.best_completion_percent}%
                </p>
              </button>
            ))}
          </div>
        </section>

        <section className="panel builder-workbench">
          <div className="panel-header">
            <div>
              <p className="eyebrow">Workbench</p>
              <h2 tabIndex={-1}>{workbenchTitle}</h2>
            </div>
            <div className="button-row">
              <span className="status-pill in_progress">{selectedScenario?.domain ?? (scenariosUnknown ? "Unknown" : "...")}</span>
              <span className="score-pill">
                {scenariosUnknown ? "Bonus points: unknown" : `${selectedScenario?.points_reward ?? "–"} bonus points`}
              </span>
            </div>
          </div>
          <div className="builder-workbench-toolbar">
            <p className="muted">
              Drag concepts into the circuit, or tap a concept and then tap a step. On smaller screens, swipe across
              the canvas to inspect the full loop before scoring it.
            </p>
            <div className="builder-workbench-pills">
              <span className="prompt-pill">
                {scenariosUnknown
                  ? "Steps: unknown"
                  : `${selectedScenario ? Object.keys(placements).length : "–"} / ${selectedScenario?.slots.length ?? "–"} placed`}
              </span>
              <span className={cx("prompt-pill", selectedNode && "is-armed")}>
                {selectedNode ? `Selected: ${selectedNode.label}` : "Select a concept to arm placement"}
              </span>
            </div>
          </div>
          <p className="builder-keyboard-help muted" id="builder-workbench-help">
            Keyboard: tab to a concept, press Enter to arm placement, then tab to a step&apos;s Place here button and
            press Enter or Space to place it. Use Delete or Backspace on a filled step to clear it.
          </p>
          <p className="sr-only" id="builder-workbench-status" role="status">
            {interactionMessage}
          </p>

          <div className="builder-grid">
            <div className="builder-canvas-frame">
              <div className="builder-canvas-scroll">
                <div className="builder-canvas" onDragOver={(event) => event.preventDefault()} style={canvasStyle}>
                  {selectedScenario ? (
                    <>
                      <svg
                        className="builder-lines"
                        preserveAspectRatio="none"
                        viewBox={`0 0 ${canvasLayout.width} ${canvasLayout.height}`}
                      >
                        {selectedScenario.connections.map((connection) => {
                          const fromSlot = canvasLayout.positions[connection.from_slot];
                          const toSlot = canvasLayout.positions[connection.to_slot];
                          if (!fromSlot || !toSlot) {
                            return null;
                          }
                          return (
                            <line
                              key={`${connection.from_slot}-${connection.to_slot}`}
                              x1={fromSlot.x}
                              y1={fromSlot.y}
                              x2={toSlot.x}
                              y2={toSlot.y}
                            />
                          );
                        })}
                      </svg>
                      {selectedScenario.slots.map((slot) => {
                        const nodeId = placements[slot.id];
                        const node = selectedScenario.nodes.find((item) => item.id === nodeId);
                          const slotIncorrect = lastResult?.incorrect_slots.includes(slot.id) ?? false;
                          const slotCorrect =
                            Boolean(node) && !slotIncorrect && lastResult?.scenario_slug === selectedScenario.slug;
                          const slotPosition = canvasLayout.positions[slot.id];
                          const slotStatusText = node
                            ? `${node.label}.`
                            : selectedNode
                              ? `Tap to place ${selectedNode.label}.`
                              : "Drop a concept here.";
                          // The scenarios' descriptions end with a full stop of their own; the name needs exactly one.
                          const slotDescription = slot.description.replace(/\.?$/, ".");
                          // Plan C9 (F11): the slot is a named group, not a button, so no control sits inside a button.
                          // It holds one explicit "Place here" button (while it is empty or a concept is chosen) and,
                          // once filled, the placed concept, which removes it. A tap or a drop on the slot still places.
                          return (
                            <div
                              aria-label={`${slot.label}. ${slotDescription} ${slotStatusText}`}
                              aria-describedby="builder-workbench-help builder-workbench-status"
                            className={cx(
                              "builder-slot",
                              selectedNode && "is-armed",
                              Boolean(node) && "has-node",
                              slotIncorrect && "is-incorrect",
                              slotCorrect && lastResult?.completed && "is-correct",
                            )}
                            key={slot.id}
                            onClick={() => {
                              if (selectedNodeId) {
                                handlePlacement(slot.id, selectedNodeId);
                              }
                            }}
                            onDragOver={(event) => event.preventDefault()}
                            onDrop={(event) => {
                              event.preventDefault();
                              const droppedNodeId = event.dataTransfer.getData("text/plain");
                              if (droppedNodeId) {
                                handlePlacement(slot.id, droppedNodeId);
                              }
                            }}
                            onKeyDown={(event) => handleSlotKeyDown(event, slot.id)}
                            role="group"
                            style={{
                              left: slotPosition?.leftPercent,
                              top: slotPosition?.topPercent,
                            }}
                          >
                            <span className="eyebrow">{slot.label}</span>
                            <strong>{slot.description}</strong>
                            {node ? (
                              <button
                                aria-keyshortcuts="Delete Backspace"
                                className="builder-node placed"
                                onClick={(event) => {
                                  event.stopPropagation();
                                  removePlacement(slot.id);
                                }}
                                style={{ backgroundColor: node.color }}
                                type="button"
                              >
                                {node.label}
                                <span className="sr-only">{`: remove from ${slot.label}`}</span>
                              </button>
                            ) : null}
                            {!node || selectedNode ? (
                              <button
                                aria-disabled={selectedNode ? undefined : true}
                                className="secondary-button builder-slot-place"
                                onClick={(event) => {
                                  event.stopPropagation();
                                  placeSelectedNode(slot.id);
                                }}
                                type="button"
                              >
                                Place here
                                <span className="sr-only">
                                  {selectedNode ? `: ${selectedNode.label} in ${slot.label}` : `: ${slot.label}`}
                                </span>
                              </button>
                            ) : null}
                          </div>
                        );
                      })}
                    </>
                  ) : scenariosUnknown ? (
                    <article className="empty-state-card">
                      <strong>The scenarios are not loaded</strong>
                      <p className="muted">The circuit appears here once the scenarios are loaded.</p>
                      <TryAgain read={scenariosQuery} what="the scenarios" />
                    </article>
                  ) : scenariosQuery.isLoading ? null : (
                    <article className="empty-state-card">
                      <strong>No scenario available yet</strong>
                      <p className="muted">
                        The builder could not load an unlocked scenario for this request. Refresh the page to retry the
                        current guest session.
                      </p>
                    </article>
                  )}
                </div>
              </div>
            </div>

            <div className="stack builder-side-stack">
              <div className="panel inset-panel builder-selection-card">
                <p className="eyebrow">Placement mode</p>
                {selectedNode ? (
                  <>
                    <strong>{selectedNode.label}</strong>
                    <p className="muted">
                      Select a highlighted step to place this concept, or drag it directly into the circuit.
                    </p>
                    <div className="button-row">
                      <button className="secondary-button" onClick={() => setSelectedNodeId(null)} type="button">
                        Clear selection
                      </button>
                    </div>
                  </>
                ) : (
                  <p className="muted">
                    Choose a concept from the tray to activate touch-friendly or keyboard placement. Drag-and-drop
                    remains available on desktop.
                  </p>
                )}
              </div>

              <div className="panel inset-panel">
                <p className="eyebrow">Concept tray</p>
                <div className="builder-node-tray">
                  {availableNodes.map((node) => (
                    <button
                      aria-pressed={selectedNodeId === node.id}
                      aria-describedby="builder-workbench-help builder-workbench-status"
                      className={cx("builder-node", selectedNodeId === node.id && "is-selected")}
                      draggable
                      key={node.id}
                      onClick={() => toggleSelectedNode(node.id, node.label)}
                      onDragStart={(event) => event.dataTransfer.setData("text/plain", node.id)}
                      style={{ backgroundColor: node.color }}
                      type="button"
                    >
                      <strong>{node.label}</strong>
                      <span>{node.description}</span>
                    </button>
                  ))}
                  {selectedScenario && !availableNodes.length ? <p className="muted">All concepts have been placed on the graph.</p> : null}
                </div>
              </div>

              <div className="button-row">
                <button
                  aria-disabled={submitMutation.isPending}
                  className="primary-button"
                  onClick={checkCircuit}
                  onKeyDown={ignoreHeldKey}
                  type="button"
                >
                  {submitMutation.isPending ? "Scoring..." : "Check circuit"}
                </button>
                <button className="secondary-button" onClick={resetBoard} type="button">
                  Reset board
                </button>
              </div>

              {lastResult ? (
                <article className="builder-result-card">
                  <p className="eyebrow">Latest result</p>
                  <h3>
                    {lastResult.completed ? "Circuit complete" : "Partial circuit"} | {lastResult.completion_percent}%
                  </h3>
                  <p>
                    {lastResult.correct_slots} / {lastResult.total_slots} slots matched | +{lastResult.points_earned} points
                  </p>
                  <p className="muted">
                    Streak {lastResult.current_streak} | badges {lastResult.badges.join(", ") || "none yet"}
                  </p>
                  {lastResult.unlocked_next_slug ? (
                    <p className="muted">Unlocked next scenario: {lastResult.unlocked_next_slug}</p>
                  ) : null}
                </article>
              ) : null}

              <div className="panel inset-panel">
                <p className="eyebrow">Share this map</p>
                <textarea
                  aria-label="Caption for the shared learning map"
                  className="note-input"
                  onChange={(event) => setShareCaption(event.target.value)}
                  rows={3}
                  value={shareCaption}
                />
                <div className="button-row">
                  <button
                    aria-disabled={shareMutation.isPending}
                    className="secondary-button"
                    disabled={!(lastResult?.completed || selectedScenario?.completed)}
                    onClick={shareMap}
                    onKeyDown={ignoreHeldKey}
                    type="button"
                  >
                    {shareMutation.isPending ? "Sharing..." : "Publish to feed"}
                  </button>
                </div>
              </div>

              {errorMessage ? <p className="muted">{errorMessage}</p> : null}
            </div>
          </div>
        </section>
      </div>

      <div className="game-grid">
        <section className="panel">
          <div className="panel-header">
            <div>
              <p className="eyebrow">Badge rack</p>
              <h2 tabIndex={-1}>Retention loop</h2>
            </div>
          </div>
          <ReadNote read={profileQuery} unknown={profileFailed && !profileQuery.data} what="your points and badges" />
          <div className="builder-badge-row">
            {profileFailed ? null : (
              <>{profileQuery.isLoading ? <ListPlaceholder label="Loading badges..." /> : null}</>
            )}
            {(profileQuery.data?.badges ?? []).map((badge) => (
              <span className="status-pill completed" key={badge}>
                {badge}
              </span>
            ))}
            {!profileQuery.isLoading && !profileQuery.data?.badges.length ? (
              profileFailed ? null : <p className="muted">Complete and share maps to unlock badges.</p>
            ) : null}
          </div>
        </section>

        <section className="panel">
          <div className="panel-header">
            <div>
              <p className="eyebrow">Social feed</p>
              <h2 tabIndex={-1}>Published learning maps</h2>
            </div>
          </div>
          <p className="muted">
            {SEEDED_DEMO_DISCLOSURE} Review the <Link href="/audit-fixtures">audit fixtures</Link> to trace the
            fictional personas used for seeded examples.
          </p>
          <div className="stack">
            <ReadNote read={feedQuery} unknown={feedFailed && !feedQuery.data?.length} what="the shared maps" />
            {feedFailed ? null : (
              <>{feedQuery.isLoading ? <ListPlaceholder label="Loading shared maps..." /> : null}</>
            )}
            {(feedQuery.data ?? []).map((item: BuilderFeedItem) => (
              <article className="citation-card" key={item.id}>
                <strong>{item.scenario_title}</strong>
                <p className="muted">
                  {formatBuilderFeedAuthorLabel(item.public_handle)} | {item.completion_percent}% | {formatDateLabel(item.created_at)}
                </p>
                {isSeededAuditFixtureUserId(item.public_handle) ? <span className="status-pill">Seeded demo</span> : null}
                <p>{item.caption}</p>
              </article>
            ))}
            {!feedQuery.isLoading && !feedQuery.data?.length ? (
              feedFailed ? null : (
                <article className="empty-state-card">
                  <strong>No shared maps yet</strong>
                  <p className="muted">
                    This deployment has not accumulated community builder activity yet. Solve a circuit and publish the
                    first shared learning map.
                  </p>
                  <div className="button-row">
                    <button className="primary-button" onClick={checkCircuit} onKeyDown={ignoreHeldKey} type="button">
                      Check current circuit
                    </button>
                    <Link className="secondary-button" href="/account">
                      Open account options
                    </Link>
                  </div>
                </article>
              )
            ) : null}
          </div>
        </section>
      </div>
    </>
  );
}

type BuilderMetricsProps = Omit<BuilderStudioProps, "initialFeed">;

// L81-2: the hero's cards. They stream in apart from the studio, inside the page's own Suspense boundary, and read the
// studio's own queries, so a scored or shared map updates them as it did when the studio rendered them.
export function BuilderMetrics({ initialScenarios, initialProfile, pageRead }: BuilderMetricsProps) {
  const profileQuery = useQuery({
    queryKey: ["builder-profile", pageRead.id],
    queryFn: fetchBuilderProfile,
    initialData: initialProfile ?? undefined,
    initialDataUpdatedAt: firstShownAt(pageRead),
  });
  const scenariosQuery = useQuery({
    queryKey: ["builder-scenarios", pageRead.id],
    queryFn: fetchBuilderScenarios,
    initialData: initialScenarios ?? undefined,
    initialDataUpdatedAt: firstShownAt(pageRead),
  });
  const profile = profileQuery.data;
  const profileFailed = readFailed(profileQuery);
  const scenariosFailed = readFailed(scenariosQuery);
  // Without an answer, a card shows "–" while the read runs and "Unknown" once it has failed. The studio's own notes
  // announce the failure and hold the button; the cards only say it, in the place of their usual text.
  const missing = profileFailed ? "Unknown" : undefined;
  const total = scenariosQuery.data?.length;
  const solved = profile?.completed_scenarios;
  const totalUnknown = scenariosFailed && !total;
  let progressNote: string | undefined;
  if ((profileFailed && !profile) || totalUnknown) {
    progressNote = `Solved: ${solved ?? (profileFailed ? "unknown" : "–")}. Scenarios: ${totalUnknown ? "unknown" : total ?? "–"}.`;
  } else if (profileFailed || scenariosFailed) {
    progressNote = `Last loaded: ${solved ?? "–"} of ${total ?? "–"} scenarios solved.`;
  }
  const kept = profile ? "The last value that was loaded." : null;
  return (
    <BuilderMetricGrid
      percent={profile?.completion_percent ?? missing}
      points={profile?.total_points ?? missing}
      pointsNote={profileFailed ? kept ?? "Your points could not be loaded. Try again under Badge rack." : undefined}
      progressNote={progressNote}
      solved={solved}
      streak={profile?.current_streak ?? missing}
      streakNote={profileFailed ? kept ?? "Your streak could not be loaded. Try again under Badge rack." : undefined}
      total={total}
    />
  );
}

type BuilderMetricGridProps = {
  points?: ReactNode;
  streak?: ReactNode;
  percent?: ReactNode;
  solved?: ReactNode;
  total?: ReactNode;
  // Each stands in the place of the card's usual text.
  pointsNote?: string;
  streakNote?: string;
  progressNote?: string;
};

// The hero's three cards. Without values they are the page's placeholder: the same cards, "–" for each figure.
export function BuilderMetricGrid({
  points = "–",
  streak = "–",
  percent = "–",
  solved = "–",
  total = "–",
  pointsNote = "myCred-style progression without leaving the learning flow.",
  streakNote = "Consecutive completed circuits before the first miss.",
  progressNote,
}: BuilderMetricGridProps) {
  return (
    <div className="builder-metric-grid">
      <article className="metric-card">
        <span className="eyebrow">Total points</span>
        <strong>{points}</strong>
        <p>{pointsNote}</p>
      </article>
      <article className="metric-card">
        <span className="eyebrow">Current streak</span>
        <strong>{streak}</strong>
        <p>{streakNote}</p>
      </article>
      <article className="metric-card">
        <span className="eyebrow">Course builder progress</span>
        <strong>{percent === "Unknown" ? percent : <>{percent}%</>}</strong>
        <p>{progressNote ?? <>{solved} of {total} scenarios fully solved.</>}</p>
      </article>
    </div>
  );
}
