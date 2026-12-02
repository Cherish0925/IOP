# Operating conditions

A condition is something an experiment relies on: an alignment, a lock, a warm-up, a calibration, a reference. It has a verification, a tolerance, corrections and often a validity time. A platform states its own; an instrument's own are named `<device>.<id>`.

Separate what the experiment varies from what maintenance restores. Use the experiment's current target when a setpoint changes; an intentional change is not drift to undo. Put apparatus-specific observations and corrections in the platform, device or saved method, so the same maintenance mechanism can serve different experiments.

## State

`operating_conditions()` lists them with their state; `platform` or `device` narrows it, `condition` returns one with statistics and records.

| State | Meaning |
| --- | --- |
| `holds` | Verified within tolerance and still valid |
| `due` | Its validity ended or it was invalidated; verify again |
| `lost` | Verified outside tolerance and not restored |
| `unknown` | Never verified |

## Maintaining

`operating_conditions(maintain=true, platform=..., request_id=...)` verifies what is due and corrects what drifted, dependencies first; `conditions=[...]` or `device` narrows it, `force` verifies again what holds, `run_id` runs it inside an experiment that reserved the instruments. The reply returns within `wait`; read on with `maintenance=<id>`. After a physical disturbance, `invalidate="what happened"` with `condition`, `conditions`, `platform` or `device` marks the selection due; `disturbance` with `platform` names an event the platform lists, such as `enclosure_opened`, and marks what it acts on.

Automatic upkeep uses machine observations and corrections. It reports observations, target readings or adjustments still needing a person in `left_for_a_person`, and continues independent conditions. Request maintenance explicitly when a person is available to perform those steps. An unresolved observation retains its prior state; it does not become a new measurement.

## Relying on conditions

- `requires: [...]` on `submit_experiment`, `start_experiment` or `submit_program` names what must hold. Without `upkeep`, maintain them before submitting; otherwise the reply is `conditions_not_held`. With `upkeep`, the Runtime prepares them before dependent operations start.
- `upkeep: true` has the Runtime keep them inside the experiment: before an operation starts it renews what is due or about to expire and corrects what drifted, then goes on. Use it for work longer than a validity time. A continuous experiment reserves the instruments maintenance uses; a step graph reserves them itself. A validity too short to last from a verification to the next operation cannot be kept: after three renewals in a row that an operation free to start waited for, it fails and says so; review maintenance and acquisition timing and the `valid_for` setting; extend validity only when observations support it. An experiment with nothing to run, or waiting for an instrument, is kept for as long as it stays so.
- A platform that declares `upkeep` is kept while idle; `lab_context.setup.upkeep` shows the next observation and what it waits for.

## Data in doubt

A reading its instrument reports as uncertain (`quality`: overload, invalid input, outside the measuring interval) is marked `in_doubt.quality`, and a verification that reads it is unusable. When a verification finds a condition lost, each operation in progress since it last held is marked `in_doubt`, with `since`, `found` and `outcome`; a disturbance reported while an operation ran marks it with the outcome `disturbed`. `experiment(run_id, in_doubt=true)` lists only those.

`"retake": true` on a sweep or repetition of a device operation in a step graph takes those points again once the condition is restored, before the next point; the sweep gathers what the retakes read, and the first readings stay with `retaken_by`. Declared bindings retain their input operation IDs; results that consumed doubtful inputs keep `in_doubt.source_operations`. Retakes do not clear those downstream records or replay actions whose arguments came from doubtful data.

## Defining

A tolerance can judge several readings: `"samples": 10, "interval": 2` with `"statistic": "std"`, `"span"` or `"slope"` and a `maximum` states that readings are steady; and agreement with a value: `"accept": {"target": {"device": "oven", "operation": "read_setpoint"}, "within": 0.5}` compares the reading with the setpoint the instrument holds, `"target": 100.0, "relative": 0.001` with the certified value of a standard. The value recorded is then the deviation. A tolerance may carry its unit, `"within": "20 mK"`, when the reading's unit is described; it is kept in the unit of the reading.

A mean near a target does not establish stability; use a separate spread or drift condition when both are required. `usable` applies to every sample unless it explicitly chooses a statistic. Dynamic targets convert between declared units; without unit declarations both readings must already share a numeric convention. Instrument-reported invalidity remains unusable, including when the selected value comes through a saved method. Cancelling maintenance interrupts sampling and settling waits.

`"accept": {"bits": 60}` requires all those status bits to be clear in every sample. Registers keep exact integer values; do not combine `bits` with a numeric tolerance or statistic. IEEE 488.2 `*ESR?` reports command-related events in bits 2–5 and clears them when read. A subsequent zero describes events since the last read or clear; establish recovery with the physical or setting readback the experiment needs. `STAT:QUES:COND?` reports present states, with bits from the instrument manual. `SYST:ERR?` returns and removes one error-queue entry; parse its integer code and compare with zero. Give queries that consume status history one owner and retain their replies.

`"each": {"channel": [1, 2, 3]}` writes one condition per channel, input or axis. `{channel}` substitutes in names, descriptions, dependencies, operations, arguments and result paths; a whole placeholder keeps its type. The id must name every variable. Lists contain 1–100 strings or integer indices; one template has at most 10000 combinations. Local conditions take precedence over model conditions with the same expanded name.

Conditions are part of a platform definition (`configure_platform`) or of an instrument's record. Add or revise them from what the experiment requires, the instrument's manual and what the operator knows; `configuration_schema("platform")` gives the fields and `guide("priors")` the questions that fill them and the priors common to apparatus of every field. A correction can be an operation, a saved operation, or `tune`, a bounded local adjustment of settings against the verification value; it is not a global optimizer.
