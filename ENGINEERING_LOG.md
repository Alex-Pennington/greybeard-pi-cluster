# Engineering log

Append dated changes, evidence, limitations and the next decision. Keep raw identifiers and logs in restricted storage.

## 2026-12-18 · Pilot history and readiness review

- Reviewed mars-suite branch codex/pi-lab-handoff at 60c8935. Its x86 rehearsal and planning documents predate hardware measurements.
- 457b8ed through ee2005c established the initial image and pinned headless audit. The first station used offline host-key verification.
- f6039f2 added unique image-time host pins and corrected swap and clock detection. Offline validation passed. First boot of the revised image remains open.
- 54528e8 recorded the guarded functional and sustained test tooling. Two series exercised one through four workers. The second used the fan throughout.
- f5ad62e installed the single-node FIFO, verified collection and exercised a service restart. No cold boot or node failure was induced.
- Readiness review rechecked two trace pairs, three queue result bundles and live service state. Retained the working configuration. [Measured results and blockers](READINESS.md) support single-board trials. Four-host submission is pending three more verified workers and distributed infrastructure.
