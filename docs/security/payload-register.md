# Payload register (Q-15; plan Phase 5 F and H)

What each model-gateway call would send. In the claim and alignment items only public-corpus spans and fixed templates leave the platform (plan H; invariant 8); the embedding item's query would carry learner text, so the payload policy refuses it and the gateway gives no embedder at all. The payload policy (`app/gateway/policy.py`, rule `public-quotable-spans-and-templates-only-v1`) stops the gateway on anything it refuses. For a claim item it refuses a span that is unknown, not public-plane or not quotable, a span text other than the span's, a claim text that does not lie inside that span (NFKC-casefolded, whitespace collapsed) and any identifier pattern. For an alignment item it refuses a rendering other than the context's, a claim segment that is not a locked claim on such spans, a segment that is not its template's output, an objective other than the lesson's summary and any identifier pattern. For an embedding item it refuses every query and any document that is not the excerpt of a public, quotable index entry (and any identifier pattern). No non-fake adapter is registered (D-12, D-07 and Q-09 open, this review pending) and no embedder is given, so today nothing leaves the process.

Status: owner review pending (DI-71). This register is hold H6's release evidence; no non-fake adapter may be registered before the review.

## Claim item (`VerdictRequest`, schema `v2-verdict-request-v1`)

| Field | Source | Plane | Bound |
|---|---|---|---|
| `request_schema` | constant `v2-verdict-request-v1` | none | fixed |
| `item` | constant `claim` | none | fixed |
| `claim_text` | a locked claim: V1.2 binds whole verbatim sentences of the claim's quotable public spans, and the policy checks that the text lies inside the span sent | public | 1-2000 characters; no identifier pattern |
| `span` | one bound span of that claim | public | `span_id` (`span-<sha256>`) and `text` (the span's resolved text, at most 20000 characters; the store's spans hold at most 700) |
| `instructions` | the fixed instructions' id and hash (the text itself travels in the HTTP envelope, below) | none | `prompt_id`, `prompt_hash`, `verdicts`, `ehmf_types`, `tool_contract_version` |

## Alignment item (`AlignmentRequest`, schema `v2-alignment-request-v1`)

| Field | Source | Plane | Bound |
|---|---|---|---|
| `request_schema` | constant `v2-alignment-request-v1` | none | fixed |
| `item` | constant `alignment` | none | fixed |
| `rendered_text` | the rendering: locked claim texts and fixed renderer templates (integer parameters only) | public | at most 20000 characters |
| `objective` | the lesson's authored summary, or null | public curriculum text | at most 4000 characters |
| `band` | the package's readability band (`v1.v1_9.readability`) | none | `min_grade`, `max_grade` |
| `instructions` | the fixed instructions' id and hash (the text itself travels in the HTTP envelope, below) | none | `prompt_id`, `prompt_hash`, `ratings`, `tool_contract_version` |

The span's fields are `span_id` and `text`; the instructions' fields are `prompt_id`, `prompt_hash`, `verdicts`, `ehmf_types`, `ratings` and `tool_contract_version`; the band's are `min_grade` and `max_grade`.

## Embedding item (`OpenAIEmbeddingAdapter`, the semantic backend's egress; Phase 5 spec 4.19)

The gateway gives the semantic backend no embedder (Phase 5 spec 4.19): with package v4 D-07, D-12 and Q-09 are open and this review is pending (DI-71), and whatever they become, the payload policy refuses the query item, which the backend needs for every search. So nothing below leaves the process.

| Field | Source | Plane | Bound |
|---|---|---|---|
| `model` | package v4 `gateway.embeddings.model_id` (pinned with its `model_version`; null: no model is chosen) | none | fixed per package |
| `input` (index sync) | the span index's excerpts (`CourseStore.chunks`) whose spans are public and quotable, in batches of `caps.max_items` (256), each at most `caps.max_input_chars` (8000) characters | public | the index's spans |
| `input` (a search) | the learner's search or question text, one string: never sent (the policy refuses it, `learner_text`) | learner text | refused |
| `encoding_format` | constant `float` | none | fixed |

A search embedding is the one gateway payload that would carry learner text, which plan H ("Only public-corpus spans leave the platform") excludes: the payload policy refuses it whatever this review says, and with it the semantic backend gets no embedder. The key travels in the `Authorization` header only.

## Never sent

In a claim or alignment item: the resolved question and the learner's own text, learner identifiers (user, guest, account, thread, turn, message or response ids, emails), history or any prior turn, mastery or other learner state, the generator identity (its id, model or family), other votes of the panel, other claims of the response in a claim item (the alignment item's `rendered_text` is the whole rendering, so it carries every claim the rendering shows), private-plane or unapproved spans, and any rationale text a verifier returns (an adapter keeps only `verdict`, `ehmf_type` and `span_id`, or `rating` and `leakage`).

