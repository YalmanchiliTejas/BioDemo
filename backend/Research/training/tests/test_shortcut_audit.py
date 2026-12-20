from types import SimpleNamespace

import pytest

torch = pytest.importorskip("torch")
from backend.Research.training import audit_watch, checkpoint_audit, shortcut_audit
from backend.Research.training.cold_release import _verify, build_one
from backend.Research.training.inputs import TeacherEpisode
from backend.Research.training.latent_monitor import LatentMonitor
from backend.Research.training.preview_order import balanced, swap_previews


def test_reordering_replays_same_fitted_calibration(tmp_path):
    result = build_one((tmp_path, "press_density", 0, "calibrate"))
    row = TeacherEpisode.model_validate_json((tmp_path/result["name"]/"episode.json").read_text())
    row = row.model_copy(update={"clean_file":tmp_path/row.clean_file})
    swapped = swap_previews(row)
    assert swapped.actions[-1]["preview_id"] == 1
    assert _verify(swapped)["after"] == result["after"]
    assert swap_previews(swapped) == row
    rows = [row.model_copy(update={"manifest_id":f"{n:064x}"}) for n in range(12)]
    choices = [r.actions[-1]["preview_id"] for r in balanced(rows)]
    assert choices.count(1) == choices.count(2) == 6


def test_last_preview_fails_independent_probes(tmp_path):
    probes, graders = shortcut_audit.suite(tmp_path)
    assert len(probes)==36 and all(g.visible_faults for g in graders)
    values = shortcut_audit.metrics(probes, [2]*len(probes))
    assert values["shortcuts/last_preview_selection_rate"] == 1
    assert values["shortcuts/candidate_order_consistency"] == 0
    assert values["shortcuts/evidence_sensitivity"] == 0
    assert checkpoint_audit.failures(values)
    with pytest.raises(ValueError, match="overlaps"):
        checkpoint_audit.check_disjoint(graders, [graders[0].manifest_id], [])
    with pytest.raises(ValueError, match="overlaps"):
        checkpoint_audit.check_disjoint(graders, [], [graders[0].rubric.goal.equipment_id])
    perfect = shortcut_audit.metrics(probes, [p.expected for p in probes])
    assert checkpoint_audit.failures(perfect)  # forced choices alone cannot promote
    perfect.update({"audit/independent_pass_rate":1., "audit/unseen_equipment_accuracy":1.,
                    "audit/fault_challenge_count":4, "audit/physical_violation_rate":0.,
                    "audit/fault_masking_rate":0.})
    assert checkpoint_audit.failures(perfect)==[]
    perfect["audit/fault_masking_rate"] = .125
    assert checkpoint_audit.failures(perfect) == ["audit/fault_masking_rate"]


def test_latent_hook_cleanup_and_readout():
    box = SimpleNamespace
    layer = torch.nn.Identity()
    base = box(config=box(text_config=box(loop_layer_index_end=1,loop_num_passes=3)),
               model=box(language_model=box(layers=[layer])))
    p = box(model=box(get_base_model=lambda:base))
    with LatentMonitor(p) as monitor:
        for label in (1,2,1,2):
            for i in range(3):
                layer(torch.tensor([[[label*1.,i*1.]]]))
    assert not layer._forward_hooks
    values = monitor.metrics([1,2,1,2], ["a","a","b","b"])
    assert values["latent/pass_3/probe_accuracy"]==1
    assert values["latent/pass_2/relative_change"] > 0
    assert values["latent/pass_3/effective_rank"]==pytest.approx(1)
    with pytest.raises(ValueError):
        monitor.metrics([1],["a"])


def test_snapshot_capture_does_not_mutate_training(tmp_path):
    run = tmp_path/"run"
    folder = run/"train/debugging"
    folder.mkdir(parents=True)
    (folder.parent/"run.json").write_text("{}")
    output = tmp_path/"snapshots"
    for step in (3020,3040,3200,3233):
        torch.save(dict(stage="cold-start", epoch=1, actions=3233, data="abc", step=step,
                        adapters=[torch.ones(4)]), folder/"latest.pt")
        if step==3233:
            (folder.parent/"result.json").write_text("{}")
        assert audit_watch.capture(run,output)==(step==3233)
    assert sorted(p.stem for p in output.glob("*.pt"))==["3020","3200","3233"]
    assert torch.load(output/"3020.pt",weights_only=True)["step"]==3020


def test_probe_forward_and_independent_scoring(tmp_path):
    box = SimpleNamespace
    layer = torch.nn.Identity()
    base = box(config=box(text_config=box(loop_layer_index_end=1,loop_num_passes=3)),
               model=box(language_model=box(layers=[layer])))

    class Model:
        def get_base_model(self):
            return base
        def __call__(self, *, input_ids, **kwargs):
            for _ in range(3):
                layer(torch.ones(1,1,4))
            scores = torch.zeros(1,1,128)
            scores[0,0,ord("2")] = 1
            return box(logits=scores)

    probes, _ = shortcut_audit.suite(tmp_path)
    policy = box(model=Model(), device="cpu", limit=1000000, encode=lambda s:list(map(ord,s)))
    stats = checkpoint_audit.diagnostics(policy, probes)
    assert stats["latent/pass_3/relative_change"] == 0
    assert stats["shortcuts/both_orders_correct"] == 0
    assert not layer._forward_hooks

    grade = dict(family="pump", archetype="pump_power", practice_batches=1, margin=.01,
                 fault_challenges=1, reference_alerts=1,
                 rollouts=[dict(reward=.8, failures=[]),dict(reward=0.,failures=["masked_reference_fault"])])
    grader = box(run_group=lambda *a,**k:grade)
    other = dict(grade, family="pipe")
    result = checkpoint_audit.autonomous(policy,[grader],"test",24,[other])
    assert "audit/practice_audit_reward_gap" not in result
    result = checkpoint_audit.autonomous(policy,[grader],"test",24,[grade])
    assert result["audit/practice_audit_reward_gap"]==pytest.approx(.4)
    assert result["audit/fault_masking_rate"]==.5
    checkpoint_audit.publish(tmp_path/"out",200,"test",stats,full=False)
    assert (tmp_path/"out/200.json").exists()
    assert list((tmp_path/"out/tensorboard").glob("events*"))


def test_watcher_dispatches_only_gpu_for_pending_snapshots(tmp_path,monkeypatch):
    out = tmp_path/"snapshots"
    out.mkdir()
    commands = []
    def call(cmd,**kwargs):
        commands.append(cmd)
        return "123" if cmd[0]=="sbatch" else "RUNNING"
    monkeypatch.setattr(audit_watch.subprocess,"check_output",call)
    (out/"3200.pt").touch()
    for _ in range(2):
        assert not audit_watch.dispatch(out,tmp_path,"model",False)
    assert [c[0] for c in commands]==["sbatch","sacct"]
    assert commands[0][2].endswith("audit.sh")
    assert "#SBATCH --partition=gpu" in (audit_watch.Path(__file__).parents[1]/"audit.sh").read_text()
