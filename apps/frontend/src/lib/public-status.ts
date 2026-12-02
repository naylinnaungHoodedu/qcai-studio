export const FEATURE_AVAILABILITY = [
  {
    title: "Curriculum and lesson reading",
    status: "Available now",
    detail:
      "Modules, lessons, syllabus, About, Attribution, and the new Simulations hub are public and fully reachable without sign-in.",
  },
  {
    title: "Search and Q&A",
    status: "Available",
    detail:
      "Search uses lexical retrieval over the course text. Q&A answers only by quoting approved course sources word for word, or says it cannot answer. The Teaching Assistant does the same; while AI answers are switched on it may instead give an answer written by Claude, labelled \"AI-generated answer (Claude)\", using authored lessons and, if ebook excerpts are switched on, matching passages from whichever of the three approved ebooks are enabled, with sources listed. No answer is marked as verified.",
  },
  {
    title: "Practice surfaces",
    status: "Guest mode",
    detail:
      "Dashboard, projects, builder, and arena are usable in a browser guest session. Cross-device continuity still depends on authenticated identity being configured on the deployment.",
  },
  {
    title: "Persistent identity",
    status: "Environment-gated",
    detail:
      "Auth0-backed sign-in is prepared in the codebase, but the public deployment currently prioritizes guest-first evaluation unless client-side Auth0 variables are exposed.",
  },
] as const;

export const RECENT_UPDATES = [
  {
    date: "March 30, 2026",
    title: "Expanded the curriculum with five hardware-constrained modules",
    detail:
      "The public course now adds dedicated modules for hardware-constrained learning foundations, model families, intermediate programming, advanced software development, and quantum finance programming.",
  },
  {
    date: "March 29, 2026",
    title: "Activated live browser simulations",
    detail:
      "The simulations page now ships browser-playable labs for all sixteen verified concepts, alongside corrected notes, architecture guidance, and the longer-term rollout plan.",
  },
  {
    date: "March 28, 2026",
    title: "Improved public curriculum trust surfaces",
    detail:
      "Modules, About, Attribution, Account, sitemap, metadata, and lesson navigation were tightened so visitors can evaluate the platform without hidden assumptions.",
  },
  {
    date: "March 28, 2026",
    title: "Fixed deployment and syllabus presentation issues",
    detail:
      "Manifest hygiene, transcript fallback labeling, guest-session documentation, and syllabus citation duplication were corrected and redeployed.",
  },
] as const;

export const EXPANSION_ROADMAP = [
  {
    title: "Deepen the expanded eleven-module curriculum",
    detail:
      "The public course now covers eleven modules. The next visible step is to add more lessons, labs, and assessments inside each module instead of only increasing the top-level module count.",
  },
  {
    title: "Persist and instrument the simulation layer",
    detail:
      "The live browser labs now exist. The next step is to persist simulation sessions, resolve citations per state, and wire analytics into learner dashboards and arena-style challenges.",
  },
  {
    title: "Add completion signals learners can carry forward",
    detail:
      "The product already uses portfolio-style rubrics. The next step is a completion badge and exportable portfolio summary that can travel outside the platform.",
  },
  {
    title: "Harden public-experience operations",
    detail:
      "Mobile-specific UX testing, Lighthouse-based regression monitoring, and broader discoverability work remain active follow-up items rather than hidden backlog.",
  },
] as const;

export const COMPLETION_SIGNAL_NOTES = [
  "Current completion signal: rubric-backed project submissions and peer reviews tied to the public curriculum.",
  "Planned upgrade: completion badge and portfolio export so learners can carry evidence of work beyond the platform itself.",
] as const;