The HTTP envelope of a provider-neutral adapter (`HttpJsonAdapter`) is `{model, model_version, max_tokens, instructions, input}`: the adapter's own `model`, `model_version` and `max_tokens`, `instructions`, the fixed instruction text of the request's `prompt_id` (`VERIFIER_INSTRUCTIONS` or `ALIGNMENT_INSTRUCTIONS`, Phase 5 spec 4.7; public, fixed, naming no model, learner or vote; the adapter refuses a request whose `prompt_hash` is not that text's), and `input`, the request contract above. The key travels in a header, never in the URL or the body. A reply carries `output` and `usage.cost_units`; a cost above the call's reservation stops the gateway (`budget_breach`).

## Claude tutor item (`app/gateway/claude_tutor.py`; owner decision P2-12-D-18, grounded only)

A recorded exception to the payload policy, outside the gateway registry: it is sent only while `TUTOR_CLAUDE_MODE` is `grounded` and every gate of the module holds (`MODEL_EGRESS_PROVIDERS` names `anthropic`, the kill switch is `none`, `claude-tutor` is not a disabled adapter, the key is bound, the expiry has not passed, and the daily caps are not spent). With the default `off` nothing below leaves the process. Unlike the items above it carries the learner's question text, which P2-12-D-18 accepts for this path only; the owner's review of this section is part of enabling it.

| Field | Source | Plane | Bound |
|---|---|---|---|
| `model` | `TUTOR_CLAUDE_MODEL`, pinned to `claude-opus-5-5` (D-07) | none | fixed |
| `max_tokens` | `TUTOR_CLAUDE_MAX_OUTPUT_TOKENS` | none | 256-8000 (default 1500) |
| `betas`, `fallbacks` | constants `server-side-fallback-2026-07-01` and `default` | none | fixed |
| `output_config` | `effort` (`TUTOR_CLAUDE_EFFORT`, default `low`) and the fixed JSON schema `{decision, answer, cited_span_ids}` | none | fixed per setting |
| `system` | the fixed tutor instructions (`STABLE_SYSTEM_PROMPT`), marked for caching | none | fixed |
| `messages[0]` passages | the lessons whose authored text matches the question (`apps/api/app/services/tutor_passages.py`: a question that shares no course word with the authored lessons sends nothing and makes no call (owner decision P2-12-D-23; a course word is a lightly stemmed word of a lesson title or text that is no function word); one that shares at least one sends the best-matching lessons, ranked by how rare the shared words are across the lessons, so an off-topic question that shares a course word ("a joke about finance") makes a call and the prompt makes Claude abstain; "this lesson", "this module" or "this page" means the learner's current lesson, sent first, and a question about it without one sends nothing; a follow-up (any later message of a thread, whatever its length) is decided on its own words, the previous question being the last message of the thread that does not itself only refer back: made only of function words and generic words ("why?", "what are the benefits?", "is it safe?"; no word of a lesson title) it sends the previous question's lessons, or those its own words match when the previous question selects none, sharing a course word it sends the previous question's best lessons and its own, otherwise ("is it raining?") it is a new question; "this lesson" in an earlier question means the lesson open now, and an off-topic message made only of function and generic words ("what's wrong with me?") counts as referring back; the one earlier question that is sent is in the row below; the current lesson comes first when it scores at least two thirds of the best): authored lesson text only (never a document span, even an approved quotable one, and never a video chapter); each passage is one lesson's authored text (summary, key ideas, key notes, formula prompts and learner questions), rebuilt only from public authored spans of the span registry whose hashes are rechecked, with its course and section titles, under a local id `S1`, `S2`, ... (never a span id) | public | at most 4 whatever `top_k` the request asked (`MAX_PASSAGES`, enforced when the request is built), each at most 2400 characters (whole spans only; every authored lesson is 2395 characters or less today) |
| `messages[0]` question | the sanitised learner's message, and, when it refers back to it, the one earlier question of the same conversation that names its topic ("Previous question: ... Follow-up question: ...", whatever the message's length; owner decision P2-12-D-27). The learner copy says: "the text of your question, with an earlier question from the same conversation when yours refers back to it, and the course passages that match either one, or the lesson you are on when you ask about it". That earlier question is the one whose lessons the selector sends with the message (`earlier_question`), never another: it is sent when the message only refers back, or shares a course word and points at something said before ("does noise make it worse?", "and what about noise?"); a first message, a question about this lesson, a course question that names its own subject ("What is QUBO?") and an earlier question that selects no lesson carry none. It is read from the learner's stored messages of that thread at the time of the turn, so an erased message, another thread or user and the history a client supplies are never used; at the egress boundary (`redact_identifiers`, on the NFKC-normalised text) e-mail addresses (internationalised, full-width and spaced forms included), phone and other long identifying numbers, web addresses carrying credentials, query parameters named as credentials, IPv4 and IPv6 addresses, and API keys and tokens of the listed formats (sk-/pk-/rk-, GitHub, AWS access key ids, Google API keys, Slack, GitLab, JWTs and other three-part dotted tokens), in the question and in the earlier question alike, each before it is cut to its bound, are replaced by placeholders. A personal name typed as free text, an address spelled out in words and a token of an unlisted format are not recognised and are sent as typed (the privacy notice says so) | learner text | the message at most 2400 characters (`MAX_QUESTION_CHARS`); the earlier question at most 600 characters (`MAX_EARLIER_QUESTION_CHARS`); every byte of both is in the cost reservation |

Never sent on this path: learner identifiers (user, guest, account, thread, turn, message or response ids, emails, names), any other message of the conversation, any earlier answer, mastery, progress or other learner state, private-plane, unapproved or licensed spans, ULQS items, and any thinking, sampling parameter or assistant prefill. The key travels in the `Authorization` header only. Nothing Claude returns is logged; the `claude_tutor.call` line holds counts, the decision, the model and the estimated cost.
