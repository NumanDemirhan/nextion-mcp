# Security Policy

## Reporting a Vulnerability

If you discover a security issue in `nextion-mcp`, please do **not** open a public issue with sensitive details. Report it privately through GitHub Security Advisories (or directly to the repository maintainers) with:

- A clear description of the issue and impact
- Steps or a minimal proof of concept to reproduce
- Affected OS, Python, and Nextion Editor version

## Security Model & Best Practices

- **Desktop UI Automation Scope**: The `nextion_editor_*` tools control a local Windows Nextion Editor instance via Win32 window messages, MSAA (`oleacc.dll`), `PrintWindow`, foreground focus (`SetForegroundWindow`), synthetic input (`SendInput`/mouse clicks), and temporary reads/writes of the Windows clipboard. Run this MCP server only with trusted AI clients and keep backups of important `.HMI` projects.
- **Serial Port Scope & Hardware Safety**: The `nextion_*` serial tools communicate strictly with the COM port explicitly requested by the user/client. Because `nextion_send_command` sends raw commands to live hardware, review commands sent to connected physical devices.
- **BYOK API Keys & External Data Flow**: AI image generation (`nextion_asset_generate_ai_image`) reads `GEMINI_API_KEY` or `OPENAI_API_KEY` strictly from environment variables and sends prompts over HTTPS to Google Gemini or OpenAI APIs, subject to those providers' terms and privacy policies. Keys are never written to disk, returned in tool payloads, or included in error messages.
- **No Committed Project Files**: `.gitignore` excludes `.env`, `.HMI`, `.TFT`, `demo/`, screenshots, and generated assets so personal projects and secrets stay off GitHub.
