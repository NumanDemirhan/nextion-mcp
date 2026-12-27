"""Unit tests for Nextion event script static validator."""

from __future__ import annotations

import pytest

from nextion_mcp.script_validator import validate_nextion_script


def test_valid_multiline_script() -> None:
    script = """
// Increment counter and update label
n0.val+=1
if(n0.val>=10)
{
  t0.txt="Line1\\rLine2"
  page 1
}
else
{
  t0.txt="OK // not a comment"
}
""".strip()
    result = validate_nextion_script(script)
    assert result.valid is True
    assert result.issues == ()
    summary = result.to_dict()
    assert summary["error_count"] == 0
    assert summary["warning_count"] == 0
    assert summary["line_count"] == 11


def test_empty_script_and_type_error() -> None:
    empty = validate_nextion_script("")
    assert empty.valid is True
    assert empty.line_count == 0
    assert empty.issues == ()

    with pytest.raises(TypeError):
        validate_nextion_script(123)  # type: ignore[arg-type]


def test_comments_ignore_quotes_braces_and_semicolons() -> None:
    script = '// "unclosed { ; if(a=1)\nn0.val=1'
    result = validate_nextion_script(script)
    assert result.valid is True
    assert result.issues == ()


def test_error_rules() -> None:
    bad_escape = validate_nextion_script('t0.txt="hello\\nworld"')
    assert bad_escape.valid is False
    assert [i.code for i in bad_escape.issues] == ["INVALID_ESCAPE"]
    assert bad_escape.issues[0].line == 1

    valid_escapes = validate_nextion_script('t0.txt="a\\\\b\\"c\\rd"')
    assert valid_escapes.valid is True

    unclosed_str = validate_nextion_script('t0.txt="oops')
    assert unclosed_str.valid is False
    assert unclosed_str.issues[0].code == "UNCLOSED_STRING"

    unmatched_close = validate_nextion_script("}")
    assert unmatched_close.valid is False
    assert unmatched_close.issues[0].code == "UNMATCHED_BRACE"

    unclosed_open = validate_nextion_script("if(a==1)\n{\n  n0.val=2")
    assert unclosed_open.valid is False
    assert unclosed_open.issues[0].code == "UNCLOSED_BRACE"

    forbidden_nul = validate_nextion_script("a=1\x00")
    assert forbidden_nul.valid is False
    assert forbidden_nul.issues[0].code == "FORBIDDEN_BYTE"

    forbidden_ff = validate_nextion_script('t0.txt="ÿ"')
    assert forbidden_ff.valid is False
    assert forbidden_ff.issues[0].code == "FORBIDDEN_BYTE"

    unclosed_paren = validate_nextion_script("if(n0.val==1")
    assert unclosed_paren.valid is False
    assert unclosed_paren.issues[0].code == "UNCLOSED_PAREN"

    unmatched_paren = validate_nextion_script("if(n0.val==1))")
    assert unmatched_paren.valid is False
    assert unmatched_paren.issues[0].code == "UNMATCHED_PAREN"

    nested_ok = validate_nextion_script('if((a==1)&&(b==2))\n{\n  t0.txt="()"\n} // )(')
    assert nested_ok.valid is True
    assert nested_ok.issues == ()


def test_warning_rules_keep_valid_true() -> None:
    script = """n0.val=1;
if(n0.val=2) {
  x0.val=3.14
}
while(a!=b && c=1)
{
}"""
    result = validate_nextion_script(script)
    assert result.valid is True
    codes = [(issue.line, issue.code, issue.severity) for issue in result.issues]
    assert (1, "TRAILING_SEMICOLON", "warning") in codes
    assert (2, "BRACE_ON_SAME_LINE", "warning") in codes
    assert (2, "ASSIGNMENT_IN_CONDITION", "warning") in codes
    assert (3, "FLOAT_LITERAL", "warning") in codes
    assert (5, "ASSIGNMENT_IN_CONDITION", "warning") in codes
    assert result.to_dict()["warning_count"] == 5
