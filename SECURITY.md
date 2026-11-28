# Security Policy

## Reporting a Vulnerability

Please report security vulnerabilities privately through GitHub's **Private Vulnerability Reporting** feature on this repository's **Security** tab (`Security` -> `Advisories` -> `Report a vulnerability`).

Please do **not** open public issues or pull requests for undisclosed security vulnerabilities.

## Scope & Security Model

- `model-tui` is a local, zero-proxy CLI launcher built on the Python standard library with no HTTP server or third-party runtime dependencies.
- OAuth usage probes read local Claude Code credentials only to call the official `/api/oauth/usage` endpoint and delegate token refresh to `claude auth status`.
- Any bug that could leak credentials/tokens, allow command injection via untrusted config/input, or bypass interactive-only safety checks (`-p` / `--print`) is in scope.
