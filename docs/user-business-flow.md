# Regular User Business Flow

This document describes the business flow for a regular Telegram user in the
Adhoc Assistant bot. It is intentionally short and structured so both humans and
agents can quickly understand the expected behavior.

## Scope

- Actor: a regular team member, not an admin.
- Channel: direct chat with the Telegram bot.
- Main goal: submit monthly availability for the adhoc schedule.
- Source of truth: the bot database, especially users, surveys, participants,
  responses, and tracked Telegram messages.

## Happy Path

```mermaid
flowchart TD
    A[User receives survey invite] --> B[User taps Start survey]
    B --> C[Bot closes invite button]
    C --> D[Bot opens availability form]
    D --> E{User choice}
    E -->|Fully available| F[Response is saved and confirmed]
    E -->|Select unavailable weekdays/dates| G[User edits selections]
    G --> H[User taps Confirm]
    H --> F
    F --> I[Bot closes the form]
    I --> J[Bot sends a new Saved confirmation message]
```

## Access And Start Flow

```mermaid
flowchart TD
    A[User sends /start] --> B{Is user allowed?}
    B -->|No| C[Bot says access is not available]
    B -->|Yes| D{Is there an active survey?}
    D -->|No| E[Bot says no active survey exists]
    D -->|Yes| F{Has user already confirmed?}
    F -->|Yes| G[Bot says response was already submitted; contact admin to edit]
    F -->|No| H[Bot sends or refreshes survey invite]
```

## Survey Interaction Rules

| Situation | Expected behavior |
|---|---|
| User taps the invite start button | Invite button is closed, then the availability form opens. |
| User marks fully available | Response is confirmed immediately, the form closes, and a saved message is sent. |
| User selects weekdays and/or dates | Both selection types may be combined before confirm. |
| User taps confirm | Response is confirmed, the form closes, and a saved message is sent. |
| User taps an old form after confirming | Bot must not process the response again; it should say the response was already submitted. |
| User taps an old form before confirming and survey is still open | Bot may process the action and continue the form. |
| User taps a form after the survey closes | Bot says the survey window is closed and suggests contacting an admin. |
| User is not allowed to use the bot | Bot says access is unavailable without exposing admin/owner details. |

## Collection Window

```mermaid
sequenceDiagram
    participant Bot
    participant User
    participant Group
    participant Admin

    Bot->>User: Send survey invite when collection starts
    User->>Bot: Start survey
    Bot->>User: Show availability form
    User->>Bot: Confirm availability
    Bot->>User: Saved confirmation
    Bot->>User: Daily DM reminder if not confirmed
    Bot->>Group: Last-day group mention for unconfirmed users
    Bot->>Admin: Preview after collection closes
```

## Deadline Behavior

- An upcoming production survey closes at local midnight on the first day of
  the month being planned, i.e. the end of the preceding month. For example,
  the Jalali 1405-08 survey closes at `2026-10-23T00:00:00+03:30` in Tehran.
  Short `survey_collect_for` / `revision_collect_for` settings cannot shorten
  this monthly window, including when an admin adds juniors and requests revisions.
- Debug surveys retain their configured short collection/revision windows.
  For a late production correction after the planned month has started, an
  existing future deadline is retained; otherwise the configured correction
  duration applies. Explicit `--set-survey-closes-at` remains an admin override.
- Existing survey rows are not rewritten just by deploying. If an earlier
  revision already stored a short deadline, update that survey's `closes_at`
  while it is still editable. Changing the date alone does not reopen a closed survey.
- Collection can finish early when all required participants confirm. Starting
  a revision clears confirmation only for its selected participants.
- During the collection window, only unconfirmed participants should receive
  reminders.
- On the last day, unconfirmed participants may be mentioned in the configured
  group/topic.
- When the collection window ends, missing responses are treated as fully
  available unless an admin updates them manually.
- After the deadline, regular users should not be able to submit a normal
  response through stale survey buttons.

## Admin-Triggered Exceptions

Regular users normally cannot edit a confirmed response by themselves. Admins
can still intervene through explicit commands:

- resend a fresh editable form to a selected user;
- update a user's survey availability directly during collection;
- update an already-published schedule entry during the month;
- remove a participant from the current survey;
- deactivate a user for future surveys.

When an admin resends a fresh editable form, the new submission may overwrite
the previous survey response for that user and survey.

## Idempotency And Message Handling

```mermaid
flowchart LR
    A[Telegram update] --> B{Seen update_id?}
    B -->|Yes| C[Skip duplicate]
    B -->|No| D[Handle action]
    D --> E{Already confirmed?}
    E -->|Yes| F[Do not reprocess]
    E -->|No| G[Save response]
    G --> H[Close tracked active forms/invites]
```

Business requirements:

- A Telegram update must not be processed twice.
- A confirmed survey response must not be accidentally submitted twice.
- Old form and invite messages should be closed best-effort.
- Survey messages are tracked per survey and per user so interactions stay tied
  to the correct survey.
- If the service crashes, duplicate updates should be skipped after restart when
  they were already recorded as processed.

## Data Ownership

| Data | Meaning |
|---|---|
| User | A Telegram account known to the bot, with access and active status. |
| Survey | One monthly availability collection cycle. |
| Participant | A user expected to answer a specific survey. |
| Response | A user's availability for one survey. |
| Survey message | Telegram invite/form message tied to one survey and user. |
| Schedule entry | Final per-day adhoc assignment after admin approval/publish. |

## Non-Goals For Regular Users

- Regular users do not approve previews.
- Regular users do not publish schedules.
- Regular users do not change bot runtime settings.
- Regular users do not see admin identity or ownership details when access is
  denied.
