# receiver-timing progress

- Started: packaging receiver-timing-arm64 and receiver-timing-x86. Nothing built or measured yet.
- CI builds the modem at 60b761e on both architectures; measuring on the hosted runners next.
- All modes decode on hosted x86 and arm64; evidence run at the final task lengths next, then the job files.
- Evidence run 51451561560 passed (22 of 22). Job files, verifier cases and READMEs written. Next: a CI run under the job files' own limits, then the final verifier cases from it.
- Run 51453316569 used the real limits: same bundle hashes, 21 of 22 passed. One x86 limit was too small for making the signal; raised, and running again.
- Run 51455162627 passed all 86 tasks of seed 1 under the final limits. Ready for review. Nothing registered, no cluster hardware used.
