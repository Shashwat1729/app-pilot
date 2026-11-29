# Guide: teach a skill

1. **Register the application** (Applications page): base URL, allowed domains, and *only* the permissions it needs (`browser_read`, `browser_write`, `browser_submit`).
2. **Demonstrate** (Learn → Browser recording): a visible Chromium opens on the backend machine. Perform the task once. Alt+click any value you want captured as an output. Press **Stop**. Prefer *Guided* mode for scripted, repeatable demonstrations.
3. **Extract**: give the skill an id and name. Literals you typed that match the intent become parameters; every step cites its source events. Review the extraction report.
4. **Validate** (Skills → Run validation): runs the skill on its own demonstration and on unseen inputs, each independently verified. Only demo apps with an oracle can auto-generate unseen records; for real apps supply test inputs via the API (`extra_inputs`). Replay-only evidence needs an explicit human acceptance and is labelled WEAK.
5. **Approve & activate**, then use the **Assistant**.

Risky steps (HIGH risk or irreversible, e.g. *Delete*, *Submit payment*) ask for approval on every run and are never retried automatically.
