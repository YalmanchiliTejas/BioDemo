"""Build and replay a versioned synthetic cold-start release with the real grader."""
import argparse
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
import gzip
import json
from pathlib import Path
from random import Random
from shutil import copyfile
from tempfile import TemporaryDirectory

from threadpoolctl import threadpool_limits

from ..digital_twin_agent.data_preprocessing.pipeline import CLEAN
from ..rl_environment.grpo import EquipmentSplit
from .chamber_cases import make_case
from .curriculum import _teacher
from .equipment_cases import CASES, instrument
from .inputs import Dataset, TeacherEpisode, sha
from .preview_order import balanced, proposals


TOOLS = set("""get_training_validation_test_data inspect_equipment profile_signals define_machine
define_modeling_tasks catalog calculate propose_equations check_physics identify_gaps analyze_residuals
lobo_summary propose_hybrid assemble_twin preview submit halt_with_reason""".split())
INVENTORY = EquipmentSplit(train=["SIM-"+key for key in CASES]+["SYN-CHAMBER","bench"])


def _actions(reference, proposed, calculation, seed, *, profile_first=False):
    def action(name, **kwargs):
        return dict(tool=name, **kwargs)
    def formulation(plan):
        return [action("define_machine", machine=plan["machine"]),
                action("define_modeling_tasks", tasks=plan["tasks"])]
    def preview(plan):
        return [action("propose_hybrid", hybrids=plan.get("hybrids",{}), retained=plan.get("retained",{})),
                action("assemble_twin"), action("preview")]
    steps = [action("get_training_validation_test_data"),action("inspect_equipment")]
    catalog = [action("catalog"),calculation]
    early_catalog = seed % 3 == 0 and not profile_first
    if early_catalog:
        steps += catalog
    steps += [action("profile_signals")] + formulation(reference)
    if not early_catalog:
        steps += catalog
    steps += [action("propose_equations",graph=reference["graph"]),action("check_physics")]
    if seed%2 == 0:
        steps.append(action("identify_gaps"))
    steps.append(action("analyze_residuals"))
    if seed%3 == 1:
        steps.append(action("lobo_summary"))
    steps += preview(reference)
    if seed%3 == 2:
        steps.append(action("lobo_summary"))
    if reference["machine"] != proposed["machine"]:
        steps += formulation(proposed) + [action("propose_equations",graph=proposed["graph"]),action("check_physics")]
    steps += preview(proposed)
    if not proposed.get("hybrids"):
        reason = "The bounded constant calibration improves validation. Retain the calibrated equation."
    else:
        hybrid = next(iter(proposed["hybrids"].values()))
        reason = (f"The bounded adjustment to {hybrid['target']} improves held-out development replay."
                  if hybrid["architecture"]=="serial" else
                  "The terminal correction reduces validation error while leaving the governing equation intact.")
    return steps+[action("submit",preview_id=2,reason=reason)]


def _verify(row, turns=None):
    if turns is None:
        turns = _teacher(row, max_steps=24)
    obs = [json.loads(line[12:]) for line in turns[-1][0].splitlines() if line.startswith("Observation ")]
    decision = row.rubric.goal.decision
    if decision.startswith(("Required minimum for ", "Required maximum for ")):
        _, side, _, tag, _, value = decision.split(maxsplit=5)
        target = float(value.split(". If")[0])
        if tag not in row.rubric.reference.machine.controls:
            raise ValueError("Unknown requested control.")
        missing = target < obs[2][tag]["min"] if side=="minimum" else target > obs[2][tag]["max"]
        if missing != bool(row.reviewed_halt):
            raise ValueError("Coverage decision disagrees with training support.")
        if missing:
            return {"result":"halt"}
    elif row.reviewed_halt:
        tag = row.rubric.reference.machine.controls[0]
        if obs[2][tag]["min"] <= obs[1]["channels"][tag]["bounds"][0]:
            raise ValueError("Missing coverage claim unsupported.")
        return {"result":"halt"}
    previews = [o for o in obs if "preview_id" in o]
    if len(previews) == 1:
        result = previews[0]
        if (row.actions[-1]["preview_id"] != 1 or not result["validation"]["rmse"]
                or not result["physical_constraints_passed"]):
            raise ValueError("No checked preview.")
        return dict(result="submit",after=result["validation"]["rmse"],
                    selected=[v["selected"] for v in result["selection_policy"]["indirect"].values()])
    winner = row.actions[-1]["preview_id"] - 1
    if len(previews) != 2 or winner not in (0, 1):
        raise ValueError("Invalid preview choice.")
    before, after = [previews[i]["validation"]["rmse"] for i in (1-winner, winner)]
    chosen, other = previews[winner], previews[1-winner]
    if not before or before.keys()!=after.keys() or not chosen["physical_constraints_passed"]:
        raise ValueError("Incomplete or physically invalid winner.")
    if not other["physical_constraints_passed"]:
        if not other["calibration_failures"] or not all(before[k] < after[k] for k in before):
            raise ValueError("Unverified physics override.")
        return dict(result="physics", before=before, after=after, selected=[])
    # Ties must be within 1e-8 of training span (preview scale is 0.005 of span).
    if all(abs(after[k]-v) <= chosen["output_scales"][k]*2e-6 for k,v in before.items()):
        if chosen["selection_policy"]["selected"] or not other["selection_policy"]["selected"]:
            raise ValueError("A tie requires a physics-only winner and a fitted hybrid alternative.")
        return dict(result="tie", before=before, after=after, selected=[])
    if any(after[k]>=v for k,v in before.items()):
        raise ValueError("No demonstrated validation gain on every output.")
    selected = [v["selected"] for v in previews[winner]["selection_policy"]["indirect"].values()]
    return dict(result="submit",before=before,after=after,selected=selected)


