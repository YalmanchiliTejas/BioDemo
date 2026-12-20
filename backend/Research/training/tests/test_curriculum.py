"""Network-free checks for cold replay, acceptance and the reference gate."""
import json
from types import SimpleNamespace
import sys

import pytest

from backend.Research.rl_environment.grpo import EquipmentSplit
from backend.Research.rl_environment.grpo_demo import fixture, script
from backend.Research.rl_environment.machine_grpo import MachineGrader
from backend.Research.training import train
from backend.Research.training.inputs import Dataset, Practice, TeacherEpisode
from backend.Research.training.curriculum import _teacher, choose, completed_action, rejection_sample


def episode(rubric, plan, inputs):
    teacher = script(plan)
    actions = [json.loads(teacher("")) for _ in range(10)]
    actions.insert(5, {"tool": "lobo_summary"})
    return TeacherEpisode(**inputs, rubric=rubric, source="oracle", actions=actions)


def test_teacher_replay_and_reviewed_halt(tmp_path):
    rubric, plan, inputs = fixture(tmp_path)
    good = episode(rubric, plan, inputs)
    turns = _teacher(good, 24)
    assert len(turns) == 11
    after = turns[6][0]
    assert 'training_physics_only' in after and 'worst_rmse' in after
    assert 'batch-24' not in after and 'rated_band' not in after
    halt = dict(tool="halt_with_reason", reason="Missing engineering evidence.")
    stopped = TeacherEpisode(**inputs, rubric=rubric, source="review", reviewed_halt=halt["reason"],
                             actions=good.actions[:2]+[halt])
    assert json.loads(_teacher(stopped, 24)[-1][1]) == halt
    with pytest.raises(ValueError, match="reviewed halt"):
        TeacherEpisode(**inputs, rubric=rubric, source="teacher", actions=stopped.actions)
    with pytest.raises(ValueError, match="reference_floor"):
        _teacher(episode(rubric, rubric["reference"], inputs), 24)
    path = tmp_path/"cold"
    path.write_text(good.model_dump_json()+"\n")
    with pytest.raises(ValueError, match="300"):
        Dataset(path, "cold-start", EquipmentSplit(train=["bench"]))
    path.write_text((good.model_dump_json()+"\n")*300)
    with pytest.raises(ValueError, match="Repeated"):
        Dataset(path, "cold-start", EquipmentSplit(train=["bench"]))


def test_rejection_sampling_keeps_only_legal_high_quality_trace(tmp_path):
    rubric, plan, inputs = fixture(tmp_path/"data")
    row = Practice(**inputs, rubric=rubric)
    group = [script(rubric["reference"]), script(plan), script(plan)]
    group += [lambda _: '{"tool":"halt_with_reason","reason":"missing"}']*5

    class Policy:
        eos = 1
        rollout = -1
        def generate(self, prompt, *, stochastic):
            assert stochastic
            if prompt.endswith("Remaining actions 24\nAction "):
                self.rollout += 1
            return group[self.rollout](prompt), ([2], [3, self.eos])

    args = SimpleNamespace(output=tmp_path, bridge_rollouts=8, max_steps=24, bridge_min_reward=.5)
    policy = Policy()
    recorded = rejection_sample(policy, SimpleNamespace(rows=lambda: [row], count=1), args, "cold")
    assert policy.rollout == 7
    assert recorded.metrics["episodes"] == 1 and recorded.metrics["sampled"] == 8
    assert recorded.metrics["first_sample_pass_rate"] == 0
    grades = json.loads((tmp_path/"bridge-grades.jsonl").read_text())
    assert grades["selected"] == 1
    assert grades["rollouts"][3]["failures"] == ["halt_with_reason"]
    rows = list(recorded.rows())
    assert len(rows) == 10 and json.loads(rows[-1].completion)["tool"] == "submit"
    assert all("rated_band" not in r.prompt and "batch-24" not in r.prompt for r in rows)
    assert not any("reward" in json.loads(r.completion) for r in rows)


def test_never_promote_best_of_bad_group(tmp_path):
    rubric, _, inputs = fixture(tmp_path)
    grader = MachineGrader(rubric, **inputs)
    group = grader.run_group([script(rubric["reference"]), lambda _: '{"tool":"stop"}'], revision="test")
    assert group["dropped"] == "all_failed" and not group["advantages"]
    assert choose(group,.001) is None
    group["rollouts"][0].update(failures=[], reward=1.,quality=group["floor"]+group["margin"])
    assert choose(group,.5) is None
    group["rollouts"][0].update(quality=1., reward=.49)
    assert choose(group,.5) is None


def test_curriculum_plan(monkeypatch, capsys):
    argv = ["train","--method","curriculum","--cold-data","teachers","--grpo-data","practice"]
    for extra, expected in [([], ["cold-start", "grpo"]),
                            (["--bridge-data","rejection"], ["cold-start", "bridge", "grpo"])]:
        monkeypatch.setattr(sys,"argv",argv+extra)
        train.main()
        assert [i["stage"] for i in json.loads(capsys.readouterr().out)["stages"]] == expected
    for extra in (["--cold-epochs","3"], ["--bridge-rollouts","7"], ["--bridge-rollouts","17"]):
        monkeypatch.setattr(sys,"argv",argv+extra)
        with pytest.raises(SystemExit):
            train.main()


def test_empty_bridge_and_missing_stop(tmp_path):
    action = '{"tool":"inspect_equipment"}'
    assert completed_action(action, [2,3], 1) == ""
    assert completed_action(action+"\n"+action,[2,1],1) == ""
    assert completed_action(action+"\n",[2,1],1) == action
    rubric, _, inputs = fixture(tmp_path/"data")
    practice = Practice(**inputs, rubric=rubric)
    policy = SimpleNamespace(eos=1, generate=lambda *a, **kw: (
        '{"tool":"halt_with_reason","reason":"insufficient"}', ([2], [3,1])))
    args = SimpleNamespace(output=tmp_path, bridge_rollouts=16, max_steps=24, bridge_min_reward=.5)
    result = rejection_sample(policy, SimpleNamespace(rows=lambda: [practice], count=1), args, "cold")
    assert result.count == 0 and list(result.rows()) == []
    assert result.metrics["skipped_tasks"] == 1 and result.metrics["sampled"] == 16


def test_replay_does_not_fit_lobo_on_omitted_batch(tmp_path, monkeypatch):
    from backend.Research.digital_twin_agent import machine_actions
    rubric, plan, inputs = fixture(tmp_path)
    original = machine_actions.fit_machine
    calls = []
    def watched(plan, program, runs, scales):
        calls.append({r.batch_id for r in runs})
        return original(plan, program, runs, scales)
    monkeypatch.setattr(machine_actions, "fit_machine", watched)
    _teacher(episode(rubric, plan, inputs), 24)
    training = set(MachineGrader(rubric, **inputs).public.task.train)
    folds = [ids for ids in calls if len(ids) == len(training)-1]
    assert len(folds) == len(training)
    assert {frozenset(ids) for ids in folds} == {frozenset(training-{batch}) for batch in training}
