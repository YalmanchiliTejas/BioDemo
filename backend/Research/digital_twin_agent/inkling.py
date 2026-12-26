"""Constrain a local Inkling base-model completion to one JSON tool action."""

import json
import re
from functools import partial

from ..rl_environment.runtime_meter import check_response

DEFAULT_MODEL = "thinkingmachines/TML-d24-varloop-research"


class InvalidAction(ValueError):
    """A model reply that the policy may correct on its next turn."""


def complete(prompt: str, *, revision: str, model: str = DEFAULT_MODEL,
            port: int = 30000, depth: int | None = None, request=None, limit=512, workspace=False,
            action_schema=None, on_execution=None) -> str:
    if not model.strip() or not re.fullmatch(r"[0-9a-f]{40}", revision):
        raise ValueError("Supply the served model ID and its 40-character checkpoint commit.")
    if request is None:
        from ..rl_environment.discovery.pilot import local_request
        request = partial(local_request, port)
    info = request("/server_info")
    served = info.get("served_model_name") or info.get("model_path")
    if model not in (served, info.get("model_path")) or info.get("revision") != revision:
        raise ValueError("The served checkpoint differs from the requested model or revision.")
    if depth is not None and (depth < 1 or info.get("inkling2_loop_num_passes") != depth):
        raise ValueError("The requested recurrent depth is unavailable.")
    body = {
        "model": served, "prompt": prompt, "temperature": 0,
        "max_tokens": limit, **({} if workspace or action_schema else {"stop": ["\n"]}),
    }
    if action_schema:
        body["response_format"] = {"type": "json_schema", "json_schema": {
            "name": "machine_action", "schema": action_schema}}
    reply = request("/v1/completions", body)
    execution = check_response(reply, maximum=limit, depth=depth, require_tokens=True)
    if on_execution and execution:
        on_execution(execution)
    try:
        choice = reply["choices"][0]
        if choice.get("finish_reason") == "length":
            raise ValueError("Truncated completion.")
        text = choice["text"]
        if not isinstance(text, str):
            raise ValueError
        return text
    except (ValueError, KeyError, TypeError, IndexError, AttributeError) as error:
        raise InvalidAction("Incomplete Inkling response.") from error


def propose(prompt, **options) -> dict:
    text = complete(prompt, **options)
    try:
        action = json.loads(text)
        json.dumps(action, allow_nan=False)
    except (ValueError, KeyError, TypeError, IndexError, AttributeError) as error:
        raise InvalidAction("Inkling must return one complete JSON action.") from error
    if not isinstance(action, dict):
        raise InvalidAction("Expected a JSON object.")
    return action
