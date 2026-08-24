#!/usr/bin/env python3
import argparse
import json
import os
import pathlib
import socket
import sys
import time
import urllib.request

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2]))
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")

import django

django.setup()

from releases.models import SummaryGroup


REQUIRED_KEYS = {
    "summary_group_id",
    "category",
    "title_ko",
    "summary_ko",
    "customer_impact",
    "dba_actions_ko",
    "evidence_source_item_ids",
    "uncertainties_ko",
}


def post_json(url, payload, timeout):
    request = urllib.request.Request(
        url,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.load(response)


def validate(result, group, allowed_ids):
    errors = []
    if not isinstance(result, dict):
        return ["response is not a JSON object"]
    if set(result) != REQUIRED_KEYS:
        errors.append(f"keys differ: missing={sorted(REQUIRED_KEYS - set(result))}, extra={sorted(set(result) - REQUIRED_KEYS)}")
    if result.get("summary_group_id") != group.id:
        errors.append("summary_group_id mismatch")
    if result.get("category") != group.category:
        errors.append("category mismatch")
    evidence_ids = result.get("evidence_source_item_ids")
    if not isinstance(evidence_ids, list) or not evidence_ids:
        errors.append("evidence_source_item_ids must be a non-empty array")
    elif any(not isinstance(item_id, int) or item_id not in allowed_ids for item_id in evidence_ids):
        errors.append("evidence_source_item_ids contains an unknown ID")
    elif len(evidence_ids) != len(set(evidence_ids)):
        errors.append("evidence_source_item_ids contains duplicates")
    impact = result.get("customer_impact")
    if not isinstance(impact, dict) or set(impact) != {"level", "description_ko"}:
        errors.append("invalid customer_impact")
    elif impact.get("level") not in {"high", "medium", "low", "unknown"}:
        errors.append("invalid customer impact level")
    for key in ("dba_actions_ko", "uncertainties_ko"):
        if not isinstance(result.get(key), list) or not all(isinstance(value, str) for value in result.get(key, [])):
            errors.append(f"{key} must be a string array")
    return errors


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--group-id", type=int, required=True)
    parser.add_argument("--api", default="http://ollama:11434")
    parser.add_argument("--model", default="ornith-pg-brief:9b")
    parser.add_argument("--timeout", type=int, default=180)
    args = parser.parse_args()

    group = SummaryGroup.objects.select_related("run").get(pk=args.group_id)
    items = list(group.items.order_by("version", "position", "id"))
    allowed_ids = {item.id for item in items}
    source_blocks = "\n\n".join(
        f"[SOURCE_ITEM_ID={item.id}]\nVERSION={item.version}\nSOURCE_URL={item.source_url}\nSOURCE_TEXT={item.source_text}"
        for item in items
    )
    prompt = f"""Summarize this PostgreSQL change group as one concise Korean upgrade brief.

Hard rules:
1. Use only SOURCE_TEXT facts. Do not add general PostgreSQL knowledge or recommendations.
2. Keep identifiers and commands exactly as written.
3. category must remain {group.category}.
4. evidence_source_item_ids may contain only IDs shown in the input and must support the summary.
5. If customer impact or a DBA action is not explicit, use level unknown, an empty description, and an empty action list.
6. Return only the schema-constrained JSON object.

SUMMARY_GROUP_ID={group.id}
CATEGORY={group.category}
TOPIC={group.title}

{source_blocks}
"""
    schema = json.loads((pathlib.Path(__file__).parent / "group_schema.json").read_text())
    payload = {
        "model": args.model,
        "prompt": prompt,
        "format": schema,
        "stream": False,
        "think": False,
        "keep_alive": "5m",
        "options": {"temperature": 0, "num_ctx": 4096, "num_predict": 384, "seed": 42},
    }
    started = time.monotonic()
    try:
        api_result = post_json(f"{args.api}/api/generate", payload, args.timeout)
    except (TimeoutError, socket.timeout) as exc:
        wall_seconds = time.monotonic() - started
        print(
            json.dumps(
                {
                    "group": {
                        "id": group.id,
                        "category": group.category,
                        "topic": group.topic_key,
                        "source_item_ids": sorted(allowed_ids),
                    },
                    "model": args.model,
                    "output": None,
                    "validation_errors": [f"request timed out after {args.timeout} seconds"],
                    "metrics": {"wall_seconds": round(wall_seconds, 3), "done_reason": "timeout"},
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return 1
    wall_seconds = time.monotonic() - started
    try:
        output = json.loads(api_result.get("response", ""))
        errors = validate(output, group, allowed_ids)
    except json.JSONDecodeError as exc:
        output = None
        errors = [f"invalid JSON: {exc}"]

    report = {
        "group": {"id": group.id, "category": group.category, "topic": group.topic_key, "source_item_ids": sorted(allowed_ids)},
        "model": args.model,
        "output": output,
        "validation_errors": errors,
        "metrics": {
            "wall_seconds": round(wall_seconds, 3),
            "load_duration_ns": api_result.get("load_duration"),
            "prompt_eval_count": api_result.get("prompt_eval_count"),
            "prompt_eval_duration_ns": api_result.get("prompt_eval_duration"),
            "eval_count": api_result.get("eval_count"),
            "eval_duration_ns": api_result.get("eval_duration"),
            "done_reason": api_result.get("done_reason"),
        },
    }
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 1 if errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
