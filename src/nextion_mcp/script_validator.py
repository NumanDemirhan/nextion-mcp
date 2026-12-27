"""Static validator for Nextion Editor event scripts."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Literal

Severity = Literal["error", "warning"]

_VALID_ESCAPES = frozenset({'"', "\\", "r"})
_CONTROL_START_RE = re.compile(r"^(?:if\s*\(|else\b|while\s*\(|for\s*\()")
_COND_KEYWORD_RE = re.compile(r"\b(?:if|while)\s*\(")
_FLOAT_LITERAL_RE = re.compile(r"(?<![A-Za-z0-9_])\d+\.\d+(?![A-Za-z0-9_])")
_MULTI_CHAR_CMP_RE = re.compile(r"(?:==|!=|<=|>=)")


@dataclass(frozen=True)
class ScriptIssue:
    """Single validation diagnostic found in a Nextion event script."""

    line: int
    severity: Severity
    code: str
    message: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "line": self.line,
            "severity": self.severity,
            "code": self.code,
            "message": self.message,
        }


@dataclass(frozen=True)
class ScriptValidationResult:
    """Result returned by `validate_nextion_script`."""

    valid: bool
    issues: tuple[ScriptIssue, ...]
    line_count: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "valid": self.valid,
            "line_count": self.line_count,
            "error_count": sum(1 for item in self.issues if item.severity == "error"),
            "warning_count": sum(1 for item in self.issues if item.severity == "warning"),
            "issues": [item.to_dict() for item in self.issues],
        }


def _scan_line(line: str, line_no: int, issues: list[ScriptIssue]) -> str:
    """Strip `//` comments and string interiors while checking quotes and escapes."""
    code_chars: list[str] = []
    in_string = False
    escaped = False
    index = 0
    length = len(line)

    while index < length:
        ch = line[index]
        if in_string:
            if escaped:
                if ch not in _VALID_ESCAPES:
                    issues.append(
                        ScriptIssue(
                            line=line_no,
                            severity="error",
                            code="INVALID_ESCAPE",
                            message=(
                                f"Invalid escape sequence '\\{ch}' in Nextion string literal. "
                                "Only '\\\"', '\\\\', and '\\r' (for line breaks) are supported."
                            ),
                        )
                    )
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_string = False
        elif ch == "/" and index + 1 < length and line[index + 1] == "/":
            break
        elif ch == '"':
            in_string = True
            code_chars.append('""')
        else:
            code_chars.append(ch)
        index += 1

    if in_string or escaped:
        issues.append(
            ScriptIssue(
                line=line_no,
                severity="error",
                code="UNCLOSED_STRING",
                message="Unclosed double-quoted string literal.",
            )
        )

    return "".join(code_chars)


def _extract_condition_spans(code_line: str) -> list[str]:
    """Extract parenthesized conditions following `if` or `while` keywords."""
    spans: list[str] = []
    for match in _COND_KEYWORD_RE.finditer(code_line):
        start = match.end()
        depth = 1
        pos = start
        while pos < len(code_line) and depth > 0:
            if code_line[pos] == "(":
                depth += 1
            elif code_line[pos] == ")":
                depth -= 1
            pos += 1
        if depth == 0:
            spans.append(code_line[start : pos - 1])
    return spans


def validate_nextion_script(code: str) -> ScriptValidationResult:
    """Perform static checks for common Nextion event script syntax issues."""
    if not isinstance(code, str):
        raise TypeError("Script code must be a string.")

    lines = code.splitlines()
    issues: list[ScriptIssue] = []
    brace_depth = 0

    for line_no, raw_line in enumerate(lines, start=1):
        if "\x00" in raw_line or "\xff" in raw_line:
            issues.append(
                ScriptIssue(
                    line=line_no,
                    severity="error",
                    code="FORBIDDEN_BYTE",
                    message="Script contains forbidden NUL (0x00) or 0xFF byte.",
                )
            )

        code_only = _scan_line(raw_line, line_no, issues)
        stripped = code_only.strip()
        if not stripped:
            continue

        if stripped.endswith(";"):
            issues.append(
                ScriptIssue(
                    line=line_no,
                    severity="warning",
                    code="TRAILING_SEMICOLON",
                    message="Nextion script statements do not use trailing semicolons ';'.",
                )
            )

        if _CONTROL_START_RE.match(stripped) and "{" in stripped:
            issues.append(
                ScriptIssue(
                    line=line_no,
                    severity="warning",
                    code="BRACE_ON_SAME_LINE",
                    message="Place '{' on its own line after if/else/while/for in Nextion scripts.",
                )
            )

        for cond in _extract_condition_spans(stripped):
            cleaned_cond = _MULTI_CHAR_CMP_RE.sub(" ", cond)
            if "=" in cleaned_cond:
                issues.append(
                    ScriptIssue(
                        line=line_no,
                        severity="warning",
                        code="ASSIGNMENT_IN_CONDITION",
                        message="Found single '=' inside condition; did you mean '=='?",
                    )
                )

        if _FLOAT_LITERAL_RE.search(stripped):
            issues.append(
                ScriptIssue(
                    line=line_no,
                    severity="warning",
                    code="FLOAT_LITERAL",
                    message=(
                        "Nextion scripts only support integer arithmetic; "
                        "use scaled integers with an xfloat component instead."
                    ),
                )
            )

        paren_depth = 0
        for ch in stripped:
            if ch == "(":
                paren_depth += 1
            elif ch == ")":
                if paren_depth == 0:
                    issues.append(
                        ScriptIssue(
                            line=line_no,
                            severity="error",
                            code="UNMATCHED_PAREN",
                            message="Closing ')' has no matching opening '('.",
                        )
                    )
                else:
                    paren_depth -= 1
            elif ch == "{":
                brace_depth += 1
            elif ch == "}":
                if brace_depth == 0:
                    issues.append(
                        ScriptIssue(
                            line=line_no,
                            severity="error",
                            code="UNMATCHED_BRACE",
                            message="Closing '}' has no matching opening '{'.",
                        )
                    )
                else:
                    brace_depth -= 1

        if paren_depth > 0:
            issues.append(
                ScriptIssue(
                    line=line_no,
                    severity="error",
                    code="UNCLOSED_PAREN",
                    message=f"Found {paren_depth} unclosed '(' on this line.",
                )
            )

    if brace_depth > 0:
        issues.append(
            ScriptIssue(
                line=len(lines),
                severity="error",
                code="UNCLOSED_BRACE",
                message=f"Found {brace_depth} unclosed '{{' block(s) at end of script.",
            )
        )

    has_error = any(item.severity == "error" for item in issues)
    return ScriptValidationResult(valid=not has_error, issues=tuple(issues), line_count=len(lines))
