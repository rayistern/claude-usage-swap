# Swap strategies

The "strategy" knob controls which account `cus` picks as a swap target when an account crosses a threshold. Set in `~/claude-accounts/config.yaml` under `strategy:`. The picker is invoked by `decide_swap()` after the threshold check decides we need to swap *away* from the current account.

## Plan sizes and percentages

Each usage percentage is the share of that account's own window already used. Window capacity varies by plan size, so equal percentages can represent different amounts of remaining capacity. Swap strategies do not adjust for plan size.

In `cus panes --me`, both estimates cover only the 5-hour window. Neither accounts for weekly allowances.

- `SIZING` estimates how long the current account's headroom will last. It uses the higher of the account's measured burn rate across all panes and this pane's burn rate. If required inputs are missing, the line says `unknown` or is absent.
- `PLACEMENT` estimates how long another account's headroom would last if this pane moved there. It skips disabled and past-due accounts. Accounts without a fresh tier or headroom reading appear on a separate `no estimate` line. The estimate adds this pane's burn rate to the other account's own rate. If that rate is unmeasured, the line says it assumes the account is idle. The `PLACEMENT` line is absent if no other account has an estimate.

The current account's measured burn rate already includes this pane, so `SIZING` doesn't add it again. Compare the two estimates only roughly.

## Current strategies (shipping in v0.1)

### `smart` (recommended default)

Designed for the user-stated goal: **never go over 80% of 7-day usage; route on 5-hour dynamics**.

Pipeline:

