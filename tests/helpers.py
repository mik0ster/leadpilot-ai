"""Synthetic OpenRouter responses shared by regression tests."""

import json
from unittest.mock import Mock


def response(data):
    content = data if isinstance(data, str) else json.dumps(data)
    reply = Mock(status_code=200)
    reply.json.return_value = {"choices": [{"message": {"content": content}}]}
    return reply


def proposal(name):
    return {"name": name, "arguments": {}}
