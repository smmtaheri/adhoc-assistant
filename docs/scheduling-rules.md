# Scheduling Rules

This document is the business source of truth for monthly adhoc scheduling.
Rules are grouped by type so humans and agents can change or audit the scheduler
without reading the whole codebase first.

## Rule Types

| Type | Meaning |
|---|---|
| Hard constraint | Must be satisfied. If impossible, the preview must warn the admin. |
| Weighted fairness rule | Should be optimized with a weight. Can be traded off against other soft rules. |
| Admin review warning | Does not block approval, but must be visible before publishing. |

## Hard Constraints

- Fridays are not scheduled.
- Every non-Friday workday must have a main adhoc owner.
- Every non-Friday workday must have a backup.
- A member unavailable on a specific date or weekday must not be assigned on
  that day, either as main or backup.
- Main and backup should be different people.
- Exception: if exactly one member is available for a day, that same member must
  be assigned as both main and backup rather than leaving backup empty, provided
  that member is normal. A junior must never be used as backup, even as fallback.
- Junior members have at most one main assignment per Saturday-Friday week,
  including assignments in the previous month. Missing coverage is reported;
  these limits are never relaxed to fill a gap.
- Thursday main assignments must not repeat within a month when a complete
  matching of available members to Thursdays exists. If repetition is necessary,
  minimize it and show the affected member by name in the admin preview.

## Member Scheduling Level

- `schedule_level` is a persistent user property (`normal` or `junior`), separate
  from team role and admin access. Existing users migrate to `normal`.
- Survey participants retain a scheduling-level snapshot. New preview builds use
  the user's latest level and refresh that snapshot; existing live schedules and
  sent-reminder markers are not changed by a level update.
- Omitted upsert flags preserve the old level. A dedicated level update changes
  only that field and its update timestamp.
- When the main is junior, rotate eligible normal backups across that junior's
  assignments and across all junior-support duties. Prefer a different mentor
  from the previous pairing and previous junior-support duty when possible,
  then balance total junior-support load and pair counts using recent history.
  Availability and the prohibition on junior backups still apply. Reuse is
  allowed when eligible coverage makes it necessary.
- Junior support carries an extra workload weight in subsequent main/backup
  selection. The admin report and offline preview show `junior_backup_count`
  separately. Published snapshots retain the main's scheduling level so later
  promotion cannot erase the mentor's historical support load.

## Workload Score

The monthly `workload_score` uses policy version `v2`:

| Duty | Points |
|---|---:|
| Main adhoc | 3 |
| Backup | 1 |
| Thursday main (additional) | 3 |
| Thursday backup (additional) | 1 |
| Junior support / onboarding (additional) | 4 |

The score is stored per calendar/month/person in `monthly_workload` with the
component counts, normal-member rank, roster size, schedule level, and policy
version. Equal scores share a competition rank (1, 1, 3); rank 1 is the lowest
workload. Juniors get a score but are excluded from normal-member ranking.
The published image orders all members from higher to lower monthly workload
and shows the numeric score without appending a junior label. Each person's
publication DM includes their score and rank.

For the next month, compare each normal member's score with the normal roster's
mean in each of the prior three months. Carry the centered differences with
decay weights 1, 0.5, and 0.25, newest month first. Use that balance to set an
explicit monthly workload target, rather than merely breaking candidate ties.
A mentor's junior-support
duty costs 5 points on a normal workday (backup 1 + onboarding 4).
A newcomer has no historical balance; months spent as a junior do not create
debt after promotion.

### Whole-month compensation

1. Build a feasible seed, matching Thursday roles and reserving junior slots.
2. Divide the total normal workload (including Thursday extras and onboarding)
   by the active normal roster size. This is the team's monthly mean.
3. Recenter historical balances among established active normal members. Project
   corrections onto a zero-sum interval capped at **20% of that monthly mean**.
   Newcomers get zero correction. The target is `mean - correction`: positive
   historical surplus lowers the target; historical deficit increases it.
4. Optimize the **whole month**, exchanging main/backup roles, dates and mentors.
   Independent compensating two-date changes can escape simple-swap dead ends.
   Squared deviation from workload targets is the main objective; role balance,
   weekly spreading, Thursday history, weekday rotation and mentor rotation are
   also scored. Lack of Thursday availability does **not** lower a person's
   workload target; ordinary duties/onboarding may compensate when feasible.
5. Recount every statistic from the final schedule. Include `workload_target`,
   `history_workload_balance`, and `history_workload_correction` in preview stats
   and survey JSON for audit. Existing workload-table component counts and the
   `v2` scoring formula remain unchanged; no new database migration is needed
   for this optimizer.

