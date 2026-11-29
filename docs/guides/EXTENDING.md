# Extending AppPilot
All extension points are small `Protocol`s wired in `backend/apppilot/api/app.py`. Core code depends only on the interfaces (layering is enforced by `tests/test_architecture.py`).

| Contribute | Implement | Where |
|---|---|---|
| Execution provider (a remote agent, another browser tool) | `ExecutionProvider`: `create_task`, `get_task`, `wait_for_completion`, `cancel_task`, `get_trace`, `get_artifacts`, plus `capabilities` | `execution/interfaces.py`. Honour `TaskRequest.on_step_event` (awaited before each step) or declare no step callbacks, so restart recovery treats irreversible steps conservatively. A provider that is a mock **must** set `capabilities.is_mock`; mock results can never verify. |
| Application adapter (ground truth + sandbox reset for validation) | `ApplicationAdapter`: `unseen_inputs`, `reset`, `ground_truth` | `learning/adapters.py`. Without one, validation needs user-supplied inputs. |
| Inference provider | `InferenceProvider.complete` | `inference/interfaces.py`. Nothing in the core pipeline requires a model. |
| Embeddings | `EmbeddingProvider.embed` | `skills/matching.py`; example `embeddings/local.py` |
| Verification strategy | extend `verification/engine.py` checks (they must read state through an independent observation channel) | |
| Demo app / benchmark task | add a router in `backend/demo_apps/` with `__oracle` endpoints and a `/demo/__reset` hook; add a case to `backend/benchmarks/` | |
| Skills | author YAML against `docs/schema/skill-spec.schema.json`, or demonstrate in the UI; share as `.skill` | |

Rules for every contribution: no result may be faked; failures are returned, not swallowed; anything that touches an irreversible action goes through the approval gate; add tests that run without credentials (live tests get `@pytest.mark.live`).
