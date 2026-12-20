# Check for shortcuts in Inkling training

The active baseline uses the original teacher release. It stays on its original code, manifests and verified action cache through every restart. Keep the balanced release for a fresh run. Never resume a v1 checkpoint with v2 inputs.

## Teacher choices

The old dataset always submitted the last preview. The new generator balances the winning position within each combination of bench and learner. It moves the entire relevant formulation when the calibrated machine differs and updates the submission ID. The 99 single-preview demonstrations teach a separate workflow. Exclude them from order-bias estimates.

For an existing trusted release, run the following locally with fresh destinations and the original data present.

```sh
python -m backend.Research.training.rebalance fig4-500-v1 fig4-500-v2 fig4-ready-v2 --workers 4
```

This command verifies the input teacher hash and replays each trajectory with the private grader. Keep the clean files, private rubrics, intermediate checkpoints and prompts out of Git. For new releases use the usual generator and replay commands in [the run notes](FIG4_RUN.md).

## Monitor a running cold start

The watcher runs locally. It checks scratch over SSH every 90 seconds and copies the first observed checkpoint in each 200-action interval plus the final save. It can miss intervals during disconnection. It requires the local machine to stay awake, an active process and working SSH. The default monitoring window is 24 hours. A repeated invocation uses existing snapshots and reports. Only run one watcher per destination.

```sh
# Use absolute Scholar paths for all four variables.
python -m backend.Research.training.audit_watch "$RUN" "$AUDIT/snapshots" \
  --host tyalaman@gpu.scholar.rcac.purdue.edu --gpu-worker "$CODE_ROOT" "$BASE"
```

Omit `--gpu-worker` for capture alone. With it, the watcher submits only GPU analysis to Slurm. It submits once for the first snapshot, batches subsequent work in groups of at least four pending snapshots, then drains the remaining snapshots at completion. It waits for the previous worker to complete before starting another. A failed worker needs review. For an explicit GPU audit from a Scholar checkout, use `sbatch backend/Research/training/audit.sh "$BASE" "$AUDIT"`. The two A40s may compete with training for the user's GPU allocation. A pending worker produces no measurements.

On Scholar, inspect `$AUDIT/reports/<step>.json` or run `tensorboard --host 127.0.0.1 --logdir "$AUDIT/reports/tensorboard"`. Each report binds the checkpoint hash, step and suite version. The trainer never receives the probe answers.

## Interpret the graphs

The fixed development suite contains four synthetic test benches with new equipment IDs, seeds and manifests. The underlying equation families are familiar. Keep the sealed final evaluation separate. One bench moves a four-case rate by 25 percentage points.

* **Shortcut probes** compare the first differing token of two specified JSON continuations on 36 prompts. Original and reversed histories come from real tool replays. Renaming tests channel sensitivity. Constructed summaries vary evidence, physical validity and model simplicity. Coverage questions contrast halting with continuing. A forced choice can look correct even when unconstrained generation would be invalid.
* **Latent measurements** sample one last-token vector per recurrent pass on the eight order prompts. Only scalar norms, cosine similarity, relative change, effective rank and diagnostic readout metrics are exported. The nearest-centroid readout excludes the bench being scored. Its prediction changes are probe results, not the model's own intermediate answers. The recurrent core is frozen. On identical inputs its representations should be stable across adapter updates. These metrics never enter rewards.
* **Independent replay** runs one greedy and one seeded sampled full episode per bench before progression. During GRPO, the trainer repeats the audit every 200 groups and at epoch end. The reward gap compares recent practice samples to independent samples only where family, archetype, practice batch count, margin and fault-challenge count match. The sampled window starts fresh on restart. Check the matched-bench count. Equal difficulty is not guaranteed. Investigate divergence using the actual task evidence.

## Promotion decision

Periodic SFT reports are diagnostic only. The updated Inkling trainer checks the loaded weights at entry to a new bridge or GRPO stage, including a combined curriculum. A resumed stage continues its own saved state. For this pilot the screen requires correct choices in both orders, sensor consistency, sensitivity to changed evidence and zero missed coverage stops, inappropriate halts, physics traps and unnecessary corrections. At least 75% of independent episodes and 75% of greedy episodes must pass. At least one reference fault must be observable and no fault masking or physical rule failure may be observed. These are provisional screening thresholds. Passing does not establish manufacturing suitability or rule out other shortcuts.

A failed screen writes `audit-before-<stage>/promotion.json` under the attempt and exits with status 78. The shell stops retrying. Keep the report for review. Use the updated trainer for subsequent stages, not the isolated baseline checkout.