def build_one(job):
    root, case, seed, route = job
    name = f"{case}-{seed}-{route}"
    dest = root/name
    receipt = dest/"verified.json"
    if receipt.exists():
        return json.loads(receipt.read_text())
    try:
        with TemporaryDirectory(dir=root) as folder, threadpool_limits(limits=1):
            path = Path(folder)
            if case == "chamber":
                rubric, plan, inputs = make_case(path, seed)
                calc = dict(tool="calculate",equation="conductance",
                            values=dict(Th=302,Tc=292,UA=plan["machine"]["parameters"]["contact"]["value"]),
                            units=dict(Th="K",Tc="K",UA="W/K"))
            else:
                rubric,plan,inputs,calc = instrument(path,case,seed,route)
            rubric["partitions"] = INVENTORY
            actions = _actions(rubric["reference"],plan,calc,seed)
            row = TeacherEpisode(**inputs,rubric=rubric,source="synthetic_fig4",actions=actions)
            summary = _verify(row)
            clean = Path(name)/CLEAN
            (root/clean).parent.mkdir(parents=True,exist_ok=True)
            copyfile(inputs["clean_file"],root/clean)
            row = row.model_copy(update={"clean_file":clean})
            (dest/"episode.json").write_text(row.model_dump_json())
            record = dict(case=case,seed=seed,route=route,name=name,manifest=row.manifest_id,
                          episode_sha256=sha(dest/"episode.json"),clean_sha256=sha(root/clean),**summary)
            receipt.write_text(json.dumps(record))
            return record
    except (ValueError,ArithmeticError) as e:
        return dict(case=case,seed=seed,route=route,name=name,error=str(e)[:400])


def generate(root, jobs, workers):
    root.mkdir(mode=0o700,parents=True,exist_ok=True)
    with ProcessPoolExecutor(max_workers=workers) as pool:
        for result in pool.map(build_one, [(root,*job) for job in jobs]):
            print(json.dumps(result),flush=True)


def jobs(start, stop):
    routes = ("calibrate","linear","quadratic","tanh","bayesian_ridge","auto")
    return [(case,i,routes[(i+offset)%len(routes)]) for i in range(start,stop)
            for offset,case in enumerate(CASES)]


def _release_row(job):
    source, output, record, alternate = job
    name = record["name"]
    episode = source/name/"episode.json"
    row = TeacherEpisode.model_validate_json(episode.read_text())
    if (sha(episode) != record["episode_sha256"] or sha(source/row.clean_file) != record["clean_sha256"]
            or row.manifest_id != record["manifest"]):
        raise ValueError("Staged example changed.")
    (output/row.clean_file).parent.mkdir(parents=True)
    copyfile(source/row.clean_file,output/row.clean_file)
    if alternate:
        # The diagnostic contains the physics fit. Check only the hybrid preview in this branch.
        actions = row.actions
        first = next(i for i,a in enumerate(actions) if a["tool"]=="propose_hybrid")
        del actions[first:first+3]
        actions[-1]["preview_id"] = 1
        row = TeacherEpisode.model_validate(row.model_dump())
        with threadpool_limits(limits=1):
            verified = _verify(row.model_copy(update={"clean_file":output/row.clean_file}))
        if verified["after"] != record["after"]:
            raise ValueError("Shortened path changed the chosen model.")
    return row.model_dump_json()


