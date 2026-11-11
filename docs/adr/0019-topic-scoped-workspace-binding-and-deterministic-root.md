# ADR-0019: Topic-Scoped Workspace Binding and Deterministic Public Root

## Context
[ADR-0003](0003-lock-gateway-to-single-project-mode.md) locked `agy-telemote` to a single directory (`PROJECT_DIR`), forcing all Telegram forum topics in a Supergroup to share one Target Project and overwriting per-topic paths via `sync_all_topics_workspace()` on boot. Additionally, public onboarding templates (`.env.example`, `install.sh`, `docker-compose.yml`) and `src/config.py` defaulted or probed toward `/srv/agy-workspaces`, causing `PermissionError` failures on fresh VPS installations run by non-root users, and `manage.py new` provided no default project path.

For public VPS adoption where a single Supergroup coordinates distinct projects per topic (e.g., an individual topic bound to a `marketing` directory), the gateway needs safe, per-topic workspace overrides alongside a zero-sudo, deterministic default filesystem layout.

## 3-Gate Evaluation
1. **Hard to Reverse**: Changing the gateway's default directory topology (`WORKSPACE_ROOT` / `PROJECT_DIR`), relaxing the single-project boot sync invariant, and keeping `.gateway/state.db` anchored inside the default Target Project establishes persistent DB schemas, `.env` contracts, and containment boundaries across CLI onboarding, Docker volumes, and Telegram commands.
2. **Surprising Without Context**: Future contributors seeing `PROJECT_DIR/.gateway/state.db` hold metadata for topics executing in completely different directories—or wondering why implicit `/srv` auto-detection was removed in favor of `~/agy-workspaces`—need explicit architectural rationale reconciling ADR-0003 and ADR-0010.
3. **Real Trade-Off**:
   - Rejected migrating `state.db` out of `PROJECT_DIR` into `~/.config/agy-telemote/` or `WORKSPACE_ROOT/.gateway/`, which would have broken `manage.py attach`, `docker-compose.yml`, and ADR-0010's encapsulated workspace plugin layout.
   - Rejected permissive host-wide `/bind` in favor of strict `WORKSPACE_ROOT` containment (with opt-in `ALLOWED_WORKSPACE_ROOTS` whitelisting) to eliminate path traversal risks from chat commands.
   - Rejected implicit `/srv/agy-workspaces` probing so public installs behave deterministically across Linux VPS, Docker, and macOS hosts.

## Decision
1. **Deterministic Public Default Paths (`WORKSPACE_ROOT` & `PROJECT_DIR`)**:
   - Standardize the public default `WORKSPACE_ROOT` to `~/agy-workspaces` and default `PROJECT_DIR` to `~/agy-workspaces/default` across `src/config.py`, `.env.example`, `install.sh`, `manage.py`, and `docker-compose.yml`.
   - Remove implicit `/srv/agy-workspaces` auto-detection; custom deployments (such as `/srv`-hosted servers) configure `WORKSPACE_ROOT` and `PROJECT_DIR` explicitly via `.env`.

2. **Home Anchor + Per-Topic Binding Override (Amending ADR-0003)**:
   - Retain `PROJECT_DIR` as the Gateway's default Target Project and Home Anchor hosting `.gateway/state.db` (preserving full compatibility with ADR-0004 and ADR-0010).
   - Enable Supergroup Topic Bindings by default via `/bind`, allowing individual forum topics (`thread_id > 0`) to override their execution directory while preserving startup paths in `state.db` (disabling unconditional boot-time overwriting of non-null topic paths).
   - Provide an opt-out environment flag (`LOCK_SINGLE_PROJECT=true`) for dedicated single-repository deployments requiring strict ADR-0003 containment.

3. **Strict Workspace Root Containment & Shorthand Resolution**:
   - Enforce a containment jail on `/bind`: target paths must resolve inside `WORKSPACE_ROOT` or an administrator-configured path in `ALLOWED_WORKSPACE_ROOTS` (`.env`), rejecting protected system paths and out-of-bounds directories.
   - Support shorthand relative binding (e.g. `/bind marketing` resolves to `${WORKSPACE_ROOT}/marketing`).

4. **Missing Directory Confirmation Gate**:
   - When `/bind <path>` targets a valid contained path that does not yet exist on disk, pause behind an inline Confirmation Gate (`[📁 Buat Folder & Bind]`) rather than silently creating directories on typos, while supporting an explicit `--create` flag for one-step provisioning.

5. **Per-Project Upload Isolation**:
   - Route incoming Telegram documents, photos, and temporary voice assets for a Topic into `<Bound_Target_Project>/.gateway/uploads/` (automatically ensuring `.gateway/` is ignored in that Target Project's `.gitignore`), keeping project artifacts isolated from the Home Project.

6. **Mid-Turn Guard, Session Reset & Dual-Context Scope**:
   - Block `/bind` execution while a Turn is actively running or queued in `Topic Queue` for that topic.
   - Switching a Topic to a different Target Project immediately resets `conversation_id = None` and `last_synced_step_index = 0` to prevent cross-project context poisoning (binding to the currently active path is a safe no-op).
   - Allow `/bind` uniformly in both Supergroup Forum Topics (`thread_id > 0`) and 1-on-1 Flat DMs (`thread_id = 0`), and extend `/new` with an optional `--dir <path>` flag so multi-word titles remain unambiguous.

## Consequences
- **Positive:** Fresh VPS installations work out-of-the-box without `sudo` or permission errors, with identical defaults across Linux, Docker, and macOS.
- **Positive:** One Telegram Supergroup can manage parallel domains (e.g., `default`, `marketing`, `backend`) safely while keeping `.gateway/state.db` and single-project `manage.py attach` workflows intact.
- **Positive:** Shorthand `/bind <name>` and `/new <title> --dir <name>` optimize mobile Telegram UX while strict containment, Confirmation Gate directory creation, and mid-turn guards defend against path traversal, typos, and context poisoning.
- **Positive:** Uploaded files stay colocated with the bound Target Project rather than polluting the Home Project.
- **Negative:** Users wanting to bind directories outside `~/agy-workspaces` (e.g., `/var/www/site`) must first register the parent root in `ALLOWED_WORKSPACE_ROOTS` in `.env`.
- **Negative:** `MessageIntake` must resolve upload storage dynamically per-topic rather than sharing a single global `config.UPLOADS_DIR` path.
