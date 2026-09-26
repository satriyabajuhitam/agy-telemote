# 03: Wire Telegram Progress Sink & Prune Dead RPC Handlers

**What to build:** The production TelegramProgressSink adapter that connects Telegram Bot API to the TurnRunner. The top-level message handler delegates all queued agent prompt executions through this sink. Obsolete interactive RPC callback routers, keyboard builders, and no-op stubs are pruned entirely.

**Blocked by:** 01: Core Turn Runner & In-Memory Test Harness, 02: Consolidated Telegram Message Delivery Module

**Status:** closed

- [x] `TelegramProgressSink` implements the ProgressSink protocol with status bubble management, debounced edits (0.8s interval), and typing chat actions.
- [x] Document uploads are dispatched as artifacts are generated via `sink.on_artifact`.
- [x] Final turn completion delegates to `deliver_markdown_message` (from Ticket 02).
- [x] Message handler delegates queued prompt execution entirely to `TurnRunner.run_turn`.
- [x] Legacy interactive RPC machinery (`active_interactions`, question keyboards, inline callback router) is pruned from message handler.
- [x] Unused no-op interaction stubs (`get_waiting_step_info`, `respond_user_interaction`, `get_step_resolution`) are removed from agentapi module.
- [x] Full existing test suite runs green (all 161+ tests passing).
