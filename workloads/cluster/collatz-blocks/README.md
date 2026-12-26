# collatz-blocks

## Question

Take a number: halve it when it is even, else multiply it by 3 and add 1, and go on until 1. For every start from 1 to 3,000,000, how long is that chain? For each block of 150,000 starts, which chain is the longest and which number starts it?

The length counts the numbers of the chain, the start and the final 1 included: 13 40 20 10 5 16 8 4 2 1 has length 10. When several starts of a block share the longest chain, the smallest is reported.

There are 20 tasks, `block/0` to `block/19`. The seed is the number of the block: block `b` holds the numbers from `150000 b + 1` to `150000 (b + 1)`. Nothing is random. The result, `result.json`, has the block's first and last number, the length and the start.

## Reproduce one task

Python 3, standard library only. From this folder:

```sh
mkdir -p out work
python3 -I task.py --task-id block/5 --seed 5 --attempt-dir out --work-dir work
python3 -I verify.py --task-id block/5 --seed 5 --attempt-dir out --exit 0
```

## Verify

`task.py` walks every chain to 1. `verify.py` computes the block again by another method: it fills a table of all lengths from 1 to the end of the block and leaves a chain as soon as it falls below its start. It accepts only when the block's limits, the length and the start are all equal to its own.

The smoke task `block/5` has a well-known answer: of all starts below one million, 837,799 has the longest chain, with 525 numbers. The verifier checks itself against it. The cases in `qualify/` show that it rejects a wrong length, a wrong start, wrong block limits, a result of another task and a missing file.

## What would make the answer wrong

- An error in the rule that both methods share. The known answer of `block/5` guards against it.
- Another way of counting: many texts count the steps, which is one less than the length here.
- Overflow cannot happen in the chains, because Python's integers have no limit. The verifier's table holds 16-bit lengths, and Python stops with an error, which rejects, if one does not fit.

## Memory and time

<!-- measured: submit.py writes this part -->
Measured peak RSS 21.9 MiB and 1.2 s for the longest task, on GitHub's hosted arm64 runner: 1 of 20 tasks, one per group ([run](https://github.com/Alex-Pennington/greybeard-pi-cluster/actions/runs/51974193045)).
<!-- /measured -->

A task keeps only a few numbers, so its memory is that of Python itself and is the same for every block. Later blocks have slightly longer chains, so `block/19` takes somewhat longer than `block/5`, which is measured: about 10% on an x86 machine. `expected_seconds` leaves room for that.
