"""One chat call to the model on LLM-Machine (llama-server, OpenAI style), with JSON held to a schema."""
import json
import os
import re
import urllib.error
import urllib.request

URL = os.environ.get("LLM_URL", "http://llm-machine.local:8090").rstrip("/")
KEY = os.environ.get("LLM_KEY", "")


class LlmError(Exception):
    pass


def _post(body, timeout):
    head = {"Content-Type": "application/json"}
    if KEY:
        head["Authorization"] = f"Bearer {KEY}"
    req = urllib.request.Request(f"{URL}/v1/chat/completions", json.dumps(body).encode(), head)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.load(r)
    except urllib.error.HTTPError as e:
        text = e.read(600).decode("utf-8", "replace")
        if e.code == 401:
            raise LlmError("the model server refused the key; run install.sh on LLM-Machine again") from None
        raise LlmError(f"model server answered {e.code}: {text}") from None
    except (OSError, ValueError) as e:
        raise LlmError(f"no answer from the model server at {URL}: {e}") from None


def _json(text):
    text = re.sub(r"(?s)<think>.*?</think>", "", text or "").strip()
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text)
    a, b = text.find("{"), text.rfind("}")
    if a < 0 or b < a:
        raise ValueError("no JSON in the reply")
    return json.loads(text[a:b + 1])


def ask(system, user, schema, log, think=False, max_tokens=12000):
    """The reply as a dict that follows schema. Retries a cut-off or broken reply twice."""
    err = ""
    for attempt in range(3):
        use_think = think and attempt == 0          # a thinking run that never ended is asked again without thinking
        body = {"messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
                "stream": False, "max_tokens": max_tokens,
                "temperature": 1.0 if use_think else 0.2 + 0.2 * attempt, "top_p": 0.95 if use_think else 0.9,
                "chat_template_kwargs": {"enable_thinking": use_think}}
        if use_think:                               # a schema would block the thinking text, so it goes in the prompt
            body["messages"][1]["content"] = user + "\n\nAnswer with only JSON of this form:\n" + json.dumps(schema)
        else:
            body["response_format"] = {"type": "json_schema", "json_schema": {"name": "reply", "schema": schema,
                                                                              "strict": True}}
        d = _post(body, 1800)
        ch = d["choices"][0]
        text = ch["message"].get("content") or ""
        log({"system": system[:200], "user": user, "reply": text, "thinking": use_think,
             "finish": ch.get("finish_reason"), "usage": d.get("usage")})
        if ch.get("finish_reason") == "length":
            err = f"the reply was cut off at {max_tokens} tokens"
            continue
        try:
            return _json(text)
        except ValueError as e:
            err = f"the reply was not valid JSON ({e})"
    raise LlmError(err)
