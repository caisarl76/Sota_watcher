import json

from research.prompts import build_change_prompt, build_state_prompt, input_hash, load_schema


def all_objects_closed(s) -> bool:
    if isinstance(s, dict):
        if s.get("type") == "object":
            props = s.get("properties", {})
            if s.get("additionalProperties") is not False or set(s.get("required", [])) != set(props):
                return False
        return all(all_objects_closed(v) for v in s.values())
    if isinstance(s, list):
        return all(all_objects_closed(v) for v in s)
    return True


def test_only_procedure_differs():
    b = {"sample_id": "s", "items": []}
    a, c = build_state_prompt(b, None), build_state_prompt(b, "1. 릴리스부터 본다")
    assert c.replace("## 판정 절차\n1. 릴리스부터 본다\n\n", "") == a


def test_schemas_strict_compatible():
    for n in ("state", "state_teacher", "change"):
        s = load_schema(n)
        assert all_objects_closed(s)


def test_change_prompt_has_single_prev_state():
    p = build_change_prompt({"sample_id": "a"}, {"sample_id": "b"}, {}, {"model_release": "released"}, None)
    assert p.count("## 이전 상태") == 1


def test_input_hash_sees_one_line_change():
    a = {"items": [{"id": "x", "data": {"text": "weights soon"}}]}
    b = {"items": [{"id": "x", "data": {"text": "weights out"}}]}
    assert input_hash(a) != input_hash(b) and input_hash(a) == input_hash(json.loads(json.dumps(a)))