1. **Filter** — drop blocked accounts (token expired, rate limited, poll error).
2. **Hard 7d cap filter** — among candidates, keep only those with `current_7d_pct < hard_7d_cap_pct` (default 80%). If ALL candidates are at/above the cap, fall back to using all of them (we have to swap somewhere).
3. **Score** each remaining candidate:
   - **Headroom score**: `(100 - 5h%) × five_hour_headroom_weight + (100 - 7d%) × seven_day_headroom_weight`
   - **Burn-soon bonus**: if the candidate's 5h clock is ticking (`current_5h_pct > 0`) AND its 5h window will reset within `burn_window_hours` (default 2), add a bonus proportional to how soon the reset is. Sooner reset = bigger bonus. **Reasoning**: a 5h window that's about to reset has "free" remaining capacity — if we don't use it, it goes to waste. The user articulated this exactly: "if one resets in 1 hour, that one should be burned before the one that resets in 4 hours."
   - **Reset-proximity preference** (`reset_proximity_weight`, default 8.0; GH #42): beyond the `burn_window` cutoff above, a small continuous term spanning the full 5-hour horizon that still leans selection toward the earlier-resetting account. Scaled small so it only breaks genuine ties — the headroom score (0–100) and burn-soon bonus dominate. Set to 0 to disable.
   - **Cold-account penalty** (off by default): if `current_5h_pct == 0`, deprioritize. The 5h clock starts on the first message — an account at 0% has its clock NOT ticking. Future "straddle" strategies (see below) may want to favor keeping at least one cold account in reserve.
   - **Lane-load penalty**: subtract the same penalty as `headroom` for lanes already running on the account.
4. **Trigger 2 (hard 7d cap on *active* account)** — separately from the picker, `decide_swap()` checks the active account's 7d. If it crosses `hard_7d_cap_pct`, swap immediately regardless of the progressive ladder. This is what enforces "never go over 80%."

Config (`smart_strategy:`):

```yaml
smart_strategy:
  hard_7d_cap_pct: 80                  # the user's hard line on 7d
  burn_window_hours: 2                 # 5h-reset-within window for burn-soon bonus
  burn_soon_weight: 1.0
  five_hour_headroom_weight: 0.6       # weight for 5h in base headroom score
  seven_day_headroom_weight: 0.4
  reset_proximity_weight: 8.0          # full-horizon lean toward earlier-resetting account (GH #42); 0 = off
  cold_account_penalty: 0              # off by default; >0 to enable
```

### `headroom`

Like `smart`, this strategy applies the hard 7-day cap. It favors the account with the most percentage headroom. It weights the unused percentages in the 5-hour and 7-day windows, then subtracts any lane-load penalty. It skips the burn-soon bonus, reset-proximity preference, and cold-account penalty.

Config (`headroom_strategy:`):

```yaml
headroom_strategy:
  hard_7d_cap_pct: 80
  five_hour_weight: 0.7
  seven_day_weight: 0.3
```

### `lowest_usage`

Pattern lifted from cux's "balanced." Sorts non-blocked candidates ascending by 7d util; ties broken by 5h util. No burn-before-reset logic; picks whoever has the lowest 7-day percentage. (Since GH #17 the **universal hard-7d-cap filter applies to every strategy**, including this one — no strategy will pick a candidate at/above `hard_7d_cap_pct`, and, when the per-model weekly gate is on, at/above the per-model cap either. See "Per-model weekly cap" below.)

Trade-off: predictable but blunt. Doesn't consider reset times or the 5h-vs-7d tension. Use when you want the simplest defensible behavior.

### `drain`

Pattern lifted from cux's "drain." Tries to deplete the current account before switching. Pass 1: pick a candidate with both 5h *and* 7d below its own `next_swap_at_pct`. Pass 2 (fallback): any candidate with 5h headroom. Doesn't pick at all if no candidate has headroom.

Trade-off: maximizes "stay on one account" before rotation. Inverse of `lowest_usage`.

### `strict_priority`

Respects the `priority:` field in each account's `accounts:` config entry. Sorts candidates by priority ascending (1 = highest), picks the first one that has headroom on both windows.

Trade-off: deterministic — you'll always rotate in priority order. Use when accounts have a defined preferred-use order (e.g. "burn the secondary first").

### `round_robin`

Cycles through accounts in name order. Ignores usage data.

Trade-off: blindest possible strategy. Useful for testing.

---

## Per-model weekly cap (strategy-independent, GH #100)

The usage API reports per-model weekly usage (e.g. Fable, Sonnet) in addition to the aggregate 5h/7d windows. `per_model_weekly.gate_enabled: true` folds this into swap decisions for the models listed in `per_model_weekly.models`.

Key point: per-model weekly is a **hard cap, not a ladder signal**. It does *not* feed the progressive ladder (so a tracked model climbing through 80% → 90% does **not** trigger the gradual ladder swaps that aggregate 5h/7d do). Instead it acts only on the hard-cap paths:

- **Force-swap**: when a tracked model's weekly reaches `per_model_weekly.cap_pct`, the active account is swapped off — and
- **Target filter**: no account is chosen as a swap target while a tracked model of *its* is at/above `cap_pct`, so an exhausted account drops out of rotation until its week resets.

`cap_pct` defaults to `null`, meaning "inherit the strategy's `hard_7d_cap_pct`." Set it explicitly to decouple the two ceilings — e.g. `cap_pct: 97` swaps a Fable-exhausted account off at 97% while the aggregate 7d cap stays at, say, 90%. This is the "leave the account when Fable is done for the week, and don't come back to it" behavior.

**Pools interact with this** (per_session / hybrid modes): a slot's rotation-set pool decides whether the per-model cap applies to *that* slot. **premium** pool (default) honors the cap — good for premium-model work where an exhausted account is useless. **standard** pool ignores it — a model-exhausted account still has aggregate headroom that serves standard-model work, so a standard slot keeps using it rather than stranding that headroom. Set per slot via `cus pool <slot> <p>` / `cus launch --pool <p>`; the default is `per_session.default_pool`.

---

## Proactive triggers (strategy-independent)

These fire in `decide_swap()` regardless of which `strategy:` you pick, because they're about *when* to swap, not *which account* to pick.

### `burn_before_reset` (GH #42)

The ladder / hard-cap / reactive triggers only fire when the **active** account climbs toward its own cap — they never move you **onto** an account whose 5-hour window is about to reset. But a 5h window is "use it or lose it": when it rolls over, accrued usage resets to zero. So the best place to be just before a reset is **on the about-to-reset account**, draining its remaining capacity, while leaving the far-from-reset account's window pristine for later. This is the trigger half of the user request "we should have always been on the closer-to-[reset] session"; the `smart` strategy's burn-soon bonus + `reset_proximity_weight` are the *selection* half.

Fires only when the ladder *wouldn't* (active still below its step), so the two never compete. Guardrails (all must hold):

- a usable target exists (reuses the active `strategy`'s picker + all its filters — never lands on a blocked / over-7d-cap / about-to-re-trip account);
- the target's 5h window resets within `reset_window_minutes`;
- the target still has unused 5h capacity worth draining (`100 - 5h% >= min_candidate_headroom_pct`);
- the active account's 5h window resets at least `min_reset_gap_minutes` **later** than the target's (or its clock isn't ticking at all).

Always fires at **tier 1** (wait-for-Stop, defer if cache warm) so it never interrupts an in-flight turn — see the 2026-05-19 incident where a botched mid-turn relaunch burned ~4% of a 5h window.

Config (`burn_before_reset:`):

```yaml
burn_before_reset:
  enabled: true                 # walk-back: set false
  reset_window_minutes: 30      # target's 5h must reset within this
  min_reset_gap_minutes: 60     # active's 5h must reset >= this much later than target's
  min_candidate_headroom_pct: 15 # target's unused 5h headroom must exceed this
```

### `defer_swap_near_5h_reset` (GH #51)

The complement of `burn_before_reset`: where that one swaps you **onto** a soon-to-reset account, this one declines to swap **away** from the active account when *its own* 5h window is about to reset anyway. At ~70% climbing toward the ladder step with the 5h reset minutes away, swapping is pointless churn — the reset drops 5h back to ~0 on its own and `maybe_reset_thresholds` resets the ladder. "We could have just easily waited" (user, 2026-05-28).

Applies to the **ladder path only**. Defers (waits, swaps nothing) when all hold:

- the 5h window is the **sole** window at/over the threshold — a reset zeroes 5h but leaves 7d untouched, so if 7d is also over we'd just re-trip next cycle (don't defer);
- the 5h window resets within `wait_window_minutes`;
- 5h is **below** `max_defer_pct` — if it's already near the cap, don't gamble on waiting (usage could spike to a real 429 before the reset).

Hard-7d-cap and reactive-429 bypass this (emergencies; 7d doesn't reset soon). The reactive-429 hook is the backstop if usage spikes past the cap before the reset lands.

Config (`defer_swap_near_5h_reset:`):

```yaml
defer_swap_near_5h_reset:
  enabled: true                 # walk-back: set false
  wait_window_minutes: 15       # defer the ladder swap only if 5h resets within this
  max_defer_pct: 90             # ...unless 5h is already this high (too close to cap to risk waiting)
```

### `lazy_swap` — cache-aware lazy background swap (GH #56)

The cost model behind the swapper inverted once **background-swap mode** (`hot_swap.enabled: false`) proved out in production. The credential file is swapped globally and live Claude Code sessions re-read it on their next request, so a swap **never interrupts anyone** — usage just moves to the new account. The *only* cost of a swap is a one-time **prompt-cache rebuild** (Anthropic's prompt cache has a ~5-minute TTL) on the live sessions that make their next call on the new account.

That changes the optimal policy. The old rules swapped early/often (low ladder steps, burn-before-reset) to avoid an account hitting its cap and **rate-limiting** a live session. In background mode hitting a cap is cheap — new sessions just go to the other account. So swapping early no longer saves anything; it just burns cache. The right time to swap is when it's **free** (cache already cold) or **necessary** (near a cap).

`lazy_swap` implements exactly that. When a swap decision is **deferrable** (a ladder swap below saturation, or burn-before-reset), the daemon checks whether any live session is still cache-warm (last transcript activity younger than `cache_window_seconds`). If so it **defers** — does nothing, re-evaluates next cycle. The swap fires later, once either:

- the cache goes cold (no warm session) → the swap is now free, or
- the active account climbs into urgent territory (5h saturation / hard 7d cap / a reactive 429) → the decision becomes **non-deferrable** and bypasses the gate.

Urgent swaps are **never** deferred — `deferrable` is set per-trigger in `decide_swap` (NOT inferred from tier, because a hard-cap swap can land at tier 2), so the daemon will always escape a maxed account rather than strand a session into a rate-limit.

Applies in **background mode only** — hot-swap mode has its own per-pane cache-bust deferral (`hot_swap.cache_bust_window_seconds`). Every deferral is written to the decision log; inspect with `cus decisions`.

Config (`lazy_swap:`):

```yaml
lazy_swap:
  enabled: true                 # walk-back: set false to swap on every ladder trip (old behavior)
  cache_window_seconds: 300     # "warm" = last activity younger than this (≈ prompt-cache TTL)
```

This is the keystone of GH #56. Remaining items there (saturated-both freeze, ladder-step re-tuning for the new cost model) build on it.

---

## Future strategy directions

These are designed but not implemented. Document, file as GitHub issues, or contribute via PR.

### `llm` (tracked: GH #43)

Hand the swap decision to an LLM instead of a hand-coded scoring function. The operator expresses policy in **natural language** (`llm_strategy.policy`) and the model weighs richer/fuzzier context — per-account usage + reset timestamps, ladder step, recent swap history, live tmux sessions and their activity, poll staleness — into a schema-constrained `{target, tier, reason}`.

**Must degrade gracefully**: API down/slow/over-budget → fall back to `fallback_strategy` (deterministic); the daemon never blocks or crashes on the call. **Guardrails win**: the LLM output is advisory — the same hard filters that protect the deterministic pickers (hard 7d cap, blocked-account exclusion, hysteresis, would-immediately-re-trip) still gate the final swap. Cheap on Haiku + prompt-cached; consider `max_decision_age_seconds` to avoid calling when nothing changed. Full design in GH #43.

**Why deferred**: adds a network dependency + API cost to a currently fully-offline-deterministic daemon, and needs the graceful-degradation + guardrail-validation scaffolding before it's safe to ship.

### `staggered_straddle`

**The user's vision** (verbatim): "we eventually can straddle the accounts so there's always one resetting."

**Concept**: actively manage 5h windows across N accounts so that at any moment, *at least one account* is within minutes of resetting. The 5h window resets 5 hours after first message — by staggering "first messages" across accounts, you create a continuously-resetting pool.

**Why it matters**: if you have 3+ accounts and stagger them by ~1.5 hours each, you guarantee that whenever your active account is approaching its 5h cap, another account is *about* to reset (or has just reset) and is fresh. This eliminates the "all accounts hit 5h cap simultaneously" failure mode.

**Implementation sketch**:

1. Treat the daemon's state as a *scheduler*. Track when each account's 5h window started (timestamp of first message in current window) and project when it'll reset (start + 5h).
2. Before swapping, compute the "schedule gap" — the time until the *next* reset across all accounts.
3. If the gap is large (e.g. >2 hours away from a reset), prefer swapping to a COLD account (`current_5h_pct == 0`) to start its clock — this seeds a new staggered window.
4. If the gap is small (some account is about to reset), prefer the burn-before-reset behavior of `smart`.
5. Adjust over time: if the schedule drifts (e.g. all 5h windows trended to reset within 30 minutes of each other), force-swap to a cold account to re-stagger.

**Why deferred**: requires modeling each 5h window's start time (not just its reset time, which we have), needs "schedule health" metrics, and depends on having ≥3 accounts. The current 2-account user-base benefits less.

### `cost_aware`

**Concept**

This proposed strategy would route by tokens per dollar instead of usage percentage. It is unimplemented, and no current strategy routes by tokens per dollar.

**Implementation sketch**

The operator would supply each plan's price because the tool tracks no prices. The strategy would divide estimated token capacity by that price to get tokens per dollar. It would use that figure to weight the headroom score. Only the 5-hour window has a capacity calibration. The 7-day term has none yet.

The weighted ranking would exclude accounts whose tier `resolve_plan_tier` marks ineligible for sizing. Sizing requires a known multiplier and a profile reading no older than `plan_tiers.profile_max_age_hours` (24 hours by default). Never use the credential file's `claudeAiOauth.rateLimitTier`. Sign-in sets it and token refreshes leave it unchanged. Its stored copy, `plan_tier_file`, is for display only.

**Why deferred**

Exact token limits per tier are unknown. For tiers with a known multiplier, the tool uses a configured estimate of how many new tokens consume one percentage point of the 5-hour window.

### `time_of_day_aware`

If the user has a primary use-case window (e.g. working hours 9-5), use the "best" account during those hours and rotate during off-hours when high-quality availability matters less.

**Implementation sketch**: config knobs for `working_hours_start`/`working_hours_end`. During working hours, use `strict_priority`. Off-hours, switch to `drain` to deplete secondaries.

**Why deferred**: highly user-specific; the user hasn't asked for it.

### `quota_predictive`

Forecast tomorrow's usage based on the past 7 days' burn rate. If projected usage on the active account would breach 80% in the next 12 hours, swap proactively.

**Implementation sketch**: rolling average of recent usage (the 7d-window-delta-per-hour) → linear projection → swap if projected to cross threshold before next reset.

**Why deferred**: needs historical usage tracking (not currently kept beyond what's in `state.json`'s `last_poll_ts`).

### `multi-machine coordination`

If `cus` runs on multiple machines and both poll the same accounts, both daemons could independently decide to use the same swap target, double-burning it.

**Implementation sketch**: shared SQLite over NFS, or a small coordinator service. Each daemon reads/writes a lease on the active account choice; daemons defer to whichever holds the lease.

**Why deferred**: assumes infrastructure (NFS, coordinator) we don't require. The user's setup is currently single-machine.

### `subagent-budget`

When a subagent is active, the daemon already defers swaps (via `subagent_skip`). A smarter version: estimate the subagent's *expected* token burn (from past subagent histories in `tool_use.log`), reserve that headroom, and refuse to swap to an account that wouldn't have room.

**Implementation sketch**: per-subagent-type token budget; subtract estimated budget from candidate headroom score.

**Why deferred**: subagent burns vary wildly by task; modeling this accurately needs per-task signals (not currently captured).

---

## Picking a strategy

| If you want... | Use |
|---|---|
| The user's stated goal (never go over 80% 7d, route on 5h) | `smart` |
| Hard 7d cap but simpler scoring | `headroom` |
| Maximum predictability, no time consideration | `lowest_usage` |
| "Burn one account before touching others" | `drain` |
| Strict ordering across accounts | `strict_priority` |
| Cycling for testing | `round_robin` |

Switch with `cus config --edit` (set `strategy:` value), then `systemctl --user restart cus.service`.

Combine with `thresholds.steps` to control when swaps trigger (the progressive ladder), and `hot_swap.enabled` to control whether live sessions get restarted on swap.
