"""Local snapshot scheduler. Only file metadata and copies run over SSH."""
import argparse
import json
import os
from pathlib import Path
import pickletools
import shlex
import subprocess
import time
from zipfile import ZipFile


def cursor(stream):
    # Inspect the PyTorch archive header without executing pickle or loading weights.
    with ZipFile(stream) as archive:
        data = archive.read(next(p for p in archive.namelist() if p.endswith("/data.pkl")))
    fields = {}
    key = None
    for op, val, _ in pickletools.genops(data):
        if op.name in ("BINUNICODE", "SHORT_BINUNICODE"):
            key = val
        elif key in ("epoch", "step", "actions") and op.name in ("BININT", "BININT1", "BININT2", "LONG1"):
            fields.setdefault(key, val)
            key = None
            if len(fields)==3:
                break
    return (fields["epoch"]-1)*fields["actions"] + fields["step"], fields["step"]==fields["actions"]


def capture(run, output, interval=200):
    if interval < 1:
        raise ValueError("Use a positive sampling interval.")
    current = (run/"train").resolve()
    source = current/"debugging/latest.pt"
    if not source.exists():
        return False
    output.mkdir(parents=True, mode=0o700, exist_ok=True)
    # Hold one inode across atomic replacements, even when the trainer restarts.
    with source.open("rb") as stream:
        step, last_action = cursor(stream)
        done = (current/"result.json").exists()
        if done and not last_action:
            return False
        last = max((int(p.stem) for p in output.glob("*.pt")), default=-1)
        if step > last and (last_action or step // interval > last // interval):
            tmp = output/"snapshot.tmp"
            stream.seek(0)
            tmp.write_bytes(stream.read())
            (output/f"{step}.json").write_text(json.dumps(dict(
                step=step, source=str(current), run=json.loads((current/"run.json").read_text()))))
            tmp.replace(output/f"{step}.pt")
            print(f"Saved audit snapshot at action {step}", flush=True)
        else:
            print(f"Latest saved action {step}, last audit snapshot {last}", flush=True)
    return done


def dispatch(output, root, model, finished):
    """Batch snapshots so multiple audits share one GPU model load."""
    reports = output.parent/"reports"
    pending = [p for p in output.glob("*.pt") if not (reports/(p.stem+".json")).exists()]
    if not pending:
        return finished
    receipt = output.parent/"worker.id"
    if receipt.exists():
        job = receipt.read_text().strip()
        states = subprocess.check_output(
            ["sacct","-X","-n","-P","-j",job,"-o","State"], text=True).split()
        if not states or states[-1] in ("PENDING","RUNNING","COMPLETING","CONFIGURING"):
            return False
        if states[-1] != "COMPLETED":
            print(f"GPU audit {job} needs inspection. Continuing snapshot capture.", flush=True)
            return finished
        if not finished and len(pending) < 4:
            return False
    job = subprocess.check_output(
        ["sbatch","--parsable","backend/Research/training/audit.sh",str(model),str(output.parent)],
        cwd=root, text=True).strip().split(";")[0]
    receipt.write_text(job+"\n")
    print("Submitted GPU audit", job, flush=True)
    return False


def watch(args):
    end = time.monotonic() + 3600*args.hours
    while time.monotonic() < end:
        if args.host:
            target = ["python3", "-", str(args.run), str(args.output), "--interval", str(args.interval), "--once"]
            if args.gpu_worker:
                target.extend(["--gpu-worker", *args.gpu_worker])
            ssh = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=15"]
            if args.socket:
                ssh += ["-S", args.socket, "-o", "ControlMaster=auto", "-o", "ControlPersist=600"]
            try:
                result = subprocess.run(ssh+["--", args.host, shlex.join(target)],
                                        input=Path(__file__).read_bytes(), timeout=150)
                if result.returncode == 0:
                    return
                if result.returncode not in (75,255):
                    raise SystemExit(result.returncode)
            except subprocess.TimeoutExpired:
                print("SSH timed out, retrying", flush=True)
        else:
            done = capture(args.run, args.output, args.interval)
            if args.gpu_worker:
                try:
                    done = dispatch(args.output, *args.gpu_worker, done)
                except subprocess.CalledProcessError as exc:
                    print(f"Scheduler unavailable: {exc}", flush=True)
                    done = False
            if done:
                return
        if args.once:
            raise SystemExit(75)
        time.sleep(90)


if __name__ == "__main__":
    os.umask(0o077)
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("run", type=Path)
    cli.add_argument("output", type=Path)
    cli.add_argument("--interval", type=int, default=200)
    cli.add_argument("--hours", type=float, default=24)
    cli.add_argument("--once", action="store_true")
    cli.add_argument("--host")
    cli.add_argument("--socket")
    cli.add_argument("--gpu-worker", nargs=2, metavar=("CODE_ROOT", "BASE_MODEL"))
    watch(cli.parse_args())
