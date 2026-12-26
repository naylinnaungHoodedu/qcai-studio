# The retired Vertex AI API key (plan Action 24, R-06; Phase 5)

The API no longer reads `VERTEX_AI_API_KEY`: Phase 5 retired the dead Vertex path and its settings (Phase 5 spec 4.18), and model egress belongs only to the model gateway (`apps/api/app/gateway/`), which also contains the separate [grounded Anthropic tutor](../../apps/api/app/gateway/claude_tutor.py). A deployment that still sets the variable starts unchanged; start-up logs `gateway.retired_setting` with its name (never its value), and the value stays masked in every log line.

The old key (`qcai-vertex-ai-api-key`, version 1, created 2026-03-31) was once sent as `?key=…` in a request URL, so it may be in Cloud Logging and must be treated as exposed. Retiring it is still required, and each step is a cloud write needing Platform Owner approval (D-05); nothing here has been run (DI-81).

1. Remove `VERTEX_AI_API_KEY` (and the other VERTEX_AI_* and OPENAI_CHAT_MODEL variables) from the Cloud Run service at the next approved release.
2. Disable the old secret version, then delete or restrict the old key in the console:

   ```bash
   gcloud secrets versions disable 1 --secret qcai-vertex-ai-api-key
   ```

3. Decide, with the Security Lead, whether existing Cloud Logging entries that may hold the old key should be purged or allowed to expire.

**Provider egress needs a per-environment opt-in** (D-23, PD-22). For the grounded tutor, `closed_reason` requires `anthropic` in `MODEL_EGRESS_PROVIDERS`, an unexpired grounded mode, open switches, an enabled adapter and the dedicated `ANTHROPIC_API_KEY` through the gateway secret store. The [gateway](../../apps/api/app/gateway/claude_tutor.py) also checks the budget, turn limits and passages. The [24 December health record](../../deploy/records/2026-12-24T070052Z_563573_0000.json) shows grounded mode at that time only. The Vertex retirement steps above do not apply to the tutor credential. Rotate the tutor credential and key ID together in one settings-only revision. Never delete the old key. See [Reconciling an uncertain provider bill](deployment.md#reconciling-an-uncertain-provider-bill). Embedding egress has [separate controls](../../apps/api/app/gateway/embeddings.py). [Provider decisions Q-09 and D-12](../../docs/security/provider-terms-record.md) remain open.
