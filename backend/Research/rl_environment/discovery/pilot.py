"""Measure a pinned local checkpoint on public validation, with no weight updates."""

import json
from argparse import ArgumentParser
from http.client import HTTPConnection
from time import perf_counter

from ..runtime_meter import check_response
from .bench import require
from .dialogue import prompt
from .evaluate import check
from .readiness import summarize
from .splits import VERSION, Identity


def local_request(port, path, body=None):
    # Direct loopback only. Do not follow redirects or pass credentials to the model.
    conn = HTTPConnection("127.0.0.1", port, timeout=120)
    try:
        conn.request(
            "GET" if body is None else "POST",
            path,
            None if body is None else json.dumps(body, allow_nan=False),
            {"Content-Type": "application/json"},
        )
        response = conn.getresponse()
        require(
            response.status == 200, f"Model server returned HTTP {response.status}."
        )
        return json.load(response)
    finally:
        conn.close()


def run(request, *, model, revision, start, count, budget, depth=None):
    require(
        count > 0 and budget > 0 and model and revision,
        "Supply a pinned model and positive limits.",
    )
    Identity("validation", start)
    Identity("validation", start + count - 1)
    metadata = request("/server_info")
    require(
        (metadata.get("served_model_name") or metadata.get("model_path")) == model
        and metadata.get("revision") == revision,
        "Model or revision mismatch.",
    )
    if depth is not None:
        require(
            depth > 0 and metadata.get("inkling2_loop_num_passes") == depth,
            "Recurrent depth mismatch.",
        )

    rows = []

    def policy(obs, send):
        history = prompt(obs)
        while usage["output_tokens"] < budget:
            cap = min(512, budget - usage["output_tokens"])
            begin = perf_counter()
            response = request(
                "/v1/completions",
                {
                    "model": model,
                    "prompt": history,
                    "temperature": 0,
                    "max_tokens": cap,
                    "stop": ["\n"],
                },
            )
            usage["inference_s"] += perf_counter() - begin
            check_response(response, maximum=cap, depth=depth, require_tokens=True)
            tokens = response["usage"]
            prompt_tokens = tokens.get("prompt_tokens")
            require(
                type(prompt_tokens) is int and prompt_tokens > 0,
                "Missing prompt token count.",
            )
            usage["input_tokens"] += prompt_tokens
            usage["output_tokens"] += tokens["completion_tokens"]
            text = response["choices"][0]["text"]
            try:
                action = json.loads(text)
            except (ValueError, TypeError, RecursionError):
                action = None
            if not isinstance(action, dict) or not isinstance(action.get("tool"), str):
                usage["malformed"] += 1
                action = {}
            result = send(**action)
            usage["errors"] += int(result["error"] is not None)
            if result["done"]:
                return
            history = prompt(result, history + text)
        usage["token_exhausted"] = True
        send(tool="stop")

    for index in range(start, start + count):
        usage = {
            "inference_s": 0.0,
            "input_tokens": 0,
            "output_tokens": 0,
            "errors": 0,
            "malformed": 0,
            "token_exhausted": False,
        }
        row = check(index, policy)
        rows.append({**row, **usage, "truncated": not row["submitted"]})
    return {
        "version": VERSION,
        "split": "validation",
        "model": model,
        "revision": revision,
        "depth": depth,
        "output_budget": budget,
        "start": start,
        "count": count,
        "summary": summarize(rows),
        "trials": rows,
    }


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--model", required=True)
    parser.add_argument("--revision", required=True)
    parser.add_argument("--port", type=int, default=30000)
    parser.add_argument("--start", type=int, default=6100)
    parser.add_argument("--count", type=int, default=16)
    parser.add_argument("--budget", type=int, default=2048)
    parser.add_argument("--depth", type=int)
    args = vars(parser.parse_args())
    port = args.pop("port")
    report = run(lambda *a: local_request(port, *a), **args)
    print(json.dumps(report, allow_nan=False, indent=2))
