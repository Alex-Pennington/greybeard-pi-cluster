# Replace with the experiment name

## Question and scope

What should this experiment establish? State the implementation, versioned test definition and any exclusions.

## Reproduce one task

Give the source commit, dependency versions, input locations, parameters, seed derivation and commands for a clean ARM64 checkout (or x86_64, for a workload that targets the x86 slots). Describe scratch and output directories. Keep application changes in the source repository.

## Memory and run time

State the measured peak memory of one task and how it was measured (for example, "Measured peak RSS 212 MiB, GNU time, largest of the task groups, on x86_64"), and set `peak_ram_mib` from it. State the projected run time of the longest task. No task may be projected to run longer than one hour: split it. Exceptions are Alex's.

## Verify the result

Include one small reference case, its expected output, tolerances and a negative control. Explain what the verifier accepts and rejects. List the raw artifacts needed to reproduce the decision.

## Scale and recover

Provide task count, stable task IDs, resource estimates and retry behavior. Explain how duplicate and incomplete results are detected. Identify any requirements beyond the offline worker profile before requesting execution.
