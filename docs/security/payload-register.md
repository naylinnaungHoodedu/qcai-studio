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
| `messages[0]` passages | Authored course lessons. Without a configured ebook folder, all source passages are authored lesson text. With the channel active, Anthropic may also receive excerpts from enabled books within the three hash-pinned editions. A disabled book is excluded before its extraction file is opened. Only PDF pages with a recorded Anthropic-use grant and privacy review enter the index. On mixed pages the index excludes blocks with detected identifiers and adjacent blocks; independently safe catalogue lines and isolated prose may remain. Published edition identifiers pinned in the book policy are recognised only in source text. The ordinary redactor still applies to learner questions. The gateway rechecks the text, book title and section before reserving budget. Anthropic receives the book title and PDF page with each ebook excerpt. Learner citations identify the same book and page. | course material or approved licensed text | four passages total, at most 2400 characters each |
| `messages[0]` question | the sanitised resolved question: the learner's message, or for a short follow-up "Previous question: ... Follow-up question: ..."; at the egress boundary (`redact_identifiers`, on the NFKC-normalised text) e-mail addresses (internationalised, full-width and spaced forms included), phone and other long identifying numbers, web addresses carrying credentials, query parameters named as credentials, IPv4 and IPv6 addresses, and API keys and tokens of the listed formats (sk-/pk-/rk-, GitHub, AWS access key ids, Google API keys, Slack, GitLab, JWTs and other three-part dotted tokens), in the question and in the previous question alike, are replaced by placeholders. A personal name typed as free text, an address spelled out in words and a token of an unlisted format are not recognised and are sent as typed (the privacy notice says so) | learner text | at most 2400 characters |

**P2-12-D-21 rights record, 2 December 2026.** The Product Owner expressly attested: “I hold the necessary rights for all three and expressly authorize QC+AI Studio to send excerpts to Anthropic.” The owner also reported completion of the privacy check for those sources. This authorization covers matching excerpts from the pinned editions below for the learner-facing tutor. For each volume the owner now reports the following status: **owner-attested publisher grant; document held by the owner, verified by Claude**. This records the Product Owner’s account of Claude’s subsequent review. The owner will provide Claude’s verification reference later. Codex has not independently inspected the underlying grant. The document type, date, granting organisation and clause remain open for the owner’s file under P2-12-D-21.

| Pinned edition | Publisher identifier | Basis for sending excerpts to Anthropic |
|---|---|---|
| First International Workshop, QC+AI 2025, proceedings | [Springer DOI](https://doi.org/10.1007/978-3-032-15931-1) | Owner attestation covering this volume and its papers |
| Second International Workshop, QC+AI 2026, proceedings | [Springer DOI](https://doi.org/10.1007/978-3-032-17625-7) | Owner attestation covering this volume and its papers |
| Quantum Computing and Artificial Intelligence: The Industry Use Cases | [Wiley DOI](https://doi.org/10.1002/9781394242399) | Owner attestation covering this volume and its chapters |

The Springer title and paper notices identify exclusive publisher licences. The Wiley volume reserves rights. Springer distinguishes licensed third-party AI use from internal teaching use, and Wiley’s standard academic agreement addresses uploading material to generative AI in section 3.2. These published terms do not document this project’s individual grant. [Springer AI licensing guidance](https://group.springernature.com/gp/group/ai/ai-guidance-for-our-communities-and-partners) · [Wiley standard academic agreement](https://www.wiley.com/pdf/standard-agreement)


Never sent on this path: learner identifiers (user, guest, account, thread, turn, message or response ids, emails, names), history beyond the resolved question, mastery, progress or other learner state, unapproved sources, video chapters, ULQS items, and any thinking, sampling parameter or assistant prefill. The key travels in the `Authorization` header only. Nothing Claude returns is logged; the `claude_tutor.call` line holds counts, the decision, the model and the estimated cost.
