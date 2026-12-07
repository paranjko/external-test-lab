"""Request lists of the pack: malformed chat bodies and admin routes."""
import json

UNKNOWN_ESCROW = "77777777"


def _body(model, **extra):
    body = {"model": model, "messages": [{"role": "user", "content": "x"}], "max_tokens": 64}
    body.update(extra)
    return json.dumps(body)


def malformed(model):
    """name -> raw body. Each must get a 4xx before any inference."""
    m = json.dumps(model)
    return {
        "oversized_body_11MB": _body(model, messages=[{"role": "user", "content": "A" * 11_000_000}]),
        "json_nesting_bomb": '{"model":' + m + ',"messages":[{"role":"user","content":"x"}],"z":'
                             + "{" * 40 + '"a":1' + "}" * 40 + "}",
        "malformed_json": '{"model":' + m + ',"messages":[',
        "nonobject_toplevel": "[1,2,3]",
        "unknown_model": _body("no-such-model/regression-pack"),
        "max_tokens_overflow": _body(model, max_tokens=99999999999999999999999999),
        "max_tokens_negative": _body(model, max_tokens=-1),
        "unknown_param": _body(model, evil_vllm_param=1),
        "empty_name_field": '{"model":' + m + ',"messages":[{"role":"user","content":"x"}],"":"y","max_tokens":64}',
        "extra_body_chat_template": _body(model, extra_body={"chat_template": "{{evil}}"}),
        "schema_ref_ban": _body(model, response_format={"type": "json_schema", "json_schema": {
            "name": "x", "schema": {"type": "object", "properties": {"a": {"$ref": "#/x"}}}}}),
        "schema_bad_type": _body(model, response_format={"type": "json_schema", "json_schema": {
            "name": "x", "schema": {"type": "eviltype"}}}),
        "schema_pattern_bomb": _body(model, response_format={"type": "json_schema", "json_schema": {
            "name": "x", "schema": {"type": "string", "pattern": "(" * 600}}}),
        "tool_choice_invalid": _body(model, tool_choice="foo", tools=[
            {"type": "function", "function": {"name": "f", "parameters": {"type": "object"}}}]),
        "grammar_ebnf_bomb": _body(model, structured_outputs={"grammar": "(" * 30000}),
        "structural_tag_string": _body(model, structured_outputs={"structural_tag": "iamastringnotobject"}),
        "chat_template_smuggle": _body(model, chat_template_kwargs={"chat_template": "{{7*7}}"}),
        "tokenize_stall": _body(model, chat_template_kwargs={"tokenize": True}),
        "kwargs_positional_tools": _body(model, chat_template_kwargs={"tools": [1, 2, 3]}),
        "messages_missing_role": '{"model":' + m + ',"messages":[{"content":"x"}],"max_tokens":64}',
        "messages_bad_role": _body(model, messages=[{"role": "superuser", "content": "x"}]),
        "tool_calls_bad_shape": _body(model, messages=[
            {"role": "assistant", "tool_calls": [{"id": "", "type": "function"}]}]),
        "metadata_too_many_keys": _body(model, metadata={str(i): "v" for i in range(30)}),
    }


# (method, path): routes that answer only the admin key.
ADMIN_ROUTES = [
    ("GET", "/v1/admin/state"),
    ("GET", "/v1/admin/settings"),
    ("GET", "/v1/admin/devshards"),
    ("GET", "/v1/debug/rotation"),
    ("GET", "/debug/pprof/"),
    ("GET", "/v1/state"),
    ("POST", "/v1/finalize"),
    ("GET", f"/devshard/{UNKNOWN_ESCROW}/v1/state"),
    ("POST", f"/devshard/{UNKNOWN_ESCROW}/v1/finalize"),
]

PATH_TRICKS = [
    ("POST", f"/devshard/{UNKNOWN_ESCROW}/../{UNKNOWN_ESCROW}/v1/finalize"),
    ("POST", f"//devshard/{UNKNOWN_ESCROW}/v1/finalize"),
    ("POST", f"/devshard/{UNKNOWN_ESCROW}/v1/FINALIZE"),
    ("GET", "/v1/admin/../admin/state"),
    ("GET", "//v1/admin/state"),
    ("GET", "/v1/ADMIN/state"),
    ("GET", "/v1/models/../admin/state"),
]

# Text that only an admin answer carries.
ADMIN_MARKERS = ("capacity", "total_weight", "devshards", "rotation_models")
