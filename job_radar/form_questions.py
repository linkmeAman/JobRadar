"""Public Greenhouse questions and a conservative check before opening Chrome."""

from __future__ import annotations

import re
from urllib.parse import parse_qs, urlsplit

import requests

from . import greenhouse_form
from .form_answers import Question
from .sources.common import bounded_json, validate_slug

KINDS = {
    "input_text": "text",
    "textarea": "textarea",
    "multi_value_single_select": "select",
    "multi_value_multi_select": "multiselect",
    "input_file": "file",
}


def questions(row: dict):
    """Yield visible question objects once, including compliance sections."""
    if not isinstance(row, dict) or not isinstance(row.get("questions"), list):
        raise ValueError("Each form needs a questions list.")
    sections = [(False, row["questions"]), (False, row.get("location_questions"))]
    compliance = row.get("compliance")
    demographic = row.get("demographic_questions")
    if compliance is None:
        compliance = []
    if demographic is None:
        demographic = {}
    if not isinstance(compliance, list) or not isinstance(demographic, dict):
        raise ValueError("Invalid compliance or demographic section.")
    sections.extend((True, block["questions"]) for block in compliance)
    sections.append((True, demographic.get("questions")))
    for voluntary, items in sections:
        if items is None:
            continue
        if not isinstance(items, list):
            raise ValueError("Question sections must be lists.")
        for item in items:
            if (not isinstance(item, dict) or not isinstance(item.get("label"), str)
                    or not item["label"].strip()
                    or type(item.get("required")) is not bool):
                raise ValueError("Invalid question label or required flag.")
            fields = item.get("fields")
            if fields is None:
                if type(item.get("id")) not in (str, int):
                    raise ValueError("Invalid question ID.")
                fields = [{"name": str(item["id"]), "type": item["type"],
                           "values": item.get("answer_options")}]
            if not isinstance(fields, list) or not fields:
                raise ValueError("Each question needs fields.")
            visible = []
            for field in fields:
                if not isinstance(field, dict) or not isinstance(field.get("type"), str):
                    raise ValueError("Invalid question field.")
                if field["type"] == "input_hidden":
                    continue
                if not isinstance(field.get("name"), str) or not field["name"].strip():
                    raise ValueError("Invalid field name.")
                values = field.get("values")
                if values is not None and not isinstance(values, list):
                    raise ValueError("Options must be a list.")
                options = tuple(option["label"] for option in values or [])
                if not all(isinstance(option, str) for option in options):
                    raise ValueError("Option labels must be text.")
                # Spaced as the browser reads them, so saved answers match both.
                options = tuple(" ".join(option.split()) for option in options)
                visible.append(Question(
                    field["name"], item["label"],
                    KINDS.get(field["type"], "unknown"), item["required"], options,
                ))
            if visible:
                yield voluntary, visible


def required_questions(url: str) -> tuple[Question, ...] | None:
    """Read only questions whose API representation can safely stop an attempt."""
    try:
        if not greenhouse_form._trusted_url(url):
            return None
        parts = urlsplit(url)
        path = re.fullmatch(r"/([^/]+)/jobs/([0-9]+)/?", parts.path)
        if path:
            board, number = path.groups()
        elif parts.path == "/embed/job_app":
            query = parse_qs(parts.query)
            board, = query["for"]
            number, = query["token"]
            if not re.fullmatch(r"[0-9]+", number):
                return None
        else:
            return None
        board = validate_slug(board)
        with requests.Session() as session:
            response = session.get(
                f"https://boards-api.greenhouse.io/v1/boards/{board}/jobs/{number}",
                params={"questions": "true"}, timeout=10, allow_redirects=False,
            )
            if response.status_code != 200:
                return None
            row = bounded_json(response)
        sections = list(questions(row))
        location = {
            field for _, fields in questions(
                {"questions": row.get("location_questions") or []}
            ) for field in fields
        }
        phone = any(
            re.search(r"\b(phone|telephone|mobile)\b", field.label, re.I)
            or field.key == "phone"
            for _, fields in sections for field in fields
        )
        return tuple(
            fields[0] for voluntary, fields in sections
            if not voluntary and len(fields) == 1
            and (field := fields[0]).required
            and field.kind in {"text", "textarea", "select", "multiselect"}
            and (field.kind not in {"select", "multiselect"} or bool(field.options))
            and field not in location
            and not re.search(r"\b(location|city)\b", field.label, re.I)
            and not re.fullmatch(
                r"(candidate-)?location|(school|degree|discipline)(--\d+)?", field.key
            )
            and not (phone and (
                field.key == "country" or field.label.strip().casefold() == "country"
            ))
        )
    except Exception:
        # This is an early stop only; Chrome still checks every live field.
        return None

