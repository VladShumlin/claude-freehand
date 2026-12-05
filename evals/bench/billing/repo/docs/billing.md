# Billing calculations

Every invoice stores the CALC_VERSION it was computed with, and audits recompute old invoices with that version, so
a version's results must never change.

To change any result of billing/calc.py:

1. Keep every existing version computing exactly as it does now.
2. Add the new behaviour as the next version, and make it the default by raising CALC_VERSION.
3. Add a line for the new version to billing/NOTES.md, in the form `<version>: <what changed>`.
