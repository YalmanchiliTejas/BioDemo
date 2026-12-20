# Equipment thermal calibration

This package trains and replays the shelf temperature of a lyophilizer during empty-chamber or inert-load runs. One model represents one equipment ID and run kind. It uses measured heat-transfer-fluid inlet and ambient temperatures plus the initial measured shelf temperature. Record these three channels with a verified batch ID and a shared time grid.

## Install and run

Run from the repository root with Python 3.11 or later.

```sh
python3 -m venv .cache/calibration-venv
.cache/calibration-venv/bin/python -m pip install -e 'calibration[test]'
example_dir=$(mktemp -d)
.cache/calibration-venv/bin/python calibration/tests/synthetic.py "$example_dir"
.cache/calibration-venv/bin/sievance-calibrate fit --train "$example_dir/train.json" --selection "$example_dir/selection.json" \
  --model "$example_dir/model.json" --report "$example_dir/fit.json"
.cache/calibration-venv/bin/sievance-calibrate validate --model "$example_dir/model.json" --test "$example_dir/unseen.json" \
  --report "$example_dir/validation.json"
.cache/calibration-venv/bin/sievance-calibrate replay --model "$example_dir/model.json" --input "$example_dir/replay-input.json" \
  --output "$example_dir/replay.json"
```

The fixture represents synthetic equipment. Use separate fitting, selection, and validation cohorts for actual equipment. Keep all timestamps from a batch together. The package checks for repeated batch IDs, exact copies of the same measurements, and reused source cells across cohorts when their source references are supplied.

## Prepare equipment data

In **Simulation datasets**, map the three source channels to temperature and export the normalized dataset. Use the channel keys from the export's `mappings` array. Prepare each cohort with its own set of complete historian or verified batch-record IDs.

```sh
sievance-calibrate prepare --dataset simulation-dataset.json --equipment-id LYO-01 \
  --run-kind empty_chamber --shelf-channel 'column:Shelf temperature' \
  --fluid-channel 'column:Fluid inlet temperature' --ambient-channel 'column:Room temperature' \
  --batch ENG-100 --batch ENG-101 --batch ENG-102 --output train.json
```

Repeat with different batch IDs for `selection.json` and `unseen.json`. The adapter preserves the source-export fingerprint and original file hashes, lines, and columns. It reports missing or unmatched temperature samples. The native `sievance.shelf_thermal_batches.v1` JSON also accepts already aligned traces with elapsed seconds and temperatures in kelvin. The synthetic fixture shows the full structure.

## Compare, diagnose, and validate

- The physics model uses a single shelf temperature state. Heat exchange with the fluid and room is proportional to the corresponding temperature differences. SciPy integrates the equation and estimates the two non-negative coupling rates by bounded nonlinear least squares on full trajectories. The rates are effective equipment parameters in inverse minutes. [SciPy integration](https://docs.scipy.org/doc/scipy/reference/generated/scipy.integrate.solve_ivp.html) · [SciPy least squares](https://docs.scipy.org/doc/scipy/reference/generated/scipy.optimize.least_squares.html)
- The ML-only candidate learns the shelf-temperature rate. The hybrid learns the rate left over after subtracting the physics estimate. Both use Gaussian process regression on training-only temperature differences. Fitting uses differences across measured intervals, which can amplify temperature noise. Candidate scores come from full-batch replays using the measured initial shelf temperature and recorded fluid and ambient traces. [GaussianProcessRegressor](https://scikit-learn.org/stable/modules/generated/sklearn.gaussian_process.GaussianProcessRegressor.html)
- Selection uses mean per-batch RMSE. Candidates within `--practical-gain-k` of the lowest selection error are considered practically tied, with preference in order for physics, ML, then hybrid. The default tolerance is 0.1 K. Choose the tolerance for your decision before inspecting the held-out results. Validation reports all three candidates while preserving the preselected model.
- The fit report contains parameter sensitivity, effective rank, boundary flags, and information gaps. With at least three informative training batches and interior estimates, it also reports parameter variation and jackknife standard errors from leaving out each training batch. Validation reports per-batch RMSE, bias, worst error, and how many replay points fall outside the training feature ranges. These diagnostics describe the data and model fit. A prediction interval for shelf temperature is a separate deliverable.

## Study how much history is needed

```sh
sievance-calibrate study --train train.json --selection selection.json --evaluation unseen.json \
  --sizes 1 2 3 --repeats 3 --target-rmse-k 0.5 --report study.json
```

The study fits nested random subsets of complete training batches and uses fixed selection and independent evaluation cohorts. It reports each trial, the error range, and the smallest tested size at which every trial met the supplied threshold in every evaluation batch. Use separate future batches for final confirmation if you use the study to change the training procedure. For the real-data pilot, record the number of qualifying batches, available timestamps, time spent resolving channel and alignment gaps, and worst unseen-batch error.

## Connect an inference endpoint

The [replay function](src/sievance_calibration/engine.py) accepts a validated `FrozenModel` and `ReplayInput` and returns a typed `ReplayResult` carrying the model fingerprint. The payload contains the initial shelf temperature and time series of measured inputs; later shelf observations belong to the validation path. Load and verify a named artifact once per request, then call `replay`. The core package performs no network calls and shares neither fitting state nor a mutable model cache with replay.
