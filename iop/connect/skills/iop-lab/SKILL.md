---
name: iop-lab
description: Use IOP to connect instruments, run experiments and research, and continue work from saved laboratory results.
---

# Work with the laboratory

IOP runs experiments beside the instruments and keeps their results across conversations. Execute instrument actions through the laboratory's IOP service. Choose methods and conditions for the research question and available apparatus; examples illustrate choices rather than a required sequence.

Lead the task and keep the researcher informed of meaningful progress. Read existing records and manuals before asking. Ask a short, specific question when a missing goal, apparatus fact or physical action changes the next step; say what it will resolve. When the researcher is unavailable, use recorded goals and procedures, continue independent work and leave work needing missing input pending. Save useful answers with the apparatus or experiment and reuse them; ask again when something changes. Do not invent a response or report a person's action as completed before they report it.

1. **Read the current state.** Start with `lab_context`: methods, platforms, instruments and running work, with details on demand. Handle only what the task needs; follow relevant `next_steps` and use `after=cursor` for later changes.
2. **Choose the next action.** Read the relevant `describe_instrument` or `describe_platform`. Search `saved_operations` for an applicable method. Read one guide below when needed.
3. **Run.** Use `submit_experiment` for known steps, `start_experiment` for decisions between operations, or `submit_program` for an algorithm. Include the conditions the measurement relies on. Choose a `request_id` and keep the run ID; after a lost reply, repeat the identical request with that same ID. Finish a continuous experiment with `finish_experiment`.
4. **Read and continue.** Follow `experiment_updates`; request relevant results or array slices. Record the result and next action with the experiment. In a later conversation, use `find_experiments`, then `experiment_files` to find and read that record. Continue interrupted work after resolving its cause; reuse completed results and useful methods.

## Read on demand

Use `guide(topic)` or the matching file in `references/`.

| Task | Topic |
| --- | --- |
| Connect an instrument or describe a platform | `setup` |
| Apply apparatus knowledge | `priors` |
| Maintain experimental conditions | `conditions` |
| Choose, follow or continue an experiment | `experiments` |
| Compose steps and reusable methods | `steps` |
| Scan, repeat or optimize | `sweeps` |
| Read arrays and fit curves | `arrays` |
| Reduce measurements and uncertainty | `measurements` |
| Investigate a research question | `research` |
| Write a program with saved progress | `programs` |
| Export trajectories for learning | `episodes` |

Hardware timing stays on the instrument. Program and download paths belong to the computer running this connection.
