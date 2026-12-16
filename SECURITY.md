# Security policy

overview is a local-only dashboard. The server binds to `127.0.0.1`, pins the
Host header, checks Origin and Sec-Fetch headers on every write, and uses
parameterized SQL throughout. Anything that lets a web page you visit read or
change the dashboard (DNS rebinding, CSRF, template injection from collected
mail, calendar or news content) counts as a vulnerability.

## Reporting a vulnerability

Please report privately through this repository's **Security → Report a
vulnerability** tab (GitHub private vulnerability reporting), not a public issue.
I aim to acknowledge within a few days and to fix or explain within 90 days.
