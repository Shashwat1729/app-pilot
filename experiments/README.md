# Experiments

Each folder holds raw output and a short results file with its limits. The Moss live scripts are in [`../scripts/`](../scripts/README.md); the other folders keep their scripts beside the results.

| Folder | Question | Read |
|---|---|---|
| [routing/](routing/) | Can Moss Inference pick the right saved skill, and refuse when none fits? | [Results](routing/RESULTS.md) · [Protocol](routing/PROTOCOL.md) |
| [moss/](moss/) | How does the Moss Tasks API behave, including limits and cancel? What happened in the first live runs? | [Tasks results](moss/TASKS_RESULTS.md) · [Run facts](moss/RUN_FACTS.md) · [logs](moss/logs/) |
| [comparison/](comparison/) | A generic agent loop against a taught skill on six CRM tickets | [Results](comparison/RESULTS.md) · [Protocol](comparison/PROTOCOL.md) |
| [documents/](documents/) | Receipt photos into an expense form | [Results](documents/RESULTS.md) |

All of these are small, and most use data written for this project. Read the limits in each results file before quoting a number.
