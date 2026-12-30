# Test-only checkpoint references

Keep this directory free of cases until the model prompt and evaluation code
are committed. The original suite never scans it. The held-out suite accepts
one ignored JSON file per local firing checkpoint with a single positive
integer field named `incident`. Original incident IDs and duplicates are
rejected. Store expected answers and scoring notes separately. No filename,
case descriptor or answer is passed to the model.