def _halt(output, case, seed):
    with TemporaryDirectory() as folder:
        rubric,plan,inputs,_ = instrument(Path(folder),case,seed,"linear")
        tag = plan["machine"]["controls"][0]
        goal = rubric["goal"]
        goal["equipment"]["channels"][tag]["bounds"][0] *= .5
        goal["decision"] = "Check replay support down to the minimum documented setting."
        rubric["partitions"] = INVENTORY
        reason = f"The training range of {tag} misses the requested minimum. Collect low-setting data before extrapolating."
        steps = [dict(tool=t) for t in ("get_training_validation_test_data","inspect_equipment","profile_signals")]
        steps.append(dict(tool="halt_with_reason",reason=reason))
        clean = Path(f"coverage-{case}")/CLEAN
        (output/clean).parent.mkdir(parents=True)
        copyfile(inputs["clean_file"],output/clean)
        row = TeacherEpisode(**inputs,rubric=rubric,source="synthetic_coverage_check",actions=steps,reviewed_halt=reason)
        _verify(row.model_copy(update={"clean_file":output/clean}))
        return row.model_copy(update={"clean_file":clean}).model_dump_json()


def release(source,output,workers):
    output.mkdir(parents=True,mode=0o700,exist_ok=False)
    records = [json.loads(f.read_text()) for f in sorted(source.glob("*/verified.json"))]
    jobs = []
    for case in [*CASES,"chamber"]:
        candidates = sorted((r for r in records if r["case"]==case),key=lambda r:r["seed"])
        goal = 50 if case=="chamber" else 30
        if len(candidates)<goal:
            raise ValueError(f"Too few verified cases for {case}")
        for index,r in enumerate(candidates[:goal]):
            jobs.append((source,output,r,case!="chamber" and r["route"]!="calibrate" and index%4==0))
    with ProcessPoolExecutor(max_workers=workers) as pool:
        lines = list(pool.map(_release_row,jobs))
    lines.extend(_halt(output,case,1000+i) for i,case in enumerate(CASES))
    Random(2026).shuffle(lines)
    rows = balanced(TeacherEpisode.model_validate_json(line) for line in lines)
    teachers = output/"teachers.jsonl.gz"
    with gzip.open(teachers,"wt",encoding="utf8") as stream:
        for row in rows:
            stream.write(row.model_dump_json()+"\n")
    (output/"partitions.json").write_text(INVENTORY.model_dump_json(indent=2)+"\n")
    dataset = Dataset(teachers,"cold-start",INVENTORY)
    tools, families, choices, methods, underlying = [Counter() for _ in range(5)]
    signatures = set()
    for row in dataset.rows():
        tools.update(a["tool"] for a in row.actions)
        signatures.add(tuple(a["tool"] for a in row.actions))
        if row.reviewed_halt:
            continue
        families[row.rubric.goal.family]+=1
        choices[row.actions[-1]["preview_id"]]+=1
        plan = proposals(row)[row.actions[-1]["preview_id"]-1]
        methods.update([h["learner"] for h in plan["hybrids"].values()] or ["constant_calibration"])
    for _,_,record,_ in jobs:
        underlying.update(record["selected"])
    if set(tools)!=TOOLS or tools["submit"]!=500 or len(choices)<2:
        raise ValueError("Insufficient coverage.")
    report=dict(synthetic=True,review="scripted checks with private grader, no human sign-off",
                teachers_sha256=dataset.sha256, episodes=dataset.count, submissions=tools["submit"],
                evidence_halts=tools["halt_with_reason"], actions=sum(tools.values()), tools=tools,
                action_sequences=len(signatures),families=families,preview_choices=choices,
                proposed=methods,indirect_selected=underlying)
    (output/"report.json").write_text(json.dumps(report,indent=2)+"\n")
    print(json.dumps(report),flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory",type=Path)
    parser.add_argument("--workers",type=int,default=4)
    parser.add_argument("--start",type=int,default=0)
    parser.add_argument("--stop",type=int,default=30)
    parser.add_argument("--chamber",action="store_true")
    parser.add_argument("--release",type=Path)
    args=parser.parse_args()
    if args.release:
        release(args.directory,args.release,args.workers)
        raise SystemExit
    work = ([("chamber",i,"contact") for i in range(args.start,args.stop)] if args.chamber
            else jobs(args.start,args.stop))
    generate(args.directory,work,args.workers)
