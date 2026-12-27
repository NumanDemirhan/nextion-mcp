# Contributing to nextion-mcp

Contributions are welcome!

## Development Setup

```bash
uv sync
```

## Checks Before Opening a PR

```bash
uv run ruff check src tests
uv run pytest --cov=nextion_mcp --cov-report=term-missing
```

All CI checks run on both `ubuntu-latest` and `windows-latest` using mocked serial and editor backends.

## Adding or Updating a Nextion Editor Profile

Nextion Editor is a closed-source WinForms (DotNetBar) desktop application whose layout can vary slightly across releases. To help support a new version:

1. Attach to your local Nextion Editor instance and run `nextion_editor_inspect_ui` (optionally passing a panel name such as `"Toolbox"`, `"Page"`, `"Picture"`, `"Attribute"`, `"Event"`, or `"Output"`).
2. Remove any personal paths or project filenames before sharing diagnostic output in an issue or PR.
3. Update or add an `EditorProfile` in `src/nextion_mcp/editor/controller.py` and add unit tests in `tests/test_editor.py`.

## Privacy Checklist

Before committing, verify that your diff contains no:

- Local usernames or absolute personal paths
- API keys or `.env` files
- Personal `.HMI` / `.TFT` project files or screenshots containing private folders