The seed's junior participation per person/week and its coverage are preserved,
but junior dates may move within the same week. Optimization cannot worsen the
seed's team-wide Thursday repetition/dispersion or weekly stacking. These are
global safeguards, not frozen assignments or individual normal quotas. Existing
unavoidable gaps remain visible for admin review. A bounded deterministic local
search is used: target scores are goals, not guarantees of an exact score or a
mathematically global optimum. The 20% limit bounds **target corrections**, not
every actual score when availability prevents the desired distribution.

## Weighted Fairness Rules

- Main adhoc is heavier than backup and must carry higher fairness weight.
- Backup should still be distributed fairly, with lower weight than main.
- Thursdays have the highest weekday weight because they are harder days.
- Thursday main ownership must be fair across the recent 2-3 month window.
- Thursday backup ownership should also be spread, with lower weight than
  Thursday main.
- Every normal member with no Thursday duty in the immediately preceding
  fairness window must get at least one Thursday duty (main or backup) if an
  available slot exists. Use a rolling two-month window when the normal roster
  fits the current month's Thursday role slots; otherwise use three months.
  Juniors are exempt. If availability or capacity makes this impossible, name
  the unassigned members in the admin review warning.
- Saturdays are usually bug-heavy and should be spread across people.
- A normal member should get at most one main assignment per Saturday-Friday
  week whenever the available roster permits it; repeat only when necessary.
- Normal members should get at most two total duties (main and backup combined)
  per Saturday-Friday week whenever the available roster permits it; relax this
  preference for coverage in the seed, then do not increase aggregate excess
  during whole-month optimization.
- Consecutive and near-consecutive duties should be avoided when another
  available person can cover the date.
- Juniors must not be assigned on Thursdays. If no normal member is available,
  leave that Thursday unassigned for admin review rather than using a junior.
- A person assigned today should preferably not be assigned tomorrow or the day
  after.
- Weekday ownership should rotate so one person does not repeatedly get the same
  weekday.
- Fairness must consider recent history, not only the current month.

History uses the three calendar months before the target month. Reconstruct main
and backup Thursday counts separately from published daily entries, falling back
to approved production snapshots or legacy aggregate statistics with a warning.
Legacy display names are resolved using participant identities and current user
aliases; ambiguous names must be reported rather than guessed. New published
statistics use canonical person keys, while display names remain cosmetic.

Compare each historical month with that month's eligible normal roster before
carrying surplus/deficit forward. A newcomer has no historical debt; junior months
do not create catch-up debt on promotion. Tie-breaking is deterministic for a
given target month but rotates between months instead of using alphabetical order.
Seed Thursday main assignments as a whole-month matching among normal members,
then plan eligible normal backups with separate role history. Thursday winners
are reserved before earlier dates are assigned, avoiding greedy Wednesday/Thursday
stacking. Whole-month optimization may subsequently exchange those duties without
worsening Thursday repetition or removing a due member's required Thursday duty.
Juniors remain eligible for non-Thursday main duties and are limited to one main
assignment per Saturday-Friday week.

## Availability And Fairness Warnings

If one or more members mark themselves unavailable so much that the schedule
cannot be fair, the admin preview must show a short warning.

The admin preview must also flag every member who marks one or more Thursday
workdays unavailable. Thursday availability is a deliberate review point
because Thursday assignments have the highest fairness weight. This warning is
non-blocking, but it must add the member to the correction/resend flow.

The warning should:

- name the affected members;
- show how many workdays they are available for;
- explain that the bot may not be able to build a fair schedule;
- keep approval possible;
- allow the admin to request corrections and resend forms to those members.

Examples:

- A member is available for only 1 out of 26 workdays.
- A member has fewer available days than their expected fair main share.
- A member is unavailable for most of the month and this creates visible main
  assignment imbalance.

## Review Flow

```mermaid
flowchart TD
    A[Build schedule preview] --> B[Validate hard constraints]
    B --> C[Compute fairness and availability risks]
    C --> D{Warnings?}
    D -->|No| E[Admin sees ready preview]
    D -->|Yes| F[Admin sees needs-review preview]
    F --> G{Admin choice}
    G -->|Request corrections| H[Send editable forms to flagged members]
    G -->|Rebuild preview| A
    G -->|Approve anyway| I[Publish schedule]
```

## Implementation Notes

- Rule weights should live outside the main scheduling loop when practical.
- Preview output should include both human-readable text and structured
  `review_json`.
- Tests should cover hard constraints, Thursday fairness, Saturday spreading,
  spacing, history-aware fairness, and admin warnings for extreme
  unavailability.
