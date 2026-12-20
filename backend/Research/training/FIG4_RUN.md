# Figure 4 cold-start run 506759

The goal is to teach Inkling 2 Mini Base to choose and use the 17 machine tools. This is one supervised epoch. There is no bridge, GRPO, evaluation or deployment in this job. See [the decision log](fig4-decisions.tsv) and the runtime files below for evidence.

## Retry history

Slurm job 506649 failed with exit code 1 after 3 minutes 26 seconds. Transformers finished reading the weights and then attempted to resolve version 7 of `kernels-community/mamba-ssm` offline. The process stopped before its first update or checkpoint. The original log remains in `fig4-job-v1/job-506649.log`.

Job 506688 starts from the same base snapshot and verified actions. The Scholar launcher sets `USE_HUB_KERNELS=NO` before importing Transformers and the Inkling loader passes `use_kernels=False`. The PyTorch fallback can be slower. The loader also processes causal attention in 256-query blocks to limit memory while keeping each query's visible keys.

On Scholar, the full and sliding attention implementations matched the reference outputs and input gradients on small CPU examples. A reduced 24-layer Inkling checkpoint loaded offline in BF16 and completed one CPU LoRA update with the device map redirected to CPU. These checks do not establish full-size GPU throughput or memory usage.

Job 506688 loaded the weights and failed on GPU 0 during the first forward pass. The expert layer requested 54 MiB with 19.81 MiB free. No update or checkpoint was recorded. The 135G Slurm memory allocation covers host RAM. Each A40 has a separate VRAM budget. See `fig4-job-v2/job-506688.log`.

Job 506690 keeps the same data and resources. It removes the embedding gradient hook installed by Transformers checkpointing so frozen layers can release their intermediate results. Non-reentrant checkpointing remains enabled for the two trainable blocks. On a small CPU Inkling model, the change preserved the logits and all eight adapter gradients. Each completed SFT step logs sequence length and per-device peak PyTorch allocations in GiB. These peaks exclude CUDA context and unused allocator reservations.

Job 506690 reached action 2,846 in four hours. Slurm ended the allocation at the time limit. The last atomic save was step 2,800. Job 506759 uses `RESUME_FROM=$SCRATCH/sievance/training/runs/506690/train/debugging/latest.pt`. The original checkpoint and run metadata remain unchanged. A Scholar CPU preflight verified the action hash, adapter state and optimizer step counters. The first action to train is 2,801. The 46 actions after the last save repeat.

The recovery submission uses the same model, dataset and hyperparameters. Slurm reports requeue enabled. The job requests a warning four minutes before timeout and the supervisor requests requeue after checkpointing. Three consecutive attempts without a new save stop the supervisor. See [recovery behavior](README.md#recover-interrupted-training).

## Data

The synthetic training release contains 500 model submissions that beat the private reference and passed the equipment, error and physics checks, plus 15 scripted stops for insufficient range. It has 9,136 supervised actions and 17 distinct tool sequences. The final replay checked each completion against the public state. The two tablet press pilot records with unresolved evidence are excluded. A script checked the demonstrations. They have no human sign-off or real manufacturing validation. Equipment revisions from a simulated family are related examples.

| Family | Successful submissions |
|---|---:|
| Pump | 90 |
| Compaction | 60 |
| Dryer | 60 |
| Heat | 60 |
| Pipe | 60 |
| Valve | 60 |
| Compressor | 60 |
| Empty freeze dryer | 50 |

The 500 builds include 73 constant calibrations, 275 bounded direct fits and 152 indirect corrections. Of those indirect fits, 76 selected Bayesian ridge and 76 selected a Gaussian process. The classifier can still learn shortcuts. For example, 401 demonstrations choose the second preview and 99 choose the first. Check this bias on unseen equipment before any promotion. All 500 used calculate and residual analysis, 249 used identify_gaps, 332 used leave-one-batch-out diagnostics.

## Parameters submitted

| Setting | Value |
|---|---|
| Base | thinkingmachines/Inkling-2-Mini-Base at b733a3f3232b24bf3f8015d80ca16705d972d40a |
| Resources | Scholar gpu partition, two A40s, 10 CPUs, 135 GB host memory, four-hour limit |
| Environment | Anaconda rl, Python 3.11, scratch package directory inkling-py311, Torch 2.14.1, Transformers 5.27.1, PEFT 0.22.0 |
| Adaptation | LoRA rank 8, alpha 16, dropout 0, last two text attention blocks, query and value projections |
| Objective | Mean negative log probability of completion tokens including newline and EOS |
| Optimizer | AdamW, learning rate 0.0001, weight decay 0, gradient norm limit 1, one update per action |
| Limits | 24 tool actions, 32,768 context tokens, 4,096 generation tokens, seed 42 |
| Observed input lengths | 44,213,951 combined tokens, maximum 12,198 per row, 3,072 rows over 6,000 |
| Dtype | Native loader expands expert weights into BF16 with selected FP32 modules |
| Artifacts | Adapter and receipt after one epoch. Training state after step 1, every 20 updates, on a pause request and at epoch end |

At 5.01 seconds per action in job 506690, the 6,336 remaining updates would take about 8 hours 49 minutes of training. Allow additional time for model loading, checkpointing, queue waits and differences in sequence length.

## Inspect progress on Scholar

All paths are under `$SCRATCH/sievance/training`. Use `fig4-500-v1/report.json` for coverage, `fig4-ready-v1/verified.json` for the replay receipt and `fig4-job-v4/job-506759.log` for Slurm output once allocated. Only a final receipt and result establish successful completion.

```sh
cd "$SCRATCH/sievance/training"
squeue -j 506759
sacct -j 506649,506688,506690,506759 --format=JobID,State,ExitCode,Elapsed,ReqMem,MaxRSS
tail -n 20 fig4-job-v4/job-506759.log
tail -n 5 runs/506759/train/debugging/metrics.jsonl
module load anaconda
conda activate rl
tensorboard --host 127.0.0.1 --port 6006 --logdir runs/506759/attempts
```

Use the SSH forwarding command in [the training guide](README.md). Look for loss, gradient norm, target lengths, throughput and time remaining. Reward plots begin with bridge and GRPO jobs. The Slurm notification request is BEGIN,REQUEUE,END,FAIL to the submitting account.

## Rebuild in fresh directories

```sh
pkg=backend.Research.training
python -m "$pkg.cold_release" work --stop 34 --workers 6
python -m "$pkg.cold_release" work --chamber --stop 50 --workers 3
python -m "$pkg.cold_release" work --release release --workers 6
python -m "$pkg.prepare_teachers" release ready --workers 6
```

Use the cache only with its original trusted release. Restrict both directories to the training worker. Rerun verification after any change. Hash checks detect data changes and do not authenticate the publisher.

## Preview-order audit

The v1 demonstrations submitted the last preview in all 500 builds. In a separate v2 release the 401 two-preview builds choose the first design 201 times and the second 200 times. All selected designs and manifests matched v1 after mapping IDs. The 99 single-preview builds and 15 stops remain. The verified v2 action SHA-256 is `9ded45f49dcaeaf669258d7882ef63784bc99b620a8f39f73e3b917dc13f9e26`. Both versions remain on scratch. Job 506759 continues using v1.

[Monitoring and promotion checks](AUDITS.md) use `$SCRATCH/sievance/training/audits/506759` for snapshots and reports. The first captured step was 3,020. Use `fig4-job-audit-v1` as the GPU worker checkout. Snapshot monitoring runs locally. The first GPU audit submission is 506767.
