# Security policy

This project synthesizes keyboard and mouse input and can read the visible
screen on Windows and macOS. Treat it as a privileged desktop-automation
component:

- Run it as the same user whose desktop you intend to control. Do not run the
  server elevated unless the task explicitly requires it.
- Set `COMPUTER_USE_WINDOWS_READ_ONLY=1` (Windows) or
  `COMPUTER_USE_MACOS_READ_ONLY=1` / `COMPUTER_USE_READ_ONLY=1` (macOS) when an
  agent only needs to inspect windows and accessibility state.
- Screenshots can contain passwords, tokens, personal data, or other sensitive
  information. Do not forward them to third parties without the user's consent.
- On Windows, the server refuses input to processes at a higher integrity level
  (UIPI), but it cannot protect against a malicious process running at the same
  level. On macOS, grant Accessibility and Screen Recording permissions only to
  trusted host processes; the server refuses input when the screen is locked or
  permissions are missing. Keep the checkout and Python environment trusted.

## Reporting a vulnerability

Please report security issues privately through GitHub Security Advisories:
open the repository's **Security** tab and choose **Report a vulnerability**.
Do not open a public issue for a vulnerability that could put users at risk.

Include the affected version, a minimal reproduction, and the expected impact.
