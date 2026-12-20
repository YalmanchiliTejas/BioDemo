# Teach the agent to infer a machine's structure

Give the policy an equipment description, raw channel names, units, genuine engineering documents, operating modes and training evidence. Leave `role` and `tolerance` out of the public channel inventory. Review free-text descriptions and document extracts for accidental answers. A real nameplate or wiring diagram can still provide useful evidence.

## One private key per equipment revision and process scope

Use this example as the `rubric.structure` object for GRPO and the top-level `structure` object for validation and test. The trusted worker reads it. Keep these task files and grader logs outside the policy's mounts. The [schema and scoring code](structure.py) use the key only for the assigned machine. Associate it with the correct goal and manifest when creating a dataset row.

```json
{
  "equipment_id": "SYN-CHAMBER",
  "equipment_revision": "r1",
  "tolerances": {"shelf_probe": 0.02, "wall_probe": 0.02},
  "submodels": {
    "shelf": {
      "controls": ["heater"],
      "states": [{"unit": "K", "measured_by": ["shelf_probe"]}],
      "outputs": ["shelf_probe"],
      "disturbances": []
    },
    "wall": {
      "controls": [],
      "states": [{"unit": "K", "measured_by": ["wall_probe"]}],
      "outputs": ["wall_probe"],
      "disturbances": ["ambient"]
    }
  }
}
```

The heater command acts on the shelf. Room temperature drives the wall. Both temperatures evolve and each probe observes a state. The fan selects a documented mode. Coupling through the shared heat flow does not make the heater a direct wall input.

| Group | Authoring guidance |
|---|---|
| Controls, u | Record actuator and command tags read directly by this subsystem's equations or corrections. A common input can appear in several subsystems. |
| States, x | Describe each evolving state. Use `{"unit":"K","measured_by":["probe"]}` for a direct reading or identity observation. Use `{"unit":"K","latent":"liner_temperature"}` for an unmeasured state. An algebraic model can use an empty list. |
| Outputs, y | Give each measured target one owner and one positive tolerance in that tag's units. An output can be an algebraic combination of states. |
| Disturbances, d | List recorded external drivers in `disturbances`. List IDs of genuinely unmeasured influences separately in `unknown_disturbances`. The agent declares the effects at machine level and includes the affected IDs in each modeling task. Unknown disturbances cannot supply numerical input readings. |

Use the same channel names as the historian. Keep the mode tag separate. A tag cannot be both a target and an input. Empty groups are valid when justified. Latent state IDs, unknown disturbance IDs and names of subsystems without outputs need consistent engineering vocabulary. For directly observed states and subsystems with outputs, the grader matches sensor bindings, units and ownership across renamings. This strict comparison can reject alternative valid state representations. Include only reviewed labels and keep ambiguous cases out of automatic grading.

## How learning and scoring work

1. [MachineActions](machine_actions.py) presents the evidence without labels. The agent calls `define_machine`, `define_modeling_tasks` and `propose_equations`. The assembly tool summarizes the agent's own structure from the graph, including mode-specific reads. Earlier proposals can be revised.
2. The [harness](harness.py) checks shape, roles for internal consistency, units and physics during preview. Private labels cannot be probed by trying different role assignments. For policy previews, a provisional scale of 0.5% of each proposed output's training range replaces private tolerances. Constant channels use 0.005 in the channel's units. This pilot setting affects fitting and learner selection. A trusted direct build with a reviewed plan still uses its supplied tolerances.
3. SFT puts reviewed proposals in the teacher's actions. The [recorder](../training/machine_demo.py) checks the teacher's final structure before writing demonstrations. Regenerate old traces that contained labels in inventory observations.
4. [GRPO](../rl_environment/machine_grpo.py) checks the submitted graph against the private key before giving predictive credit. A wrong group or wrong subsystem assignment earns zero. Logs identify failed groups. The remaining physical, reference and replay gates still apply. Legacy GRPO fixtures with fully annotated equipment can derive the key from their trusted reference.
5. Validation and test require explicit keys. They log per-submodel checks and overall structure accuracy. A mismatch skips sealed replay. Missing submissions count against accuracy. An accepted structure alone cannot establish correct equations or identifiable hidden states.

## Generate a local example

```sh
export PYTHONPATH=calibration/src
demo=$(mktemp -d)
python -m backend.Research.training.machine_demo "$demo"
python -m backend.Research.digital_twin_agent audit \
  --candidate "$demo/candidate.json" --structure "$demo/private/structure.json" \
  --export "$demo/split/evaluator/final_test.json" --output "$demo/audit.json"
```

Use `agent-goal.json` as the public goal. Keep `private/structure.json`, the original annotated `goal.json`, teacher plan and evaluation data with the trusted worker. The demo is synthetic. A standalone legacy audit without a structure key checks numerical replay only.
