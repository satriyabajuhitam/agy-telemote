# Spec: Deep Turn Runner & Consolidated Delivery Pipeline

Status: closed

## Problem Statement

When using agy-telemote, users rely on real-time feedback (typing indicators, status updates, tool activity, generated artifacts, and formatted responses) while the agent works on their tasks. Currently, all coordination of raw streaming subprocess chunks, typing heartbeats, status editing rate-limits, artifact file detection, error handling, session persistence, and message splitting is interleaved directly inside a single 1500+ line Telegram message handler. This makes the execution flow fragile, prone to race conditions, and difficult to test reliably without mocking dozens of Telegram Bot API calls. Additionally, leftover dead interactive RPC callback routines and stub functions clutter the codebase, creating maintenance confusion.

## Solution

Collapse the turn execution pipeline into a deep, headless Turn Runner module with a single execution interface decoupled from Telegram via a Progress Sink protocol. All stream decoding, typing heartbeats, artifact detection, and session database synchronization are encapsulated behind this runner. Transport-specific concerns (debouncing message edits to satisfy Telegram rate limits, sending typing actions, uploading documents, and chunking long markdown responses) are cleanly handled by dedicated adapters. Leftover dead interactive RPC stubs and handlers are pruned entirely, aligning the codebase with single-turn autonomous CLI execution.

## User Stories

1. As a remote developer sending instructions to the gateway, I want the bot to immediately show a typing indicator and initial thinking status, so that I know my prompt has been received and queued for execution.
2. As a remote developer running long coding tasks, I want periodic typing heartbeats during processing, so that Telegram keeps showing the bot is actively working even during multi-minute CLI tool calls.
3. As a remote developer whose prompt triggers codebase analysis, I want the bot to display specialist triage indicators (such as code reviewer or architect badges) when detected, so that I understand what intent is being fulfilled.
4. As a remote developer following turn execution, I want real-time status and tool execution updates without hitting Telegram message edit rate limits, so that the status bubble updates smoothly without being throttled or throwing errors.
5. As a remote developer receiving generated artifacts (plans, code files, diffs, images), I want them delivered directly as Telegram document attachments as soon as they are produced, so that I can inspect deliverables without waiting for the full turn to finish.
6. As a remote developer asking for complex multi-step changes, I want the final response delivered in properly formatted Markdown and HTML without character cutoffs, so that code blocks and tables render cleanly within Telegram's message limits.
7. As a remote developer whose task encounters an execution error or timeout, I want a clean, human-readable error notification in Telegram, so that I know exactly why the turn halted.
8. As a developer maintaining the gateway codebase, I want turn execution logic to be testable with an in-memory sink, so that I can verify full turn lifecycles deterministically in milliseconds without mocking the Telegram Bot API.
9. As a developer reviewing the codebase, I want all obsolete interactive RPC callback routines and no-op stubs removed, so that there is no dead code pretending to support bi-directional prompts that the autonomous CLI skips.
10. As a developer extending the gateway to support alternative transports (e.g. Discord, CLI, or webhooks), I want the turn runner to be transport-agnostic, so that I can plug in a new progress sink adapter without modifying the core execution engine.
11. As a remote developer chatting in forum topics, I want each topic's conversation ID and step index accurately tracked in the local database upon turn completion, so that subsequent prompts seamlessly continue the conversation history.

## Implementation Decisions

- **Turn Runner Module**: A new core module will encapsulate the complete lifecycle of executing an agent turn. Its public interface accepts a session reference, prompt text, target directory, model choice, and a progress sink adapter. It absorbs subprocess spawning, stream decoding, heartbeats, triage inspection, and database synchronization.
- **Progress Sink Protocol**: The boundary between the runner and user-facing delivery is formalized as a progress sink protocol. The interface exposes five lifecycle events: heartbeat signals, status updates, artifact creations, turn completion with text, and turn failure with error description.
- **Telegram Progress Sink Adapter**: A dedicated adapter satisfies the progress sink protocol for Telegram. It manages the lifecycle of the status message bubble, enforces an interval-based debounce on message edits to stay safely under Telegram rate limits, triggers typing chat actions, dispatches document attachments, and triggers chunk-safe message delivery upon completion.
- **Consolidated Markdown Chunk Delivery**: The markdown formatting module is deepened to own both Markdown-to-Telegram HTML transformation and multi-chunk message delivery. It handles line- and paragraph-aware chunking within Telegram's character ceiling, automatic repair of unclosed formatting tags, and plain-text fallback on parse errors.
- **Pruning Dead Interactive RPC Code**: All legacy interactive prompt routing, keyboard creation, callback handlers, and empty RPC stubs are removed from message handling and CLI runner modules, conforming with the established decision to execute autonomous turns with skipped permissions.
- **In-Memory Progress Sink for Verification**: A lightweight collecting sink is established for the test suite, recording all emitted lifecycle events into memory for deterministic assertions.

## Testing Decisions

- Tests will focus strictly on observable external behavior at the module seam, never inspecting private loops or intermediate stream variables.
- The Turn Runner will be tested directly against the in-memory progress sink, verifying that emitted events, artifact notifications, database synchronization, and final text accurately reflect underlying subprocess streams.
- The Markdown Chunk Delivery interface will be tested for edge-case boundaries: very long paragraphs exceeding character limits, code blocks spanning across split boundaries, unclosed tags, and plain-text fallback behavior.
- The top-level message routing tests will verify that incoming text and media messages properly enqueue turns to the task registry with a valid progress sink, without needing to mock stream generator internals.
- Prior art: existing test conventions in the test suite using pytest-asyncio and isolated fixtures.

## Out of Scope

- Multi-turn interactive RPC prompts: Bi-directional question-and-answer prompts during an active turn remain intentionally out of scope per ADR-0001.
- Media group (photo album) debouncing refactor: Album buffering in the top-level router is preserved as-is.
- Multi-workspace dynamic directory binding: The gateway remains locked to single-project mode per ADR-0003.

## Further Notes

- This spec consolidates Candidates 1, 2, and 3 from the architecture review into a cohesive three-phase implementation.
