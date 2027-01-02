# Temporary Pillow exception — 31 December 2026

Owner authorization relayed by Uriel on 31 December 2026: one advisory only, no use of ImageMath, remove the exception as soon as the fixed Pillow 13.1.0 is available on PyPI.

- Scope: Core lock, exactly Pillow 13.0.0 and [GHSA-rr9w-vmjp-9cg9](https://github.com/python-pillow/Pillow/security/advisories/GHSA-rr9w-vmjp-9cg9). The auditor selects the official alias CVE-2026-137940 as primary ID; only the exact GHSA/CVE pair is accepted. The raw audit must still find exactly this one unfixed advisory and cover every locked dependency. The exception is not a claim that the package is vulnerability-free.
- Rationale: the affected ImageMath integer arithmetic is not used by the application. The static CI guard rejects Python references to ImageMath (including ordinary imports, aliased attributes and literal dynamic imports), and PIL wildcard imports. This is defense against accidental use, not a proof against arbitrary generated code or compromised dependencies.
- No relaxation of Voice Worker dependency audit, Trivy HIGH/CRITICAL scan, or any other advisory. Auditor errors, incomplete reports, additional vulnerabilities, changed pin, expiry, or availability of the fixed release block the gate.
- Deadline: 15 January 2027 UTC (exclusive). No automatic extension. CI also checks the official PyPI endpoint for 13.1.0 before accepting the exception.
- Removal: upgrade and repin Pillow to a published fixed release, remove the temporary guard and test and restore the unmodified strict Core audit invocation; verify visual/regression tests and both security scanner jobs. Keep this decision record for audit history.

## Closure — 2 January 2027

The fixed Pillow 13.1.0 release is available on [PyPI](https://pypi.org/project/Pillow/13.1.0/) and listed as patched by the official advisory. The replacement lock and package floor require 13.1.0, the temporary guard and its tests are removed, and the strict Core dependency audit is restored without ignored advisories. This record is historical; it does not authorize any ongoing waiver.
