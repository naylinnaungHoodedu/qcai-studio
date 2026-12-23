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
      "Search uses lexical retrieval over the course text. Q&A answers only by quoting approved course sources word for word, or says it cannot answer. The Teaching Assistant does the same; while AI answers are switched on it may instead give an answer written by Claude, labelled \"Grounded AI response\", from the course lessons and short readings it lists as sources. No answer is marked as verified.",
  },
  {
    title: "Practice surfaces",
    status: "Guest mode",
    detail:
      "Dashboard, projects, and builder are usable as a guest, without an account. Guest activity is linked to this browser. The arena is offline for now: no match can start. The leaderboard remains available to view.",
  },
  {
    title: "Persistent identity",
    status: "Available",
    detail:
      "Anyone can create an account with email on the Account page and use it on more than one device. External sign-in through Auth0 is shown only on a deployment that configures it.",
  },
] as const;

// Newest first. From November 2026 on, each date is the day a record in deploy/records shows the change in production.
export const RECENT_UPDATES = [
  {
    date: "December 14, 2026",
    title: "Published records of automated accessibility checks",
    detail:
      "The Accessibility page shows the newest dated record of the automated browser checks and lists the accessibility work that is not done. Automated checks cannot show that a page meets the accessibility guidelines.",
  },
  {
    date: "December 3, 2026",
    title: "Added course readings to the Teaching Assistant",
    detail:
      "While AI answers are switched on, the Teaching Assistant can also use short course readings. Each reading names the pages of its source.",
  },
  {
    date: "December 2, 2026",
    title: "Added AI answers to the Teaching Assistant",
    detail:
      "While AI answers are switched on, the Teaching Assistant may give an answer written by Claude from the course lesson text. Each of these answers carries an AI label and lists that text as its sources. No answer is marked as verified.",
  },
  {
    date: "December 1, 2026",
    title: "Made fourteen companion videos available",
    detail:
      "Fourteen AI-generated companion videos can be watched in the lessons. A note beside each player says that the video is AI-generated. The videos are learning resources, not sources.",
  },
  {
    date: "November 18, 2026",
    title: "Withheld older stored answers",
    detail:
      "Answers that Q&A and the Teaching Assistant stored before the November 17 change are withheld. The history shows a notice in their place, and your own questions stay.",
  },
  {
    date: "November 17, 2026",
    title: "Changed how answers, quizzes, and the arena work",
    detail:
      "Q&A and the Teaching Assistant began to answer only by quoting approved course sources word for word, or to say that they cannot answer. Quiz scores are worked out on the server. Arena matches were switched off.",
  },
  {
    date: "November 17, 2026",
    title: "Added a light theme and plain-language explanations",
    detail:
      "The site has an optional light theme and short plain-language explanations of key course terms. Projects moved into the Practice menu.",
  },
  {
    date: "March 30, 2026",
    title: "Expanded the curriculum with five hardware-constrained modules",
    detail:
      "The public course now adds dedicated modules for hardware-constrained learning foundations, model families, intermediate programming, advanced software development, and quantum finance programming. The simulations page also gained eighteen academy labs.",
  },
  {
    date: "March 29, 2026",
    title: "Activated live browser simulations",
    detail:
      "The simulations page now ships browser-playable labs for all sixteen course studios, alongside corrected notes, architecture guidance, and the longer-term rollout plan.",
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
      "Mobile-specific UX testing and broader discoverability work remain active follow-up items rather than hidden backlog.",
  },
] as const;

export const COMPLETION_SIGNAL_NOTES = [
  "Current completion signal: rubric-backed project submissions and peer reviews tied to the public curriculum.",
  "Planned upgrade: completion badge and portfolio export so learners can carry evidence of work beyond the platform itself.",
] as const;
