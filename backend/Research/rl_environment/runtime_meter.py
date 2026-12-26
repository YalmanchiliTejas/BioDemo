"""Verify recurrent execution and completion-token accounting at the runtime boundary."""

from collections import Counter
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class Execution:
    generation_id: str
    completed_tokens: int
    passes_by_token: tuple[tuple[int, int], ...]

    def verify(self, *, maximum: int, depth: int | None = None, expected_tokens: int | None = None) -> None:
        if (not self.generation_id or type(self.completed_tokens) is not int or not 0 <= self.completed_tokens <= maximum
                or (expected_tokens is not None and self.completed_tokens != expected_tokens)
                or any(type(passes) is not int or type(count) is not int or passes < 0 or count <= 0
                       for passes, count in self.passes_by_token)
                or len(dict(self.passes_by_token)) != len(self.passes_by_token)
                or sum(count for _, count in self.passes_by_token) != self.completed_tokens):
            raise ValueError('Runtime execution counters disagree with completion usage or requested token limit.')
        if depth is not None and (not self.completed_tokens or self.passes_by_token != ((depth, self.completed_tokens),)):
            raise ValueError('Runtime did not execute the requested recurrent passes on every completed token.')


class GenerationMeter:
    """A decoding hook called around actual token execution and recurrent block visits."""

    def __init__(self, generation_id: str, max_tokens: int) -> None:
        if not generation_id or type(max_tokens) is not int or max_tokens < 1:
            raise ValueError('Provide a generation identifier and positive token limit.')
        self._generation_id = generation_id
        self._limit = max_tokens
        self._tokens = 0
        self._active = None
        self._counts: Counter[int] = Counter()

    def begin_token(self) -> bool:
        if self._active is not None:
            raise RuntimeError('Complete the current token first.')
        if self._tokens >= self._limit:
            return False
        self._active = 0
        return True

    def recurrent_pass_completed(self) -> None:
        if self._active is None:
            raise RuntimeError('Start a token before recording a recurrent pass.')
        self._active += 1

    def complete_token(self) -> None:
        if self._active is None:
            raise RuntimeError('Start a token before marking completion.')
        self._counts[self._active] += 1
        self._tokens += 1
        self._active = None

    def execution(self) -> Execution:
        if self._active is not None:
            raise RuntimeError('Cannot attest an unfinished generation.')
        return Execution(self._generation_id, self._tokens, tuple(sorted(self._counts.items())))


def check_response(response: dict, *, maximum: int, depth: int | None, require_tokens: bool) -> Execution | None:
    usage = response.get('usage') or {}
    tokens = usage.get('completion_tokens')
    if tokens is None and (require_tokens or depth is not None):
        raise ValueError('The runtime must meter all completion tokens.')
    if tokens is not None and (type(tokens) is not int or not 0 <= tokens <= maximum):
        raise ValueError('The runtime exceeded or misreported the requested completion-token limit.')
    report = response.get('sievance_execution')
    if report is None:
        if depth is not None:
            raise ValueError('A recurrent-depth run requires per-generation execution counters.')
        return None
    try:
        execution = Execution(report['generation_id'], report['completed_tokens'],
                              tuple(tuple(pair) for pair in report['passes_by_token']))
        if not isinstance(execution.generation_id, str) or execution.generation_id != response.get('id'):
            raise ValueError('Runtime counters must identify the same generation as the completion.')
        execution.verify(maximum=maximum, depth=depth, expected_tokens=tokens)
    except (KeyError, TypeError) as exc:
        raise ValueError('Runtime execution counters have an invalid shape.') from exc
    return execution
