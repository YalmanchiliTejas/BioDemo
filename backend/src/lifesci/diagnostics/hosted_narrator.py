"""Optional hosted ordering. The provider receives only fixed claim names, and the host renders the text."""
import json
import os
import re
from urllib.error import URLError
from urllib.request import HTTPRedirectHandler, Request, build_opener

from ..ids import canonical_json, content_hash
from .narrator import approved_claims, render_draft, verify_draft

DEVELOPER_MESSAGE = (
    "Arrange the supplied claim names so that the QA review decision and supporting observations are easy to read. "
    'Return a JSON object with an "order" array containing each supplied name exactly once.'
)


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def order_draft(packet, submit=None):
    """Return rendered lines and audit data, or the deterministic draft on any hosted failure."""
    model = os.environ.get("SIEVANCE_NARRATOR_MODEL_SNAPSHOT", "")
    project = os.environ.get("SIEVANCE_NARRATOR_OPENAI_PROJECT", "")
    api_key = os.environ.get("SIEVANCE_NARRATOR_OPENAI_API_KEY", "")
    approval = os.environ.get("SIEVANCE_NARRATOR_ZDR_APPROVAL_REF", "")
    if not (project and api_key and approval and re.fullmatch(r"[A-Za-z0-9.-]+-\d{4}-\d{2}-\d{2}", model)):
        return render_draft(packet), {"narrator_status": "DETERMINISTIC", "verifier_pass": True}

    allowed = approved_claims(packet)
    payload = {"model": model, "store": False, "max_output_tokens": 512,
               "text": {"format": {"type": "json_object"}},
               "input": [{"role": "developer", "content": DEVELOPER_MESSAGE},
                         {"role": "user", "content": canonical_json(list(allowed))}]}
    headers = {"Authorization": f"Bearer {api_key}", "OpenAI-Project": project, "Content-Type": "application/json"}
    envelope = {"llm_model_snapshot": model, "prompt_hash": content_hash(payload),
                "zdr_approval_ref_hash": content_hash(approval), "response_hash": None}
    try:
        raw = (submit or submit_responses)(payload, headers)
        envelope["response_hash"] = content_hash(raw)
        response = json.loads(raw)
        if response.get("model") != model or response.get("status") != "completed":
            raise ValueError("response from unexpected snapshot or incomplete response")
        outputs = [item["text"] for message in response["output"] if message.get("type") == "message"
                   for item in message["content"] if item.get("type") == "output_text"]
        data = json.loads(outputs[0]) if len(outputs) == 1 else None
        if not isinstance(data, dict) or set(data) != {"order"} or not isinstance(data["order"], list):
            raise ValueError("invalid claim order")
        result = verify_draft(packet, [allowed[key] for key in data["order"]])
    except (ValueError, URLError, TimeoutError, KeyError, TypeError, AttributeError):
        return render_draft(packet), {**envelope, "narrator_status": "HOSTED_OUTPUT_BLOCKED", "verifier_pass": False}
    return result, {**envelope, "narrator_status": "VERIFIED", "verifier_pass": True}


def submit_responses(payload, headers):
    request = Request("https://api.openai.com/v1/responses", canonical_json(payload).encode(), headers=headers, method="POST")
    with build_opener(NoRedirect()).open(request, timeout=5) as response:
        return response.read(65536)
