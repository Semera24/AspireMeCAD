# AI assistant integration changes

Date: 2026-11-22.

## Observed failure

The supplied screenshot shows Gemini HTTP 503 / UNAVAILABLE with an explicit high-demand message. That request reached the provider and its error reached the UI. It is not evidence of a TLS certificate failure or broken Qt signal delivery. No OpenAI error was supplied, so OpenAI account/billing/connectivity failure has not been diagnosed.

## Changes implemented

- Editable API model selector, saved separately for Gemini and OpenAI.
- Explicit Refresh models using each provider's authenticated model endpoint; Gemini pagination and generateContent filtering included. OpenAI model listing does not prove Responses or image compatibility.
- Test connection sends a small text request to the chosen model without artwork or prior conversation. It can incur API charges.
- Selected model shown during requests and in chat replies; no automatic model substitution on 404.
- Up to two retries for HTTP 500/502/503/504, after 2 and 4 seconds, on the same model. Other failures, including quota/rate-limit responses, produce actionable diagnostics rather than repeated calls.
- OpenAI uses Responses with optional input_image, store=false, and no fixed temperature parameter.
- Gemini credentials use the x-goog-api-key header rather than a URL query parameter.
- Explicit diagnostics for authentication, permissions, unavailable models, quota, server overload, TLS verification and connection failures. TLS verification remains enabled.
- Cancellation ignores late responses and prevents returned edits. Close/reload waits for the worker to finish instead of destroying an active QThread. The network timeout is 30 seconds per operation; cancellation does not forcibly interrupt an in-progress socket operation.
- Provider switching clears conversation context; error/system messages are excluded from model history. A user message is no longer included twice in the same request.
- JSON actions and simplification tolerances are validated. A changed canvas/context prevents applying a stale suggested action. Responses describe proposed fixes rather than claiming edits already happened.
- Clearing a remembered key removes the old stored value; persistence failures are reported. Existing QSettings storage is retained and labelled as local settings, not an encrypted password vault.
- Attach canvas controls whether the snapshot is sent. A local snapshot can still be retained briefly to detect changes while awaiting a reply.

## Manual verification in the running app

1. Save/export your artwork, then reload the app and open AI Assistant.
2. Choose Gemini, enter/use your key, and click Refresh models.
3. Select a text/image API model from the Model dropdown. Consumer app labels are not necessarily API IDs.
4. Click Test connection. This verifies text generation, not image support. If it fails, read the provider/model-labelled diagnostic.
5. Enable Attach canvas and ask what is visible. Confirm the response refers to the current artwork; a full-canvas 768×768 preview may not resolve tiny ornament details.
6. Repeat with OpenAI and a Responses-compatible text/image model.
7. Switch providers and restart; verify separate model selections persist. Uncheck Save key or clear the input and verify it is no longer remembered by the app.
8. During a request, cancel or attempt close/reload. Wait for Ready before trying again. No cancelled response should edit artwork.
9. If a 503 persists after retries, select another available model explicitly or try later. A successful model-list request alone does not prove generation capacity or billing availability.

## Verification performed

Syntax compilation passed for the three changed Python files. Isolated offscreen startup checks exercised sidebar construction, offline help, provider switching and model entry, plus full main-window startup and close. The full-window screenshot was inspected for visible controls. Temporary settings were used; real saved API keys were not read by these checks.

No live Gemini/OpenAI requests, artwork uploads, model-access verification, billing checks or automated test suites were performed. The live checks above remain for the user. The remote provider's 503 condition cannot be repaired locally.

## Follow-up: empty model selector and apparently unresponsive Send

The missing-model guard previously returned before submitting a question, showing its explanation only below the key field. The model list was also cleared on provider load and was not cached.

The sidebar now loads models on opening with a key when no cached list exists. Send/Test with no selected model initiates discovery and preserves the question. On success, it displays an initial text-model suggestion (not a guarantee of capability), keeps any existing explicit selection, and announces the result in the conversation. The user can change the model before pressing Send. Lists and selections are cached per provider; Refresh models remains available. Failed discovery remains visible as an error and does not silently route to another provider.

An isolated UI smoke check using simulated provider responses verified the empty-model Send flow, retained question, Send-button response, Enter response, and cached models on reopening. No live requests or automated test suite were used. Provider availability still requires a live check.

## Official references

- [Gemini troubleshooting](https://ai.google.dev/gemini-api/docs/troubleshooting)
- [Gemini models API](https://ai.google.dev/api/models)
- [OpenAI list models](https://developers.openai.com/api/reference/resources/models/methods/list)
- [OpenAI Responses API](https://developers.openai.com/api/reference/resources/responses/methods/create)
