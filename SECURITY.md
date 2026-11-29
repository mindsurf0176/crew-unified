# Security

This is pre-release software. Report a suspected vulnerability privately using
GitHub private vulnerability reporting when this repository is published and the
maintainer has enabled it. Do not put credentials, private paths or exploit data
in public issues. This draft does not promise a response time.

Provider credentials belong to the host broker. Model decisions never authorize
themselves: policy, hooks and Crew approval run before execution. Missing or
unknown restrictive settings fail explicitly. No diagnostic command runs a paid
inference request or silently switches a connection.

See docs/support-matrix.md for current limits; do not use capability claims as
proof of model entitlement or isolation on an unsupported platform.
