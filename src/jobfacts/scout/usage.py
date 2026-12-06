"""Token counts of one chat call, estimated when the provider does not report them.

The token limits are only as good as these numbers: a provider that sends no usage must not
make every call free, so a missing count (or a 0 for text that is not empty) is estimated from
the text, 1 token per 3 characters (rounded up). That is on the high side for English, so a
budget stops early rather than late.
"""

import json

CHARS_PER_TOKEN = 3


def estimate(chars: int) -> int:
    return -(-chars // CHARS_PER_TOKEN)


def _count(value) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None


def input_chars(sent) -> int:
    """Characters of the request content as sent (messages, and tool specs when given)."""
    return len(json.dumps(sent, ensure_ascii=False, default=str))


def output_chars(message) -> int:
    """Characters of the reply: its text plus the name and arguments of each tool call."""
    if message is None:
        return 0
    content = getattr(message, "content", None)
    total = len(content) if isinstance(content, str) else 0
    calls = getattr(message, "tool_calls", None)
    for call in calls if isinstance(calls, list | tuple) else ():
        function = getattr(call, "function", None)
        for part in (getattr(function, "name", None), getattr(function, "arguments", None)):
            total += len(part) if isinstance(part, str) else 0
    return total


def tokens(response, sent) -> tuple[int, int]:
    """(input, output) tokens of one call: the provider's numbers, each estimated if missing."""
    usage = getattr(response, "usage", None)
    prompt = _count(getattr(usage, "prompt_tokens", None))
    completion = _count(getattr(usage, "completion_tokens", None))
    # A count of 0 for text that is not empty is no count either: some servers report zeros,
    # and taking them as true would make every call free again.
    if not prompt:
        prompt = estimate(input_chars(sent))
    if not completion:
        completion = estimate(output_chars(first_message(response)))
    return prompt, completion


def first_choice(response):
    """The first choice of a reply, or None when the reply holds none."""
    choices = getattr(response, "choices", None)
    if not isinstance(choices, list | tuple) or not choices:
        return None
    return choices[0]


def first_message(response):
    """The message of the first choice, or None when the reply holds none."""
    return getattr(first_choice(response), "message", None)
