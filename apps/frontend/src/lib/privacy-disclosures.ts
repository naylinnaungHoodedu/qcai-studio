export const RETENTION_SCHEDULE = [
  {
    dataClass: "Duplicate AI tutor requests",
    personalData: "When duplicate-request protection is active, we keep a fingerprint of the submission key and its expiry. The fingerprint contains no name or question text.",
    retention: "7 days after the submission key expires, including if you erase your account during that period.",
    trigger: "Account erasure removes your link to the cached reply. The retention job removes expired reply copies and deletes each fingerprint once its seven-day period ends.",
  },
  {
    dataClass: "AI tutor billing",
    personalData: "Restricted billing records contain charges and usage counts. They contain no learner identifier, question or answer.",
    retention: "13 calendar months after the invoice closes for the original UTC billing month.",
    trigger: "Erasing your account removes its replay link. The retention job deletes final billing records when their retention period ends. Outstanding charges remain until settled.",
  },
  {
    dataClass: "Guest continuity cookies",
    personalData: "Random guest identifier in a server-signed token, and a CSRF token derived from it.",
    retention: "365 days from issuance or refresh.",
    trigger: "Expires automatically or is replaced when the guest session is reset.",
  },
  {
    dataClass: "Guest-linked study activity",
    personalData: "Notes, quiz attempts, builder runs, project drafts, progress, and analytics tied to a guest ID.",
    retention: "Up to 365 days.",
    trigger: "Automatic retention cleanup removes stale guest records older than one year.",
  },
  {
    dataClass: "Local account sessions",
    personalData: "Session token hash, CSRF token, and expiry metadata.",
    retention: "30 days maximum or until logout.",
    trigger: "Logout, session expiry, or startup cleanup for expired sessions.",
  },
  {
    dataClass: "Local account and learner records",
    personalData: "Email, password hash, notes, quiz history, builder activity, projects, peer reviews, and learner profile data.",
    retention: "Until the user deletes the account or requests removal.",
    trigger: "Delete-account flow removes the local account and the linked learner records in the live app.",
  },
  {
    dataClass: "Public web-vitals telemetry",
    personalData:
      "The page's route template (such as /lessons/[slug], never the address you visited), the metric's name, value, change and rating, the site build it was measured on, whether the screen was phone or desktop width, how the page was opened, the connection type, and a random id for the measurement.",
    retention: "30 days.",
    trigger: "Automatic retention cleanup removes older browser-performance samples.",
  },
  {
    dataClass: "Support requests",
    personalData: "Name, email address, organization, message, page URL, request type, and user-agent string.",
    retention: "540 days.",
    trigger: "Automatic retention cleanup removes older support records after the review/support window closes.",
  },
  {
    dataClass: "Rate-limit and sign-in lockout counters",
    personalData:
      "A keyed one-way digest of the account or guest ID, the network address or the sign-in email, with a request count. No raw ID, address or email is stored.",
    retention:
      "Until the counting window ends: at most one hour, 15 minutes for a sign-in lockout, or the end of the UTC day for the Teaching Assistant's daily count of AI-generated answers.",
    trigger: "A counter restarts when its window ends, and automatic retention cleanup removes ended windows.",
  },
  {
    dataClass: "Security event log",
    personalData:
      "Sign-ins, sign-ups, account deletions, rejected credentials, blocked or rate-limited requests and administrator actions on guest sessions: the event, time, outcome and role, with keyed one-way digests of the account or guest ID and of the network address. No name, email address or raw ID is stored.",
    retention: "365 days.",
    trigger:
      "Automatic retention cleanup removes older events. Events cannot be edited or deleted sooner, including on account deletion; a deleted account's digest no longer matches any stored ID. Each event is also written to the hosting provider's logs without either digest: the event, time, outcome, role and technical details such as the route, status code or reason, never an ID, address or email.",
  },
  {
    dataClass: "Tutor response ledger",
    personalData:
      "For each tutor answer, and each answer to a question asked in a lesson's Q&A panel: which course passages the search matched for your question, with their match scores and positions in the source; which approved passages were quoted, and the quotations; the decision and version stamps. Where the tutor also runs its internal two-step answer check (never shown to you), that record also holds the ids of the tutor messages your question was taken from. A tutor answer's record is linked to your tutor turn by a random id. A Q&A answer's record has no id that names you, but while your Q&A history is kept it can be matched to it, because both hold the same quoted answer, saved moments apart. No name, email, account id or question text.",
    retention: "Kept as an audit record; the retention period is an open owner decision.",
    trigger:
      "Deleting your account deletes your tutor turns and your Q&A history, so these records can no longer be tied to you; for a guest, automatic retention cleanup does the same for history older than one year. Records cannot be edited or deleted.",
  },
  {
    dataClass: "Teaching Assistant (AI)",
    personalData:
      "Only while AI-generated answers are switched on: the text of your question, with an earlier question from the same conversation when yours refers back to it, and the course passages that match either one, or the lesson you are on when you ask about it, are sent to Anthropic, which processes them as our processor to write the answer with its Claude model. Your account's name, email and id, your thread id, progress and other history are not sent. Email addresses, phone numbers, IP addresses, web addresses carrying credentials, credential parameters in a web address (such as token= or password=) and API keys and access tokens in common formats typed into a question are removed before it is sent; other personal details typed into a question, such as a name, an address written out in words or a key in an unusual format, cannot be removed reliably and are sent as typed, so please leave them out. Answers it writes are labelled \"Grounded AI response\".",
    retention:
      "Here: as your tutor turns (see the account and guest entries above). At Anthropic: only as its commercial terms and data processing addendum allow, which the operator confirms before switching the feature on.",
    trigger:
      "Deleting your account deletes your tutor turns here; what Anthropic already received follows its retention terms. Switching the feature off stops all sending.",
  },
] as const;

