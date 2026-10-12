# Telegram DM Topics (Threaded Mode) Research & Architectural Blueprint

> **Primary Sources:**
> - [Telegram Bot API Changelog (Bot API 9.3 & 9.4)](https://core.telegram.org/bots/api-changelog)
> - [Telegram Bot API Reference: createForumTopic](https://core.telegram.org/bots/api#createforumtopic)
> - [Telegram Bot API Reference: User.has_topics_enabled & allows_users_to_create_topics](https://core.telegram.org/bots/api#user)
> - [python-telegram-bot v22.8 Source & Inspection](file:///srv/agy-workspaces/booster/agy-telemote/.venv/lib/python3.14/site-packages/telegram/)

---

## 1. Executive Summary

Historically, Telegram forum topics were exclusively supported within **Supergroups** configured as forums (`is_forum = True`), while 1-on-1 private direct messages (DMs) were strictly flat, single-thread message streams. Consequently, earlier versions of `agy-telemote` documented that private DMs could only operate as a "Single Continuous Session" without topic tabs.

However, with the release of **Telegram Bot API 9.3 (December 31, 2025)** and **Bot API 9.4 (February 9, 2026)**, Telegram officially introduced **Forum Topics in Private Chats** (known as **Threaded Mode for Bots**). 

### Key Findings:
1. **Threaded Mode in DMs is an Official Telegram Feature**: A bot can now maintain independent, parallel forum topic tabs inside a 1-on-1 direct message chat with a user.
2. **Activated via `@BotFather` Mini App**: Unlike Supergroups (where the group creator toggles forum settings), Threaded Mode in private DMs must be enabled by the bot creator in **@BotFather → Bot Settings → Threaded Mode**.
3. **Identical API Primitives**: When Threaded Mode is active, methods like `createForumTopic`, `editForumTopic`, `deleteForumTopic`, and `sendMessage(message_thread_id=...)` accept a user's private `chat_id` (positive integer) exactly like a supergroup `chat_id` (negative integer).
4. **Current Codebase Compatibility**: `agy-telemote`'s core dispatching architecture (`intake.py`, `messages.py`, `commands.py`) already extracts and routes by `(chat_id, thread_id)`. The claim in `README.md` that Telegram does not support topics in 1-on-1 DMs is obsolete and incorrect.

---

## 2. Deep-Dive Architecture & Core Mechanics

### 2.1 Timeline of Telegram Protocol Evolution

| Bot API Version | Release Date | Protocol Addition |
| :--- | :--- | :--- |
| **Bot API 9.3** | December 31, 2025 | Added `User.has_topics_enabled`. Supported `message_thread_id` and `is_topic_message` in private chats for messages, actions, and media. Supported `editForumTopic`, `deleteForumTopic`, `unpinAllForumTopicMessages` in private chats. |
| **Bot API 9.4** | February 9, 2026 | Explicitly allowed bots to create topics in private chats via `createForumTopic`. Added `@BotFather` Mini App toggle for `allows_users_to_create_topics`. Added `User.allows_users_to_create_topics`. |
| **Bot API 10.0+** | May – August 2026 | Extended ecosystem support with guest mode, rich messages, and expanded message parameters. |

### 2.2 Enabling Threaded Mode via `@BotFather`

To activate topic tabs in 1-on-1 private DMs, the bot developer must:
1. Open [@BotFather](https://t.me/BotFather) on Telegram.
2. Open the **BotFather Mini App** (profile page "Open App" button) or navigate to `/mybots` → Select Bot → **Bot Settings**.
3. Locate **Threaded Mode** (Topics in Direct Messages) and toggle it to **Enabled**.
4. *(Optional)* Configure user permissions:
   - `allows_users_to_create_topics = True`: The user sees a native "New Topic" button in their private chat tab and can organize their own task threads.
   - `allows_users_to_create_topics = False`: Only the bot can create or close topics (via `/new [title]` or API calls).

### 2.3 Bot API Method & Object Contracts in Private Chats

#### A. Introspection via `getMe`
When the Gateway connects, `bot.get_me()` returns:
```json
{
  "id": 123456789,
  "is_bot": true,
  "first_name": "Antigravity Assistant",
  "username": "agy_telemote_bot",
  "has_topics_enabled": true,
  "allows_users_to_create_topics": true
}
```
- `has_topics_enabled` (`bool`): Indicates whether the bot has Threaded Mode enabled for private chats.
- `allows_users_to_create_topics` (`bool`): Indicates whether users are permitted to create their own topics directly from the Telegram UI.

#### B. Topic Creation (`createForumTopic`)
- **Endpoint**: `POST https://api.telegram.org/bot<token>/createForumTopic`
- **Parameters**:
  - `chat_id`: User's numeric ID (e.g. `987654321`, positive integer).
  - `name`: Topic title (1–128 characters).
  - `icon_color` / `icon_custom_emoji_id`: Optional appearance parameters.
- **Result**: Returns a `ForumTopic` object containing `message_thread_id` (e.g. `1234`).

#### C. Message Ingestion & Outbound Routing
- **Incoming Updates**:
  - If a message is sent inside a topic in a private DM:
    - `message.message_thread_id`: Contains the unique integer ID of that topic.
    - `message.is_topic_message`: `True`.
  - If a message is sent in the default/general tab:
    - `message.message_thread_id`: `None` (mapped to `0` by `agy-telemote`).
    - `message.is_topic_message`: `False`.
- **Outbound Replies**:
  - Passing `message_thread_id=<thread_id>` to `send_message`, `send_chat_action`, `send_document`, etc., delivers the message directly into that topic tab inside the user's DM.

---

## 3. Local Codebase Comparison & Feasibility

### 3.1 Empirical Code Audit of `agy-telemote`

We audited the running codebase (`python-telegram-bot 22.8` under Python 3.14) to evaluate current readiness:

| Subsystem | File & Lines | Current Behavior | DM Topics Compatibility |
| :--- | :--- | :--- | :--- |
| **Command `/new`** | [`src/handlers/commands.py:105-112`](file:///srv/agy-workspaces/booster/agy-telemote/src/handlers/commands.py#L105-L112) | Calls `await context.bot.create_forum_topic(chat_id=chat_id, name=topic_name)`. On exception, falls back to `thread_id = origin_thread`. | **Compatible**: If Threaded Mode is enabled in BotFather, this call already succeeds in private DMs without code modification! |
| **Event Intake** | [`src/intake.py:339`](file:///srv/agy-workspaces/booster/agy-telemote/src/intake.py#L339), [`src/handlers/messages.py:48`](file:///srv/agy-workspaces/booster/agy-telemote/src/handlers/messages.py#L48) | `chat_id, thread_id = update.effective_chat.id, msg.message_thread_id or 0`. | **Compatible**: Any topic in DM carries a valid `message_thread_id` and is properly extracted. |
| **Delivery Presentation** | [`src/presentation.py:149, 430`](file:///srv/agy-workspaces/booster/agy-telemote/src/presentation.py#L149) | Uses `message_thread_id=self.send_thread_id`. | **Compatible**: Outbound progress bubbles and turn results target the topic thread correctly. |
| **State Database Schema** | [`migrations/001_initial.sql:2-11`](file:///srv/agy-workspaces/booster/agy-telemote/migrations/001_initial.sql#L2-L11), [`src/db.py:137-150`](file:///srv/agy-workspaces/booster/agy-telemote/src/db.py#L137-L150) | Table `topics` uses `thread_id INTEGER PRIMARY KEY`. Query uses `SELECT * FROM topics WHERE chat_id = ? AND thread_id = ?`. | ⚠️ **Architectural Risk**: If multiple users interact in flat DM mode (`thread_id=0`), `thread_id PRIMARY KEY` causes a unique constraint collision! In Threaded Mode, Telegram assigns unique positive IDs per topic, but composite `(chat_id, thread_id)` is the true relational identity. |
| **Documentation** | [`README.md:238-251`](file:///srv/agy-workspaces/booster/agy-telemote/README.md#L238-L251) | Explicitly asserts that Telegram does *not* support forum topics in 1-on-1 private DMs. | ❌ **Defect**: Completely out-of-date with Telegram Bot API 9.3/9.4. |

---

## 4. Recommended Architecture for this Repository

### 4.1 Dual-Mode Operation (Threaded DM vs Flat DM)

The Gateway should seamlessly support **both** styles of private DM interaction based on whether the bot has Threaded Mode enabled in BotFather:

1. **Threaded DM Mode (`has_topics_enabled = True`)**:
   - Private 1-on-1 chats have full Forum Topic tabs just like Supergroups.
   - Users can create topics using the native Telegram "New Topic" button or `/new [title]`.
   - Each topic tab operates as an isolated Session with independent turn trajectory, model tier, and queue.
   - `/status` and `/delete` operate cleanly per topic thread.
2. **Fallback Flat DM Mode (`has_topics_enabled = False`)**:
   - Single continuous session in thread `0`.
   - `/new [title]` resets the active Session context in the same thread.
   - The confirmation message informs the user:
     > *"Tip: To enable native topic tabs in 1-on-1 DM, enable Threaded Mode in [@BotFather](https://t.me/BotFather) Mini App → Bot Settings."*

### 4.2 Lifecycle & Startup Introspection

In `src/bot.py:post_init`:
- Query `me = await application.bot.get_me()`.
- Check `getattr(me, "has_topics_enabled", False)` and `getattr(me, "allows_users_to_create_topics", False)`.
- Log the detected mode:
  ```python
  if getattr(me, "has_topics_enabled", False):
      config.logger.info("Telegram Threaded Mode is ACTIVE: Forum topics enabled in 1-on-1 private DMs.")
  else:
      config.logger.info("Telegram Threaded Mode is DISABLED: Private DMs will run as single continuous sessions.")
  ```

### 4.3 Documentation Harmonization (`README.md`)

Update `README.md` Section 234-260 to reflect:
- Telegram supports Forum Topics in **both** Private DMs (via BotFather Threaded Mode) and Private Supergroups.
- Provide clear instructions on how to toggle Threaded Mode in `@BotFather` to enjoy multi-topic workflows without needing to create a Supergroup.

---

## 5. Design Decisions & Handoff to /to-spec

The following design decisions should be transitioned to `/to-spec` or `/grill-with-docs`:

1. **Database Schema Hardening**:
   - Should we migrate `topics` primary key from `thread_id INTEGER PRIMARY KEY` to a composite `PRIMARY KEY (chat_id, thread_id)` to prevent collisions between multiple users' fallback thread `0`?
2. **Onboarding & FAQ Updates**:
   - Add a dedicated troubleshooting section in `README.md` explaining how to enable Threaded Mode in `@BotFather`.
3. **User Feedback on `/new` Failure**:
   - When `create_forum_topic` fails in a private chat because Threaded Mode is disabled, provide friendly diagnostic text explaining that enabling Threaded Mode in BotFather enables multi-topic tabs.

---
