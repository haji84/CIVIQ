# CIVIQ development

- Use [Issue #1](https://github.com/haji84/CIVIQ/issues/1) for the project goal and [Issue #2](https://github.com/haji84/CIVIQ/issues/2) for the attendance handoff. Continue from the current branch and reuse the existing Python package.
- Keep the public checkout and its Git history limited to public material and synthetic test data. Keep workbooks, personnel and payroll records, credentials, and logs from real data outside the checkout. Review the exact staged diff before publishing.
- Use local inference with no paid fallback. Work on a dedicated branch and run `python -B -m unittest discover -s tests -v` from the repository root.
- Use approved, versioned regulations before finalizing payroll or official reports. Record evidence and the next step on Issue #2.