export const COOKIE_INVENTORY = [
  {
    name: "qcai_guest_token",
    purpose: "Server-signed guest token that keeps a guest learner on the same study path across lessons, builder, dashboard, and project surfaces.",
    lifetime: "365 days",
    necessary: "Strictly necessary",
    setWhen: "Set when a visitor opens a page of this site.",
  },
  {
    name: "qcai_guest_csrf",
    purpose: "Protects guest-side mutations against cross-site request forgery; derived from, and only valid with, the guest token.",
    lifetime: "365 days",
    necessary: "Strictly necessary",
    setWhen: "Set alongside the guest continuity cookie.",
  },
  {
    name: "qcai_session_token",
    purpose: "Maintains a first-party local account session after sign-in.",
    lifetime: "30 days maximum",
    necessary: "Strictly necessary",
    setWhen: "Set only after a successful local-account registration or login.",
  },
  {
    name: "qcai_auth_csrf",
    purpose: "Protects authenticated account mutations such as logout and delete-account. Its random value also lets an open page notice that the session has changed.",
    lifetime: "30 days maximum",
    necessary: "Strictly necessary",
    setWhen: "Set alongside the local-account session cookie after sign-in, or alongside the access token of a federated sign-in where that is enabled.",
  },
  {
    name: "qcai_auth_token",
    purpose: "Holds the access token from the optional federated (Auth0) sign-in.",
    lifetime: "The token lifetime the identity provider returns (1 hour when it returns none)",
    necessary: "Strictly necessary",
    setWhen: "Set only after a completed federated sign-in; that sign-in is not enabled on the public deployment.",
  },
  {
    name: "qcai_auth_state",
    purpose: "Protects the federated sign-in redirect against forged responses.",
    lifetime: "10 minutes",
    necessary: "Strictly necessary",
    setWhen: "Set when a federated sign-in starts, and cleared when it completes.",
  },
  {
    name: "qcai_auth_verifier",
    purpose: "Holds the PKCE verifier for the federated sign-in.",
    lifetime: "10 minutes",
    necessary: "Strictly necessary",
    setWhen: "Set when a federated sign-in starts, and cleared when it completes.",
  },
  {
    name: "qcai_auth_return_to",
    purpose: "Remembers which page to return to after the federated sign-in.",
    lifetime: "10 minutes",
    necessary: "Strictly necessary",
    setWhen: "Set when a federated sign-in starts, and cleared when it completes.",
  },
  {
    name: "qcai_guest_id",
    purpose: "Legacy unsigned guest identifier, replaced by qcai_guest_token.",
    lifetime: "Deleted on the next visit",
    necessary: "Strictly necessary",
    setWhen: "No longer set; an existing one is deleted when the browser next opens a page of this site.",
  },
] as const;

