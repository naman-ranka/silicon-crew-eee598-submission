# Submission Specs

This directory is the input surface for the EEE 598 submission runner.

Place visible or hidden YAML hardware specifications anywhere under this
directory, then run:

```bash
python codex-automate/run_submission.py --mode two-stage --spec-dir submission_specs
```

The runner recursively discovers `*.yaml` files, creates one isolated Silicon
Crew workspace per spec, and drives each spec through Codex CLI plus the
`rtl-codex` MCP server.
