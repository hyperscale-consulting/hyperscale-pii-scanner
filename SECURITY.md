# Security Policy

## Supported versions

Only the latest release of `hyperscale-pii-scanner` receives security fixes.

## Reporting a vulnerability

Please do not report security vulnerabilities through public GitHub issues.

Report them privately through
[GitHub security advisories](https://github.com/hyperscale-consulting/hyperscale-pii-scanner/security/advisories/new)
or by email to andy@hyperscale.consulting. Include a description of the issue,
the steps to reproduce it and the versions affected.

You should receive an acknowledgement within three working days.

## Untrusted files

`extract_text` is meant for files from people you do not trust. A Word or Excel
file that makes it use far more time or memory than the limits in the
[README](README.md#document-extraction-optional) suggest, text that it leaves
out without an error or a note in the README, and text from a file in an error
message are security issues: please report them as above.

A crafted PDF can still take minutes of CPU within the current limits. Extract
PDFs in a process you can end.