export const BROWSER_STORAGE_INVENTORY = [
  {
    key: "qcai-tutor-pending-submission",
    purpose: "Recovers one pending AI tutor request after a reload. It holds the question, thread and lesson context, bounded chat history, a random submission key and a fingerprint of the current account or guest session.",
    storedWhere: "This tab's session storage",
    setWhen: "Saved on a deliberate protected send. Cleared after success, discard, a change of account or guest session, tab closure, or the next access after the 24-hour retry window.",
  },
  {
    key: "qcai-theme",
    purpose: "Remembers the light or dark theme choice.",
    storedWhere: "This browser's local storage",
    setWhen: "Set when the theme toggle is used.",
  },
  {
    key: "qcai-arena-player-id",
    purpose: "Random Arena player id this browser chose before the Arena used the session's identity.",
    storedWhere: "This browser's local storage",
    setWhen: "No longer set; an existing one is deleted when the Arena page next opens.",
  },
  {
    key: "qcai-arena-player-name",
    purpose: "The Arena handle that an earlier version of the Arena page kept in this browser.",
    storedWhere: "This browser's local storage",
    setWhen: "No longer set; an existing one is deleted when the Arena page next opens.",
  },
  {
    key: "qcai-session-changed-at",
    purpose: "The time of the last sign-in, sign-out, new account or deleted account in this browser, with a random number. Other open pages of this site use it to notice the change and load again.",
    storedWhere: "This browser's local storage",
    setWhen: "Set when one of these actions has changed the session, or may have changed it. It holds the time and the random number only, and stays until the next one or until the browser's site data is cleared.",
  },
  {
    key: "qcai-account-outcome",
    purpose: "What the last sign-in, sign-out, new account or deletion on the Account page came to, as one word from a fixed list. The page shows it once after it has loaded again.",
    storedWhere: "This tab's session storage",
    setWhen: "Set right before that load, and deleted by the next page of this site that opens in the tab. It holds no name, address or password.",
  },
  {
    key: "qcai-learner-record-replica",
    purpose: "Device copy of the signed-in learner record, for offline continuity.",
    storedWhere: "This browser's local storage",
    setWhen: "Set only for a signed-in learner using the learner record.",
  },
  {
    key: "qcai-learner-record-clock",
    purpose: "Version clock that keeps the device copy of the learner record in step with the server.",
    storedWhere: "This browser's local storage",
    setWhen: "Set alongside the learner-record device copy.",
  },
] as const;

export const PRIVACY_IMPLEMENTATION_NOTES = [
  "The current public deployment does not rely on advertising cookies or third-party marketing trackers to deliver lessons.",
  "If a future deployment enables optional federated identity, that provider may set its own provider-managed cookies only during the user-initiated sign-in that needs them.",
  "The Teaching Assistant's AI-generated answers, when switched on, are written by Anthropic's Claude from the course passages that match your question; Anthropic sets no cookie in your browser, because the request is made by our server.",
  "Provider-managed infrastructure logs are controlled at the hosting layer and are not individually configurable from this public web app surface.",
] as const;
