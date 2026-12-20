# Machine design checklist for sections 4.1 to 4.3

The goal is to let the agent propose several connected modeling tasks for one equipment revision, check the proposed physics and decide where a learned component belongs. This checklist counts the 15 software capabilities below. It covers the supported offline replay path. Passing a check does not demonstrate that a trained policy can make the corresponding engineering judgment.

## 4.1 Machine and task definition

- [x] Accept an equipment revision, engineering evidence, process description and channel inventory without requiring a single target. See [MachineGoal](harness.py#L52) and the [pump example](tests/test_machine_agent.py).
- [x] Inspect the training split for missing or delayed samples, frequency, variation, units and modes. See [signal and lineage tests](tests/test_machine_data.py).
- [x] Represent controls, measured outputs, internal states, measured disturbances and explicitly unknown disturbances. Reject unavailable predictors. See [machine checks](tests/test_machine_agent.py).
- [x] Represent subsystem connections, operating modes, physical constraints and task dependencies. Require one task owner per state and output. See [scope and task checks](machine_graph.py).
- [x] Respect initialization time, recorded inputs and operating coverage. Keep the evaluator separate. See [startup and hidden state tests](tests/test_dynamics.py) and [audit tests](tests/test_machine_agent.py).

## 4.2 Engineering knowledge and equations

- [x] Retrieve executable equations and assumptions from the equipment and component catalogs. See [the pump catalog test](tests/test_machine_agent.py).
- [x] Link knowledge to source excerpts, distinguish laws, empirical terms and hypotheses, and protect structured ratings. See [machine contracts](machine.py) and [invalid proposals](tests/test_machine_agent.py).
- [x] Assemble mode-specific algebraic equations and coupled state derivatives. Check named arguments, units, connections, state coverage and cycles. See [graph compilation](machine_graph.py).
- [x] Verify signed thermal transfers, equilibrium, limits and domain restrictions for supported laws. See [heat accounting](machine_graph.py) and [the chamber test](tests/test_machine_example.py).
- [x] Check whether the training observations can locally distinguish initial states and fitted parameters. Reject deficient numerical rank. See [sensitivity tests](tests/test_dynamics.py).

## 4.3 Missing information and learning

- [x] Identify uncertain relationships and compare a nominal baseline against training measurements. Report varying inputs, unresolved disturbances and errors above tolerance. See [gap diagnosis](machine_actions.py).
- [x] Require a reason for retaining an uncertain term or specify the learned correction, features and rationale. See [assembly checks](machine_graph.py).
- [x] Allow physics-only, serial and parallel components. Support corrections to a parameter, intermediate calculation or output. See [the two architectures](tests/test_machine_agent.py).
- [x] Select bounded or unbounded corrections and a linear, additive quadratic or tanh basis. Check feature variation and fit corrections jointly. See [learner tests](tests/test_dynamics.py).
- [x] Assemble the model, preview alternatives, revise a failed design and select a prior successful preview by ID with a reason. Freeze the model, trace and evidence. See [the agent episode](tests/test_machine_agent.py).

## Interrogate results

Three independent review runs used separate copies of the changed code. Each reported failure below was reproduced before repair. The review selected behavior that a caller could actually trigger.

| Review | Reproduction before repair | Current behavior |
|---|---|---|
| Physics | Identity wrappers hid a sign error and created 80 W of excess power. A learned rate wrapper created 5 W. Duplicate heater input created 10 W. | The compiler rejects all three. The nominal balance has zero excess power. |
| ReAct | After a rejected W/K correction with unit J, preview silently fit the previous physics-only assembly. | A fresh assembly is required. Choosing an earlier numbered preview is still explicit. |
| ReAct | A control used only by the learner blocked baseline physics checks. | Draft checks report the unused symbol. Final assembly still requires a path to an output. |
| Data | A fan switched on only at the final tick counted as a tested dynamic mode. | Both validation and audit report the missing interval. The audit is blocked. |
| Data | A stateless power meter with a 50 W startup error over 14 samples scored zero. | Its RMSE is 13.363 W. Only readings used to initialize a state are excluded. |

The data reviewer excluded one direct-call mutation probe because it bypassed the verified CLI. New prepared splits also bind the sealed normal export by digest so direct audit rejects subsequent changes. The physics and ReAct reviewers dropped no findings. The numerical tests also caught a false sensitivity caused by infeasible trial parameters. Rank calculations now use feasible differences.

Run the checks from the repository root with the calibration test dependencies installed.

```sh
PYTHONPATH=calibration/src python -m pytest -q \
  backend/Research/digital_twin_agent/tests calibration/tests \
  backend/Research/rl_environment/tests/test_equation_library.py --tb=short
```

The development run passed 231 tests across these suites. The [reproducible demonstration](MACHINE.md) compared two designs on one validation run before touching the two reserved runs. The mean per-batch test RMSE with the correction disabled was 0.10677 K for the shelf and 0.06550 K for the wall. With the learned contact term, both were below 0.00001 K. The synthetic generator uses the same relationship the learner can express. These figures demonstrate recovery of a known relationship in an idealized test.

## What remains outside this result

- The policy's ability to discover a complete machine from real engineering evidence needs independent evaluation. The example decisions are scripted. The equipment inventory and excerpts come from the caller.
- The numerical engine supports catalog equations, explicit state rates and acyclic algebra. General implicit equations, spatial solvers, arbitrary code, every algorithm mentioned in the article and global proofs of identifiability are outside this implementation.
- Historical replay uses recorded controls and measured disturbances. It does not establish forecasting or real-world accuracy. Production access isolation, live source connections, deviation investigation and deployment remain separate.
- The example supplies one synthetic episode for inspecting training data. Policy fine-tuning still requires a training method, training corpus and executable optimizer. No model weights were updated.
